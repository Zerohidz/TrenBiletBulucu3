"""
TCDD Bilet Avcısı (3. nesil)

Mantık eskisiyle aynı: gerçek bir tarayıcı açılır, TCDD sitesinde arama yapılır,
aralıklarla tekrarlanır, istenen vagonda yer çıkınca alarm verilir.

Farkı: form doldurup kart kart DOM tıklamak yerine, sitenin kendi Vuex store'undaki
`loadTrainList` action'ı sayfanın içinden çağrılır. Böylece:
  - İstek sitenin kendi axios'undan gider; captcha-token / captcha-session /
    oturum header'larını site kendisi ekler (CORS ve token derdi yok).
  - Sonuç JSON olarak gelir; kırılgan CSS seçicilere bağımlılık yok.

Captcha (Cloudflare Turnstile) bot tarafından çözülmez. Çıkarsa sesli/masaüstü uyarı
verilir; tarayıcıda kutucuğu sen işaretlersin. Site başarılı bir doğrulamadan sonra
10 dakika token istemez; gerçek tarayıcı + kalıcı profilde sonraki doğrulamalar çoğu
zaman görünmeden geçer.

Linux / Windows / macOS'ta çalışır. Windows'ta yüklü gelen Edge kullanılır.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import smtplib
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path

from playwright.async_api import BrowserContext, Page, async_playwright

# --------------------------------------------------------------------------- ortam

SITE = "https://ebilet.tcddtasimacilik.gov.tr/"
INDIRME_SAYFASI = "https://biletbulucu.zerohidz.com"

# CI derlerken _surum.py'yi yazar; kaynaktan çalışırken yoktur (geliştirme sürümü, kontrol yapılmaz).
try:
    from _surum import SURUM, YAPI  # type: ignore[import-not-found]
except ImportError:
    SURUM, YAPI = "geliştirme", 0

try:  # Mac'teki gömülü Python sistem sertifikalarını bulamayabiliyor; certifi paketi her yerde aynı listeyi verir.
    import certifi
    SSL_BAGLAMI = ssl.create_default_context(cafile=certifi.where())
except Exception:  # noqa: BLE001
    SSL_BAGLAMI = ssl.create_default_context()
PAIRS_URL = "https://cdn-api-prod-ytp.tcddtasimacilik.gov.tr/datas/station-pairs-INTERNET.json?environment=dev&userId=1"
# Türkiye 2016'dan beri sabit UTC+3. ZoneInfo kullanılmıyor: Windows'ta tz veritabanı yok.
TZ = timezone(timedelta(hours=3), "TRT")

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
FROZEN = getattr(sys, "frozen", False)
# Exe içine gömülü dosyalar (_MEIPASS) ile kullanıcı verisinin yeri ayrı tutulur.
KAYNAK_DIZIN = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if FROZEN and WINDOWS:
    VERI_DIZIN = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "BiletAvcisi"
elif FROZEN and MAC:
    VERI_DIZIN = Path.home() / "Library" / "Application Support" / "BiletAvcisi"
elif FROZEN:  # Linux tek dosya: indirilen klasöre değil kullanıcının veri klasörüne yaz
    VERI_DIZIN = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "BiletAvcisi"
else:
    VERI_DIZIN = Path(__file__).resolve().parent
VERI_DIZIN.mkdir(parents=True, exist_ok=True)

ALARM = next((p for p in (KAYNAK_DIZIN / "sasageyo.mp3", KAYNAK_DIZIN / "alarm.mp3") if p.exists()),
             KAYNAK_DIZIN / "alarm.mp3")
GOMULU_ISTASYONLAR = KAYNAK_DIZIN / "istasyonlar.json"
ISTASYON_ONBELLEK = VERI_DIZIN / "istasyonlar_guncel.json"
AYAR_DOSYASI = VERI_DIZIN / "son_arama.json"

# (görünen ad, API'deki sınıf adının normalize hali)
VAGONLAR = [
    ("Ekonomi", "EKONOMI"),
    ("Business", "BUSINESS"),
    ("Loca", "LOCA"),
    ("Yataklı", "YATAKLI"),
    ("Örtülü kuşet", "KUSET"),
    ("Tekerlekli sandalye", "TEKERLEKLI SANDALYE"),
]
SAAT_SECENEKLERI = [
    ("Tüm gün", None),
    ("Sabah (05:00–12:00)", "05:00-12:00"),
    ("Öğle (12:00–17:00)", "12:00-17:00"),
    ("Akşam (17:00–23:59)", "17:00-23:59"),
    ("Gece (00:00–05:00)", "00:00-05:00"),
]
GUNLER = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

# --------------------------------------------------------------------------- yardımcılar


def norm(s: str) -> str:
    """Türkçe karakter ve büyük/küçük harf farkını yok sayan karşılaştırma anahtarı."""
    s = s.replace("İ", "I").replace("ı", "i").upper()
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).strip()


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def saat_araligi(s: str | None) -> tuple[int, int]:
    if not s:
        return 0, 24 * 60
    a, b = s.split("-")
    f = lambda t: int(t.split(":")[0]) * 60 + int(t.split(":")[1] if ":" in t else 0)
    return f(a), f(b)


def _windows_ses_cal(dosya: Path) -> None:
    # Windows'ta ek program olmadan mp3 çalmanın yolu: WPF MediaPlayer (PowerShell'de hazır).
    ps = (
        "Add-Type -AssemblyName PresentationCore; $p = New-Object System.Windows.Media.MediaPlayer; "
        f"$p.Open([uri]'{dosya}'); $p.Volume = 1; $p.Play(); Start-Sleep -Seconds 12"
    )
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _windows_mesaj(baslik: str, govde: str) -> None:
    import ctypes
    # MB_ICONWARNING | MB_SYSTEMMODAL | MB_SETFOREGROUND: her pencerenin üstünde açılır
    threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(0, govde, baslik, 0x30 | 0x1000 | 0x10000),
                     daemon=True).start()


UYARI_SESI = Path("/System/Library/Sounds/Funk.aiff" if MAC else "/usr/share/sounds/freedesktop/stereo/dialog-warning.oga")


def _telefon_ayar() -> dict:
    """Telefon bildirimi hedefleri: ntfy konusu (env NTFY_KONU ya da ntfy_konu.txt) ve
    isteğe bağlı Telegram botu (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID)."""
    ayar: dict = {}
    konu = os.getenv("NTFY_KONU")
    if not konu:
        try:
            konu = (VERI_DIZIN / "ntfy_konu.txt").read_text(encoding="utf-8").strip()
        except OSError:
            konu = ""
    if konu:
        ayar["ntfy"] = konu
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat:
        ayar["telegram"] = (token, chat)
    return ayar


def telefon_bildir(baslik: str, govde: str, acil: bool = False) -> None:
    """Telefona anlık bildirim gönderir (ntfy ve/veya Telegram); arka planda çalışır."""
    ayar = _telefon_ayar()
    if not ayar:
        return

    def _gonder() -> None:
        try:
            if "ntfy" in ayar:
                veri = json.dumps({"topic": ayar["ntfy"], "title": baslik, "message": govde,
                                   "priority": 5 if acil else 3, "tags": ["train"]}).encode("utf-8")
                req = urllib.request.Request("https://ntfy.sh", data=veri,
                                             headers={"Content-Type": "application/json",
                                                      "User-Agent": "BiletAvcisi"})
                with urllib.request.urlopen(req, timeout=10, context=SSL_BAGLAMI):
                    pass
            if "telegram" in ayar:
                token, chat = ayar["telegram"]
                veri = json.dumps({"chat_id": chat, "text": f"{baslik}\n{govde}"}).encode("utf-8")
                req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=veri,
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10, context=SSL_BAGLAMI):
                    pass
        except Exception as e:  # noqa: BLE001  (bildirim yüzünden nöbet durmasın)
            log(f"⚠️ Telefon bildirimi gönderilemedi: {str(e).splitlines()[0][:100]}")

    threading.Thread(target=_gonder, daemon=True).start()


def bildir(baslik: str, govde: str, ses: str | None = "alarm") -> None:
    """Masaüstü bildirimi + ses (+ telefona push). ses: "alarm" (yalnız gerçek başarı), "uyari" (dikkat), None.

    TBB_SESSIZ=1 ise hiçbir şey göstermez (testler kullanıcının masaüstünü rahatsız etmesin).
    """
    if os.getenv("TBB_SESSIZ"):
        log(f"   (sessiz mod, bildirim yok: {baslik})")
        return
    telefon_bildir(baslik, govde, acil=(ses == "alarm"))
    try:
        if WINDOWS:
            if ses == "alarm" and ALARM.exists():
                _windows_ses_cal(ALARM)
            elif ses == "uyari":
                import winsound
                winsound.MessageBeep(0x30)  # MB_ICONEXCLAMATION
            _windows_mesaj(baslik, govde)
            return
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-u", "critical" if ses == "alarm" else "normal",
                              "-a", "Bilet Avcısı", baslik, govde])
        elif shutil.which("osascript"):
            guvenli = lambda t: t.replace("\\", "").replace('"', "'")  # AppleScript dizgisini bozmasın
            subprocess.Popen(["osascript", "-e",
                              f'display notification "{guvenli(govde)}" with title "{guvenli(baslik)}" sound name "Glass"'])
            if ses == "alarm":  # bildirim köşede kaçabilir; Windows'taki gibi önde duran bir pencere de aç
                subprocess.Popen(["osascript", "-e",
                                  f'display alert "{guvenli(baslik)}" message "{guvenli(govde)}" as critical'])
        dosya = ALARM if ses == "alarm" else UYARI_SESI if ses == "uyari" else None
        if ses == "alarm" and shutil.which("wpctl"):  # alarmı tam sesle duyur
            for komut in (["set-mute", "@DEFAULT_AUDIO_SINK@", "0"], ["set-volume", "@DEFAULT_AUDIO_SINK@", "1.0"]):
                subprocess.run(["wpctl", *komut], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if dosya and dosya.exists():
            for oynatici in (["mpv", "--no-video", "--really-quiet"], ["paplay"], ["afplay"],
                             ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
                if shutil.which(oynatici[0]):
                    subprocess.Popen([*oynatici, str(dosya)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
        if ses:
            print("\a", end="", flush=True)
    except Exception as e:  # noqa: BLE001  (bildirim yüzünden nöbet durmasın)
        log(f"⚠️ Bildirim gösterilemedi: {e}")


def mail_at(konu: str, govde: str) -> None:
    """SMTP bilgileri ortam değişkenlerinden okunur; kod içine şifre yazılmaz."""
    user, pw, to = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"), os.getenv("MAIL_TO")
    if not (user and pw and to):
        return
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    msg = MIMEText(govde, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = konu, user, to
    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(msg)
        log(f"📧 Mail gönderildi: {to}")
    except Exception as e:  # noqa: BLE001
        log(f"⚠️ Mail gönderilemedi: {e}")


# --------------------------------------------------------------------------- istasyonlar


def istasyonlari_yukle() -> list[dict]:
    """Önce güncel listeyi indirir, olmazsa son indirileni, o da yoksa exe'ye gömülü olanı kullanır."""
    try:
        req = urllib.request.Request(PAIRS_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10, context=SSL_BAGLAMI) as r:
            ham = json.load(r)
        liste = sorted(({"id": x["id"], "name": x["name"], "pairs": x.get("pairs") or []}
                        for x in ham if x.get("domestic", True)), key=lambda x: x["name"])
        if liste:
            ISTASYON_ONBELLEK.write_text(json.dumps(liste, ensure_ascii=False), encoding="utf-8")
            return liste
    except Exception:  # noqa: BLE001
        pass
    for f in (ISTASYON_ONBELLEK, GOMULU_ISTASYONLAR):
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    raise RuntimeError("İstasyon listesi alınamadı.")


def yeni_surum() -> str | None:
    """Sitede bu programdan yeni bir derleme varsa onun sürüm adını döndürür. Ağ hatası nöbeti etkilemez."""
    if not YAPI:
        return None
    try:
        req = urllib.request.Request(f"{INDIRME_SAYFASI}/surum.json", headers={"User-Agent": f"BiletAvcisi/{SURUM}"})
        with urllib.request.urlopen(req, timeout=6, context=SSL_BAGLAMI) as r:
            d = json.load(r)
        return d.get("surum") if int(d.get("yapi") or 0) > YAPI else None
    except Exception:  # noqa: BLE001
        return None


def guncelleme_uyarisi(yeni: str) -> str:
    return f"Yeni sürüm var: {yeni} (sendeki {SURUM}). İndir: {INDIRME_SAYFASI}"


def istasyon_coz(ad: str, istasyonlar: list[dict]) -> dict:
    n = norm(ad)
    tam = [s for s in istasyonlar if norm(s["name"]) == n]
    if tam:
        return tam[0]
    for kural in (lambda s: norm(s["name"]).startswith(n), lambda s: n in norm(s["name"])):
        aday = [s for s in istasyonlar if kural(s)]
        if len(aday) == 1:
            return aday[0]
        if len(aday) > 1:
            raise ValueError("Birden fazla istasyon uyuyor: " + ", ".join(s["name"] for s in aday[:6]))
    raise ValueError(f"'{ad}' adında istasyon yok")


# --------------------------------------------------------------------------- ayarlar


@dataclass
class Ayarlar:
    nereden: str
    nereye: str
    gidis: str                      # GG.AA.YYYY
    donus: str | None = None
    saat: str | None = None         # "06:00-12:00" ya da None (tüm gün)
    donus_saat: str | None = None
    vagonlar: list[str] = field(default_factory=lambda: ["EKONOMI"])
    yolcu: int = 1
    aralik: float = 30
    bulunca_dur: bool = False
    sadece_yht: bool = False
    otomatik_tut: bool = True
    cinsiyet: str = "Erkek"   # koltuk tutarken seçilecek: Erkek / Kadın
    # Belirli seferler: kalkış saatleri ("07:35"). None: saat aralığındaki hepsi.
    # Boş liste: tarayıcı açılınca o günün seferleri listelenip seçtirilir.
    seferler: list[str] | None = None
    donus_seferler: list[str] | None = None

    def ozet(self) -> str:
        def zaman(saat: str | None, seferler: list[str] | None) -> str:
            if seferler is None:
                return saat or "tüm gün"
            return "seferler: " + ", ".join(seferler) if seferler else "sefer listeden seçilecek"
        s = f"{self.nereden} → {self.nereye} | gidiş {self.gidis} {zaman(self.saat, self.seferler)}"
        if self.donus:
            s += f" | dönüş {self.donus} {zaman(self.donus_saat, self.donus_seferler)}"
        ad = {k: g for g, k in VAGONLAR}
        s += f" | {', '.join(ad.get(v, v) for v in self.vagonlar)} | {self.yolcu} kişi"
        return s + (" | sadece YHT" if self.sadece_yht else "")

    def kaydet(self) -> None:
        AYAR_DOSYASI.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def yukle(cls, yol: Path) -> Ayarlar | None:
        try:
            return cls(**json.loads(yol.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            return None


# --------------------------------------------------------------------------- TUI


def tui(istasyonlar: list[dict]) -> Ayarlar | None:
    import questionary
    from prompt_toolkit.completion import Completer, Completion
    from questionary import Choice, Style

    stil = Style([("qmark", "fg:#e4002b bold"), ("question", "bold"), ("answer", "fg:#2f7dd3 bold"),
                  ("pointer", "fg:#e4002b bold"), ("highlighted", "fg:#e4002b bold"),
                  ("selected", "fg:#2f7dd3"), ("instruction", "fg:#888888")])

    class IstasyonTamamla(Completer):
        """Türkçe karakterden bağımsız, kelimenin ortasında da eşleşen tamamlayıcı ('sogut' → SÖĞÜTLÜÇEŞME)."""
        def __init__(self, liste):
            self.liste = liste

        def get_completions(self, document, complete_event):
            n = norm(document.text_before_cursor)
            bas = [s for s in self.liste if norm(s["name"]).startswith(n)]
            orta = [s for s in self.liste if n in norm(s["name"]) and s not in bas]
            for s in (bas + orta)[:40]:
                yield Completion(s["name"], start_position=-len(document.text_before_cursor))

    def istasyon_sor(soru: str, liste: list[dict], varsayilan: str = "") -> dict | None:
        def dogrula(t: str):
            try:
                istasyon_coz(t, liste)
                return True
            except ValueError as e:
                return str(e)
        cevap = questionary.autocomplete(
            f"{soru} (yaz, Tab/oklarla seç)", choices=[s["name"] for s in liste],
            completer=IstasyonTamamla(liste), default=varsayilan, validate=dogrula, style=stil).ask()
        return None if cevap is None else istasyon_coz(cevap, liste)

    def tarih_sor(soru: str, baslangic: date) -> str | None:
        bugun = date.today()
        secenekler = []
        for i in range(60):
            g = baslangic + timedelta(days=i)
            ek = " (bugün)" if g == bugun else " (yarın)" if g == bugun + timedelta(days=1) else ""
            secenekler.append(Choice(f"{g:%d.%m.%Y}  {GUNLER[g.weekday()]}{ek}", value=g.strftime("%d.%m.%Y")))
        return questionary.select(soru, choices=secenekler, style=stil,
                                  instruction="(oklarla gez, Enter)").ask()

    def saat_sor(soru: str) -> tuple[bool, str | None, bool]:
        """(tamam, saat aralığı, seferler listeden seçilecek mi)"""
        secenekler = [Choice("O günün seferlerini listele, istediklerimi seçeyim", value=("sec", None))]
        secenekler += [Choice(ad, value=("hazir", d)) for ad, d in SAAT_SECENEKLERI]
        secenekler.append(Choice("Özel aralık yaz...", value=("ozel", None)))
        c = questionary.select(soru, choices=secenekler, style=stil).ask()
        if c is None:
            return False, None, False
        if c[0] == "sec":
            return True, None, True
        if c[0] == "hazir":
            return True, c[1], False

        def dogrula(t: str):
            try:
                a, b = saat_araligi(t)
                return True if 0 <= a <= b <= 24 * 60 else "Başlangıç bitişten küçük olmalı"
            except Exception:  # noqa: BLE001
                return "Biçim: SS:DD-SS:DD (örn. 07:30-10:00)"
        t = questionary.text("Saat aralığı (SS:DD-SS:DD):", validate=dogrula, style=stil).ask()
        return (t is not None), t, False

    print("\n🚆  TCDD BİLET AVCISI\n")

    onceki = Ayarlar.yukle(AYAR_DOSYASI)
    if onceki:
        c = questionary.select("Ne yapalım?", style=stil, choices=[
            Choice(f"Son aramayı tekrarla: {onceki.ozet()}", value="tekrar"),
            Choice("Yeni arama", value="yeni"),
        ]).ask()
        if c is None:
            return None
        if c == "tekrar":
            if datetime.strptime(onceki.gidis, "%d.%m.%Y").date() >= date.today():
                return onceki
            print("  Son aramanın gidiş tarihi geçmiş, yeni arama açıyorum.\n")

    nereden = istasyon_sor("Nereden?", istasyonlar, onceki.nereden if onceki else "")
    if nereden is None:
        return None
    hedef_idler = set(nereden["pairs"])
    hedefler = [s for s in istasyonlar if s["id"] in hedef_idler] or istasyonlar
    nereye = istasyon_sor(f"Nereye? ({len(hedefler)} istasyona gidilebiliyor)", hedefler)
    if nereye is None:
        return None

    tip = questionary.select("Yolculuk:", style=stil, choices=["Sadece gidiş", "Gidiş - dönüş"]).ask()
    if tip is None:
        return None

    gidis = tarih_sor("Gidiş tarihi:", date.today())
    if gidis is None:
        return None
    tamam, saat, sefer_sec = saat_sor("Gidiş için kalkış saati:")
    if not tamam:
        return None

    donus = donus_saat = None
    donus_sec = False
    if tip == "Gidiş - dönüş":
        donus = tarih_sor("Dönüş tarihi:", datetime.strptime(gidis, "%d.%m.%Y").date())
        if donus is None:
            return None
        tamam, donus_saat, donus_sec = saat_sor("Dönüş için kalkış saati:")
        if not tamam:
            return None

    vagonlar = questionary.checkbox(
        "Hangi vagonlar? (Boşluk ile işaretle, Enter ile onayla)", style=stil,
        choices=[Choice(ad, value=k, checked=(k == "EKONOMI")) for ad, k in VAGONLAR],
        validate=lambda s: True if s else "En az bir vagon seç").ask()
    if vagonlar is None:
        return None

    yht = questionary.select("Tren tipi:", style=stil, choices=[
        Choice("Hepsi (YHT, ekspres, bölgesel...)", value=False),
        Choice("Sadece hızlı tren (YHT)", value=True)]).ask()
    if yht is None:
        return None

    yolcu = questionary.select("Kaç kişi?", style=stil,
                               choices=[Choice(f"{i} kişi", value=i) for i in range(1, 7)]).ask()
    if yolcu is None:
        return None

    aralik = questionary.select("Ne sıklıkla baksın?", style=stil, default=None, choices=[
        Choice("10 saniyede bir (en hızlı)", value=10), Choice("15 saniyede bir", value=15), Choice("30 saniyede bir (önerilen)", value=30),
        Choice("1 dakikada bir", value=60), Choice("2 dakikada bir", value=120),
        Choice("5 dakikada bir", value=300)]).ask()
    if aralik is None:
        return None

    tut = questionary.select("Yer bulununca koltuk otomatik tutulsun mu? (site 10 dk ayırır, ödemeyi sen yaparsın)",
                             style=stil, choices=[
        Choice("Evet, Erkek yolcu olarak tut", value="Erkek"),
        Choice("Evet, Kadın yolcu olarak tut", value="Kadın"),
        Choice("Hayır, sadece haber ver", value=None)]).ask() if yolcu == 1 else None

    dur = questionary.select("Yer bulununca:", style=stil, choices=[
        Choice("Haber ver ve aramaya devam et", value=False),
        Choice("Haber ver ve aramayı durdur", value=True)]).ask()
    if dur is None:
        return None

    a = Ayarlar(nereden["name"], nereye["name"], gidis, donus, saat, donus_saat,
                vagonlar, yolcu, aralik, dur, yht, tut is not None, tut or "Erkek",
                [] if sefer_sec else None, [] if donus_sec else None)
    print()
    if not questionary.confirm(f"Başlansın mı?\n  {a.ozet()}\n ", default=True, style=stil).ask():
        return None
    a.kaydet()
    return a


# --------------------------------------------------------------------------- sayfa içi JS

# Site Nuxt (Vue 3) uygulaması: eski sürümdeki webpack store'u yok. Uygulamanın
# yüklendiği, formun/sefer listesinin hazır olduğu buradan anlaşılır.
JS_HAZIR = """
() => {
  if (!window.__YTP_ENV__) return false;
  const kok = document.querySelector('#__nuxt');
  if (!kok || !kok.children.length) return false;
  return !!(document.querySelector('#fromTrainInput') || document.querySelector('#searchSeferButton')
            || document.querySelector('#gidis0'));
}
"""

# Bot ne yaptığını tarayıcıda gösterir (terminal görünmüyor olabilir).
JS_DURUM = """
([metin, renk, saniye]) => {
  let d = document.getElementById('tbb-durum');
  if (!d) {
    d = document.createElement('div');
    d.id = 'tbb-durum';
    d.style.cssText = 'position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:9999;' +
      'padding:10px 18px;border-radius:10px;color:#fff;font:600 15px/1.4 system-ui,sans-serif;' +
      'box-shadow:0 6px 20px rgba(0,0,0,.3);max-width:92vw;white-space:pre-line;text-align:center;pointer-events:none';
    document.body.appendChild(d);
  }
  clearInterval(window.__tbbSayac);
  d.style.background = renk;
  const yaz = (k) => { d.textContent = '🤖 Bilet Avcısı · ' + metin + (k > 0 ? `\\nSonraki arama: ${k} sn` : ''); };
  let kalan = saniye || 0; yaz(kalan);
  if (kalan > 0) window.__tbbSayac = setInterval(() => { kalan--; yaz(kalan); if (kalan <= 0) clearInterval(window.__tbbSayac); }, 1000);
  document.title = '🤖 ' + metin.split('\\n')[0];
}
"""


_durum_hatasi_yazildi = False


async def durum(page: Page, metin: str, renk: str = "#2f7dd3", saniye: float = 0) -> None:
    global _durum_hatasi_yazildi
    try:
        await page.evaluate(JS_DURUM, [metin, renk, int(saniye)])
    except Exception as e:  # noqa: BLE001  (sayfa geçişindeyse sorun değil; ama kalıcı hatayı gizleme)
        if not _durum_hatasi_yazildi and "closed" not in str(e) and "destroyed" not in str(e):
            _durum_hatasi_yazildi = True
            log(f"⚠️ Durum şeridi çizilemedi: {str(e).splitlines()[0]}")


JS_TESHIS = """
() => ({
  url: location.href,
  overlay: (document.querySelector('[data-captcha-overlay]') || {}).style?.display || 'yok',
  turnstileIframe: !!document.querySelector('iframe[src*="challenges.cloudflare"]'),
  uygulama: !!(document.querySelector('#__nuxt') || {}).children?.length,
  gorunur: document.visibilityState,
})
"""

JS_CAPTCHA_ACIK = """
() => { const o = document.querySelector('[data-captcha-overlay]'); return !!o && o.style.display !== 'none'; }
"""

# --------------------------------------------------------------------------- arama


@dataclass
class Bacak:
    etiket: str
    kalkis: dict
    varis: dict
    tarih: str  # GG.AA.YYYY
    saat: tuple[int, int]
    seferler: list[str] | None = None  # kalkış saatleri; None: aralıktaki hepsi

    @property
    def anahtar(self) -> str:
        return f"{self.kalkis['id']}-{self.varis['id']}-{self.tarih}"


def eslesen_yerler(tren: dict, vagonlar: list[str], yolcu: int, saat: tuple[int, int],
                   seferler: list[str] | None = None) -> list[tuple[str, int]]:
    kalkis = datetime.fromtimestamp(tren["kalkis"] / 1000, TZ)
    dk = kalkis.hour * 60 + kalkis.minute
    if seferler:
        if f"{kalkis:%H:%M}" not in seferler:
            return []
    elif not (saat[0] <= dk <= saat[1]):
        return []
    return [(c["ad"], c["bos"]) for c in tren["siniflar"]
            if c["bos"] >= yolcu and any(v in norm(c["ad"]) for v in vagonlar)]


async def tarayici_ac(pw, args) -> tuple[BrowserContext, Page]:
    ortak = dict(
        user_data_dir=str(Path(args.profil).resolve()),
        headless=False,
        no_viewport=True,
        locale="tr-TR",
        timezone_id="Europe/Istanbul",
        args=["--disable-blink-features=AutomationControlled", "--start-maximized"]
        + ([f"--remote-debugging-port={args.debug_port}"] if args.debug_port else []),
        ignore_default_args=["--enable-automation"],
    )
    # Sırayla dene. Windows'ta Edge her makinede yüklü gelir, ek indirme gerekmez.
    adaylar: list[tuple[str, dict]] = []
    if args.tarayici:
        adaylar.append((args.tarayici, {"executable_path": args.tarayici}))
    if WINDOWS:
        adaylar += [("Microsoft Edge", {"channel": "msedge"}), ("Google Chrome", {"channel": "chrome"})]
        # Kanal araması tutmazsa bilinen kurulum yollarını doğrudan dene.
        for kok in {os.getenv("PROGRAMFILES(X86)"), os.getenv("PROGRAMFILES"), os.getenv("LOCALAPPDATA")} - {None}:
            for alt in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
                yol = Path(kok) / alt
                if yol.exists():
                    adaylar.append((str(yol), {"executable_path": str(yol)}))
    else:
        for p in ("/usr/bin/google-chrome-stable", "/usr/bin/google-chrome", "/usr/bin/chromium",
                  "/usr/bin/chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
            if Path(p).exists():
                adaylar.append((p, {"executable_path": p}))
        adaylar += [("Google Chrome", {"channel": "chrome"}), ("Microsoft Edge", {"channel": "msedge"}),
                    ("Playwright Chromium", {})]

    hatalar: list[str] = []
    profil = Path(args.profil).resolve()
    # Önce sandbox'lı dene (yoksa Playwright --no-sandbox ekler ve tarayıcı uyarı şeridi gösterir);
    # sistem desteklemiyorsa sandbox'sız aç.
    for (ad, secenek), sandbox in ((x, sb) for x in adaylar for sb in (True, False)):
        try:
            ortak["user_data_dir"] = str(profil)
            ctx = await pw.chromium.launch_persistent_context(**ortak, **secenek, chromium_sandbox=sandbox)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            log(f"🌐 Tarayıcı: {ad}")
            return ctx, page
        except Exception as e:  # noqa: BLE001
            satirlar = [x.strip() for x in str(e).splitlines() if x.strip()]
            hatalar.append(f"{ad} (sandbox={sandbox}): " + " | ".join(satirlar[:6]))
            # Profil klasörü kilitliyse (bot zaten açık ya da önceki çalışma kilit bıraktı) yeni klasöre geç.
            if any(k in str(e) for k in ("already in use", "ProcessSingleton", "lock")) and not profil.name.endswith("_2"):
                profil = profil.with_name(profil.name + "_2")
    rapor = VERI_DIZIN / "tarayici_hatasi.txt"
    try:
        rapor.write_text("\n\n".join(hatalar), encoding="utf-8")
    except OSError:
        rapor = None
    bulunan = [ad for ad, _ in adaylar]
    raise RuntimeError(
        "Tarayıcı açılamadı. Bu, tarayıcının kurulu olmadığı anlamına gelmeyebilir; denenenler ve sebepleri:\n  "
        + "\n  ".join(hatalar)
        + (f"\nAyrıntılar şu dosyaya yazıldı: {rapor}" if rapor else "")
        + f"\nDenenen tarayıcılar: {', '.join(bulunan)}")


def _sure_ozet(sureler: list[tuple[str, float]]) -> str:
    son = time.monotonic()
    parca = []
    for i, (ad, t) in enumerate(sureler):
        bitis = sureler[i + 1][1] if i + 1 < len(sureler) else son
        parca.append(f"{ad} {bitis - t:.1f}s")
    return ", ".join(parca)


class SinifKapali(RuntimeError):
    """Kartta sınıf düğmesi tıklanamaz halde (ekrandaki liste eski olabilir)."""


CAPTCHA_KODLARI = {3877201, 3877202, 3877203}


async def _ui_arama(page: Page, tetikle, zaman_asimi: int, takilma: int) -> dict:
    """Sayfanın kendi arama isteğini tetikler (form/Sefer Ara ya da sayfa yenileme) ve
    `train-availability` cevabını yakalayıp sonuç olarak döndürür.

    İstek sitenin kendi kodundan çıkar; oturum, channel-token, CSRF ve captcha yönetimi
    siteye aittir. Captcha çıkarsa uygulama kutucuk çözülünce isteği tekrar dener; bu arada
    kullanıcıyı uyarıp bekleriz. `takilma` sn içinde (captcha açık değilken) hiç cevap
    gelmezse askıda sayıp bırakırız.
    """
    kayit: list = []

    def _yakala(cevap):
        if cevap.request.method == "POST" and "train-availability" in cevap.url:
            kayit.append(cevap)

    page.on("response", _yakala)
    uyarildi = False
    captcha_basi: float | None = None
    loop = asyncio.get_running_loop()
    baslangic = loop.time()
    try:
        await tetikle()
        while True:
            while kayit:
                cevap = kayit.pop(0)
                try:
                    veri = await cevap.json()
                except Exception:  # noqa: BLE001
                    veri = None
                kod = veri.get("code") if isinstance(veri, dict) else None
                if cevap.status != 200 and kod in CAPTCHA_KODLARI:
                    continue  # captcha; uygulama kendisi tekrar deneyecek, onu bekle
                if cevap.status != 200:
                    try:
                        ham = await cevap.text()
                    except Exception:  # noqa: BLE001
                        ham = ""
                    metin = json.dumps(veri, ensure_ascii=False) if veri is not None else ham
                    return {"ok": False, "status": cevap.status, "msg": metin[:300]}
                if not isinstance(veri, dict):
                    return {"ok": False, "status": cevap.status, "msg": "cevap JSON değil"}
                return cevabi_ayikla(veri)
            gecen = loop.time() - baslangic
            if gecen > zaman_asimi or (not uyarildi and captcha_basi is None and gecen > takilma):
                try:
                    teshis = await page.evaluate(JS_TESHIS)
                except Exception as e:  # noqa: BLE001
                    teshis = f"teşhis alınamadı: {str(e).splitlines()[0]}"
                return {"ok": False, "status": -1, "yenile": True,
                        "msg": f"{gecen:.0f} sn cevap gelmedi, istek askıda. Sayfa: {teshis}"}
            try:
                acik = await page.evaluate(JS_CAPTCHA_ACIK)
            except Exception:  # noqa: BLE001  (sayfa geçişi sırasında olabilir)
                acik = False
            captcha_basi = (captcha_basi or loop.time()) if acik else None
            # Turnstile çoğu zaman kutuyu bir an açıp kendi kendine geçer; kullanıcıyı boşuna çağırma.
            if acik and not uyarildi and loop.time() - captcha_basi >= 6:
                uyarildi = True
                log("🧩 CAPTCHA çıktı. Tarayıcıda kutucuğu işaretle, bekliyorum...")
                await durum(page, "Doğrulama gerekiyor: kutucuğu işaretle", "#e67e22")
                bildir("Bilet Avcısı: doğrulama gerekiyor (bilet DEĞİL)",
                       "Tarayıcıda 'Gerçek kişi olduğunuzu doğrulayın' kutucuğunu işaretle.", ses="uyari")
                await page.bring_to_front()
            await asyncio.sleep(0.5)
    finally:
        try:
            page.remove_listener("response", _yakala)
        except Exception:  # noqa: BLE001
            pass


async def _tarih_sec(page: Page, gun: date) -> None:
    """Takvimden gidiş tarihini seçer ve alanda gerçekten o tarihin yazdığını doğrular.

    dispatch_event('click') gün hücresinde bazen uygulanmıyor ve arama eski tarihte kalıyor;
    bu yüzden gerçek tıklama kullanılır ve sonuç alandaki metinden kontrol edilir.
    """
    beklenen = f"{gun.day:02d} {AYLAR[gun.month - 1]} {GUNLER[gun.weekday()]}"
    alan = page.locator(".datePickerInput.departureDate")
    deger = alan.locator("input").first
    gun_id = f"{gun.day:02d} {gun.month:02d} {gun.year}"
    for deneme in range(2):
        await (alan.dispatch_event("click") if deneme == 0 else alan.click())
        for _ in range(4):
            hucre = page.locator(f"span[id='{gun_id}']").first
            try:
                await hucre.wait_for(state="visible", timeout=1500)
                await hucre.click()
                break
            except Exception:  # noqa: BLE001
                await page.locator("th.next.available").first.click()
        else:
            raise RuntimeError(f"takvimde {gun_id} yok")
        try:
            await page.keyboard.press("Escape")
        except Exception:  # noqa: BLE001
            pass
        if (await deger.input_value()).strip() == beklenen:
            return
        try:  # takvim açık kaldıysa kapatıp gerçek tıklamayla tekrar dene
            await alan.click()
            await asyncio.sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
    raise RuntimeError(f"takvimde {gun:%d.%m.%Y} seçilemedi (alanda: {(await deger.input_value())!r})")


async def sefer_listesine_git(page: Page, bacak: Bacak, yolcu: int = 1,
                              zaman_asimi: int = 600, takilma: int = 25) -> tuple[list[tuple[str, float]], dict]:
    """Ana sayfadaki formu kullanıcı gibi doldurup sefer listesi sayfasını açar; arama cevabını da döndürür."""
    adim = "başlangıç"
    sureler: list[tuple[str, float]] = [(adim, time.monotonic())]
    try:
        adim = "ana sayfa"
        sureler.append((adim, time.monotonic()))
        await page.goto(SITE, wait_until="domcontentloaded")
        await page.wait_for_selector("#fromTrainInput", timeout=20000)
        for alan, onek, ist in (("#fromTrainInput", "gidis", bacak.kalkis), ("#toTrainInput", "donus", bacak.varis)):
            adim = f"istasyon {ist['name']}"
            sureler.append((adim, time.monotonic()))
            # Klavye olayı yerine değeri doğrudan yaz: pencere arka plandayken (odak kullanıcıdayken)
            # klavye girişi kutuya ulaşmıyor. fill() input olayını tetikler, site listeyi süzer.
            await page.locator(alan).dispatch_event("click")
            await page.locator(alan).fill(ist["name"][:12])
            dugme = page.locator(f"button#{onek}-{ist['id']}").first
            await dugme.wait_for(state="visible", timeout=20000)  # istasyon listesi ağdan gecikebilir
            await dugme.dispatch_event("click", timeout=8000)

        adim = "takvim"
        sureler.append((adim, time.monotonic()))
        g, a, y = (int(x) for x in bacak.tarih.split("."))
        await _tarih_sec(page, date(y, a, g))
        adim = "yolcu menüsü"
        sureler.append((adim, time.monotonic()))
        # Site, yolcu menüsü bir kez açılıp uygulanmadan aramayı başlatmıyor.
        await page.locator("[selenium-test=passenger]").dispatch_event("click")
        for _ in range(yolcu - 1):
            await page.locator(".passengerNumber .btn-icon-add").first.dispatch_event("click")
        await page.locator("[selenium-test=passenger-btn]").dispatch_event("click")
        adim = "sefer ara"
        sureler.append((adim, time.monotonic()))
        sonuc = await _ui_arama(page, lambda: page.locator("#searchSeferButton").dispatch_event("click"),
                                zaman_asimi, takilma)
        if not sonuc.get("ok"):
            raise RuntimeError(f"arama başarısız ({sonuc.get('status')}): {sonuc.get('msg')}")
        await page.wait_for_selector("#gidis0", timeout=30000)
        await page.evaluate("k => { window.__tbbBacak = k }", bacak.anahtar)
        await siteyi_hazirla(page)
        return sureler, sonuc
    except Exception as e:
        raise await _adim_hatasi(page, adim, e, sureler) from e


async def koltuk_sec(page: Page, bacak: Bacak, tren: dict, sinif: str, cinsiyet: str,
                     sureler: list[tuple[str, float]] | None = None) -> str:
    """Sefer listesi sayfasındayken kartı açıp boş bir koltuğu seçer; site koltuğu 10 dk ayırır."""
    adim = "sefer kartı"
    sureler = sureler or []
    sureler.append((adim, time.monotonic()))
    try:
        saat = datetime.fromtimestamp(tren["kalkis"] / 1000, TZ).strftime("%H:%M")
        kartlar = page.locator("div[id^=gidis]").filter(has_text=str(tren["no"])).filter(has_text=saat)
        await kartlar.first.wait_for(timeout=8000)
        kart = kartlar.first
        kart_id = await kart.get_attribute("id")
        await kart.locator(".priceArea").first.click()
        adim = f"sınıf düğmesi {sinif}"
        sureler.append((adim, time.monotonic()))
        sinif_btn = kart.locator(".btnTicketType", has_text=sinif).first
        await sinif_btn.wait_for(timeout=8000)
        if "disabled" in (await sinif_btn.get_attribute("class") or ""):
            durumlar = await kart.locator(".btnTicketType").all_inner_texts()
            raise SinifKapali("sitede sınıf DOLU görünüyor: " + " / ".join(" ".join(d.split())[:40] for d in durumlar))
        await sinif_btn.click()
        adim = "Seçin"
        sureler.append((adim, time.monotonic()))
        await kart.locator(f"[selenium-test=btn-{kart_id}]").click()
        adim = "Devam Et"
        sureler.append((adim, time.monotonic()))
        await page.locator("button.btnContinue").click()
        adim = "koltuk haritası"
        sureler.append((adim, time.monotonic()))
        await page.wait_for_selector(".seatMapClick[role=button]", timeout=25000)

        sinif_n = norm(sinif)
        vagonlar = page.locator("button.btnWagon")
        # Bir sınıfın koltukları başka tip bir vagonda olabilir: tekerlekli sandalye koltukları
        # "2+2 EKONOMİ" vagonunun içinde durur. Bu yüzden vagonu düğme yazısına göre elemiyoruz;
        # boş koltuğu olan her vagona bakılır, önce adında sınıf geçenlere. Koltuğun sınıfı
        # aria-label'dan anlaşılır ("17B numaralı yer, ... EKONOMİ ..."). Engelli koltukları
        # ("9H numaralı yer, YHT ENGELLİ KOLTUK, ...") Ekonomi vagonunda durur ve yalnız
        # tekerlekli sandalyeli yolcuya satılır: bot bunları hiçbir zaman otomatik tutmaz.
        sirali: list[tuple[int, str]] = []
        for i in range(await vagonlar.count()):
            metin = " ".join(norm(await vagonlar.nth(i).inner_text()).split())
            if " 0 BOS" in f" {metin}" or "BOS" not in metin:
                continue
            sirali.append((i, metin))
        sirali.sort(key=lambda x: sinif_n not in x[1])
        gorulen: list[str] = []
        for i, metin in sirali:
            vg = vagonlar.nth(i)
            adim = f"vagon {metin.split()[0]}"
            sureler.append((adim, time.monotonic()))
            await vg.click()
            bos = page.locator(".seatMapClick[role=button][aria-label*=', boş,']")
            try:
                await bos.first.wait_for(timeout=4000)
            except Exception:  # noqa: BLE001
                continue
            for j in range(await bos.count()):
                koltuk = bos.nth(j)
                etiket = await koltuk.get_attribute("aria-label") or ""
                if sinif_n not in norm(etiket) or "ENGELLI" in norm(etiket):
                    if len(gorulen) < 4:
                        gorulen.append(etiket)
                    continue
                no = etiket.split(" ")[0]
                adim = f"koltuk {no}"
                sureler.append((adim, time.monotonic()))
                await koltuk.click()
                adim = f"cinsiyet ({no})"
                sureler.append((adim, time.monotonic()))
                await page.locator(f".wagonGenderPopover button.popoverBtn:has(img[alt={cinsiyet}])").click(timeout=5000)
                try:
                    await page.wait_for_selector(f".seatMapClick[aria-label^='{no} '][aria-label*='sizin için seçildi']", timeout=8000)
                except Exception:  # noqa: BLE001  (o koltuk bu arada kapıldı, sıradakini dene)
                    continue
                log("   ⏱ " + _sure_ozet(sureler))
                return f"{bacak.tarih} {saat} {tren['ad']} · {metin.split()[0].rstrip('.')}. vagon · koltuk {no} ({cinsiyet})"
        adim = "boş koltuk"
        sureler.append((adim, time.monotonic()))
        raise RuntimeError("haritada tıklanabilir boş koltuk kalmadı (kapılmış olabilir)"
                           + (f"; sınıfı tutmayan boş koltuklar: {gorulen}" if gorulen else ""))
    except Exception as e:
        raise await _adim_hatasi(page, adim, e, sureler) from e


async def koltuk_tut(page: Page, bacak: Bacak, tren: dict, sinif: str, cinsiyet: str) -> str:
    """Sefer listesi zaten açıksa doğrudan karttan, değilse ana sayfadan başlayarak koltuk tutar."""
    if not (await sefer_listesinde_mi(page) and await page.evaluate("() => window.__tbbBacak") == bacak.anahtar):
        sureler, _ = await sefer_listesine_git(page, bacak)
        return await koltuk_sec(page, bacak, tren, sinif, cinsiyet, sureler)
    # Listede bekliyoruz: önce doğrudan karta dene. Sınıf düğmesi tıklanamaz haldeyse ekrandaki
    # liste eskidir; bir gün ileri, bir gün geri gidip tazele ve bir kez daha dene.
    try:
        return await koltuk_sec(page, bacak, tren, sinif, cinsiyet)
    except Exception as e:  # noqa: BLE001
        if not isinstance(e.__cause__, SinifKapali):
            raise
        log("   ekrandaki liste eski, yenileniyor...")
    sureler: list[tuple[str, float]] = [("liste tazeleme", time.monotonic())]
    try:
        await listeyi_tazele(page, bacak)
    except Exception as e:  # noqa: BLE001
        log(f"   liste tazelenemedi ({str(e).splitlines()[0]}), baştan açılıyor")
        sureler, _ = await sefer_listesine_git(page, bacak)
    return await koltuk_sec(page, bacak, tren, sinif, cinsiyet, sureler)


AYLAR = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")


def _gun_dugmesi(page: Page, gun: date):
    # Şeritte kaydırma için çoğaltılmış (id'siz, tıklanınca bir şey yapmayan) kopyalar ve gelecek
    # yılın aynı günleri de var; gerçek düğmeler btnSlickGidisN, bu yılınki en küçük N'li olan.
    return page.locator("button.slideArea[id^=btnSlickGidis]", has_text=f"{gun.day} {AYLAR[gun.month - 1]}").first


async def listeyi_tazele(page: Page, bacak: Bacak) -> None:
    """Sefer listesini yeniler; kartlar sunucudaki güncel hali gösterir."""
    sonuc = await _ui_arama(page, lambda: page.reload(wait_until="domcontentloaded"), 60, 30)
    if not sonuc.get("ok"):
        raise RuntimeError(f"arama başarısız ({sonuc.get('status')}): {sonuc.get('msg')}")
    await page.wait_for_selector("#gidis0", timeout=20000)
    await page.evaluate("k => { window.__tbbBacak = k }", bacak.anahtar)
    await siteyi_hazirla(page)


def cevabi_ayikla(r: dict) -> dict:
    """train-availability cevabını botun kullandığı biçime çevirir."""
    if not isinstance(r, dict) or not r.get("trainLegs"):
        return {"ok": False, "status": 0, "msg": json.dumps(r, ensure_ascii=False)[:300]}
    trenler = []
    for ta in (r["trainLegs"][0].get("trainAvailabilities") or []):
        for t in (ta.get("trains") or []):
            seg = t.get("segments") or []
            if not seg:
                continue
            trenler.append({
                "ad": t.get("commercialName") or t.get("name"), "tip": t.get("type"), "no": t.get("number"),
                "kalkis": seg[0]["departureTime"], "varis": seg[-1]["arrivalTime"],
                "siniflar": [{"ad": (c.get("cabinClass") or {}).get("name", "?"), "bos": c.get("availabilityCount") or 0}
                             for c in (t.get("cabinClassAvailabilities") or [])],
            })
    return {"ok": True, "trenler": trenler}


async def listeden_ara(page: Page, bacak: Bacak, zaman_asimi: int, takilma: int) -> dict:
    """Sefer listesi sayfasını yeniler: site aramayı tek istekle tekrarlar, kartlar güncellenir ve
    cevap sonuç olarak döner. Böylece yer çıkınca ekrandaki liste zaten tazedir.

    Not: gün şeridinde ileri-geri tıklamak 15-20 turdan sonra istek göndermez hale geliyordu;
    yenileme bu sorunu yaşamıyor ve tek istek olduğu için daha kısa sürüyor. Yenileme odak çalmaz.
    """
    try:
        sonuc = await _ui_arama(page, lambda: page.reload(wait_until="domcontentloaded"), zaman_asimi, takilma)
        if not sonuc.get("ok"):
            raise RuntimeError(f"arama başarısız ({sonuc.get('status')}): {sonuc.get('msg')}")
        await page.wait_for_selector("#gidis0", timeout=20000)
        await page.evaluate("k => { window.__tbbBacak = k }", bacak.anahtar)
        await siteyi_hazirla(page)
        return sonuc
    except Exception as e:  # noqa: BLE001
        log(f"   liste yenilenemedi ({str(e).splitlines()[0][:80]}), sonraki tur formdan aranacak")
        try:
            await page.evaluate("() => { window.__tbbBacak = null }")  # sonraki tur listeyi baştan açsın
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "status": -2, "msg": str(e).splitlines()[0]}


async def sefer_listesinde_mi(page: Page) -> bool:
    return "/sefer-listesi" in page.url and await page.locator("#gidis0").count() > 0


async def _adim_hatasi(page: Page, adim: str, e: Exception, sureler: list) -> RuntimeError:
    dosya = VERI_DIZIN / f"tutma_hatasi_{datetime.now():%H%M%S}.png"
    try:
        await page.screenshot(path=str(dosya))
    except Exception:  # noqa: BLE001
        pass
    return RuntimeError(f"[{adim}] {str(e).splitlines()[0]} (ekran: {dosya}) | süreler: {_sure_ozet(sureler)}")


async def siteyi_hazirla(page: Page) -> None:
    # İnternet bir an yoksa (uykudan uyanma, Wi-Fi geç bağlanma, DNS hıçkırığı) çökmek yerine bekle.
    bekleme = 5
    while not page.url.startswith(SITE):
        try:
            await page.goto(SITE, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            if page.is_closed() or "net::" not in str(e):
                raise
            log(f"⚠️ Siteye ulaşılamadı ({str(e).splitlines()[0][:70]}), {bekleme} sn sonra tekrar denenecek")
            await asyncio.sleep(bekleme)
            bekleme = min(bekleme * 2, 60)
    for _ in range(30):
        if await page.evaluate(JS_HAZIR):
            return
        await asyncio.sleep(1)
    raise RuntimeError("Sitenin uygulaması yüklenemedi. TCDD sitesi yapısını değiştirmiş olabilir.")


async def ara(page: Page, bacak: Bacak, yolcu: int, zaman_asimi: int, takilma: int, liste: bool = False) -> dict:
    """Aramayı başlatır; captcha çıkarsa kullanıcıyı bekler, çıkmadan takılırsa bırakır.

    `liste` true ise ve sayfa zaten sefer listesindeyse sayfa yenilenir; değilse ana sayfadaki
    form doldurulup arama başlatılır. İkisinde de istek sitenin kendi kodundan çıkar.
    Captcha yokken `takilma` sn içinde cevap gelmezse istek askıda sayılır; çağıran sayfayı
    yeniler. Captcha görünürse kullanıcıya `zaman_asimi` sn tanınır.
    """
    try:
        if liste:
            return await listeden_ara(page, bacak, zaman_asimi, takilma)
        _, sonuc = await sefer_listesine_git(page, bacak, yolcu, zaman_asimi, takilma)
        return sonuc
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": -2, "msg": str(e).splitlines()[0]}


async def seferleri_sectir(page: Page, b: Bacak, a: Ayarlar, args) -> list[str] | None:
    """O günün seferlerini bir kez arayıp listeler, kullanıcıya işaretletir. Kalkış saatlerini döndürür."""
    import questionary
    from questionary import Choice

    if not sys.stdin.isatty():
        log(f"   {b.etiket}: sefer seçimi için terminal yok, tüm gün aranacak.")
        return None
    while True:
        log(f"📋 {b.etiket} {b.tarih} seferleri getiriliyor...")
        try:
            await siteyi_hazirla(page)
            sonuc = await ara(page, b, a.yolcu, args.zaman_asimi, args.takilma)
        except Exception as e:  # noqa: BLE001
            sonuc = {"ok": False, "status": -2, "msg": str(e).splitlines()[0]}
        if sonuc["ok"]:
            break
        log(f"⚠️ Seferler alınamadı ({sonuc['status']}): {sonuc['msg']}. 5 sn sonra tekrar.")
        await asyncio.sleep(5)

    trenler = sorted((t for t in sonuc["trenler"] if not a.sadece_yht or t["tip"] == "YHT"),
                     key=lambda t: t["kalkis"])
    if not trenler:
        log(f"   {b.etiket}: o gün uygun sefer yok, tüm gün aranacak.")
        return None
    secenekler = []
    for t in trenler:
        k = datetime.fromtimestamp(t["kalkis"] / 1000, TZ)
        v = datetime.fromtimestamp(t["varis"] / 1000, TZ)
        bos = ", ".join(f"{c['ad'].title()} {c['bos']} boş" for c in t["siniflar"]
                        if c["bos"] > 0 and any(x in norm(c["ad"]) for x in a.vagonlar)) or "şu an dolu"
        secenekler.append(Choice(f"{k:%H:%M} → {v:%H:%M}  {t['ad']} ({t['tip']})  · {bos}",
                                 value=f"{k:%H:%M}"))
    secilen = await questionary.checkbox(
        f"{b.etiket} {b.tarih}: hangi seferler aransın? (Boşluk ile işaretle, Enter ile onayla)",
        choices=secenekler, validate=lambda s: True if s else "En az bir sefer seç").ask_async()
    if not secilen:
        raise KeyboardInterrupt
    return sorted(set(secilen))


async def calis(a: Ayarlar, istasyonlar: list[dict], args) -> None:
    nereden, nereye = istasyon_coz(a.nereden, istasyonlar), istasyon_coz(a.nereye, istasyonlar)
    bacaklar = [Bacak("GİDİŞ", nereden, nereye, a.gidis, saat_araligi(a.saat), a.seferler)]
    if a.donus:
        bacaklar.append(Bacak("DÖNÜŞ", nereye, nereden, a.donus, saat_araligi(a.donus_saat), a.donus_seferler))

    async with async_playwright() as pw:
        ctx, page = await tarayici_ac(pw, args)
        await siteyi_hazirla(page)

        if not args.hemen:
            print("\n👉 Tarayıcı açıldı. İstersen üye girişi yap, doğrulama çıkarsa çöz.")
            print("   Hazır olunca bu pencereye dönüp Enter'a bas (giriş zorunlu değil).")
            await asyncio.get_running_loop().run_in_executor(None, input)
            await siteyi_hazirla(page)

        for b in bacaklar:
            if b.seferler == []:
                b.seferler = await seferleri_sectir(page, b, a, args)
                if b.etiket == "GİDİŞ":
                    a.seferler = b.seferler
                else:
                    a.donus_seferler = b.seferler
                if not args.ayar:
                    a.kaydet()  # "son aramayı tekrarla" seçilen seferlerle gelsin

        log(f"🚆 {a.ozet()}")
        log("   Nöbet başladı. Kapatmak için bu pencereyi kapat ya da Ctrl+C.")

        async def listede_bekle() -> None:
            """Yer çıkınca saniye kaybetmemek için botun sekmesini ilk bacağın sefer listesinde tutar."""
            if await sefer_listesinde_mi(page) and await page.evaluate("() => window.__tbbBacak") == bacaklar[0].anahtar:
                return
            try:
                await durum(page, "Sefer listesi açılıyor (yer çıkınca doğrudan buradan tutulacak)...", "#555")
                await sefer_listesine_git(page, bacaklar[0])
                log("📋 Sefer listesi açık; yer çıkınca buradan tutulacak.")
            except Exception as e:  # noqa: BLE001  (ana sayfadan da arama yapılabilir, nöbet sürsün)
                log(f"   sefer listesi açılamadı, ana sayfadan aranacak: {str(e).splitlines()[0]}")
                try:
                    await page.goto(SITE, wait_until="domcontentloaded")
                except Exception:  # noqa: BLE001
                    pass

        son_bildirilen: set = set()
        son_ozet = "henüz yok"
        guncelleme_kontrol: float | None = None  # son kontrolün zamanı (monotonic)
        guncelleme_notu = ""           # durum şeridine eklenecek satır
        bildirilen_surum: str | None = None
        art_arda_hata = 0
        tur = 0
        while True:
            tur += 1
            tur_basi = time.monotonic()
            if YAPI and (guncelleme_kontrol is None or tur_basi - guncelleme_kontrol > 6 * 3600):
                guncelleme_kontrol = tur_basi
                yeni = await asyncio.to_thread(yeni_surum)
                if yeni and yeni != bildirilen_surum:
                    bildirilen_surum = yeni
                    guncelleme_notu = "\n🆕 " + guncelleme_uyarisi(yeni)
                    log(f"🆕 {guncelleme_uyarisi(yeni)}")
                    log("   Nöbet bu sürümle devam ediyor; uygun bir anda kapatıp yenisini indir.")
                    bildir("Bilet Avcısı: yeni sürüm var", guncelleme_uyarisi(yeni), ses=None)
            bulunan: list[str] = []
            imza: set = set()
            ozetler: list[str] = []
            adaylar: list[tuple[Bacak, dict, str]] = []
            # Kullanıcı sekmeyi ya da tüm pencereyi kapatmış olabilir: nöbet ölmesin.
            try:
                await page.evaluate("1")
                canli = True
            except Exception:  # noqa: BLE001
                canli = False
            if not canli or page.is_closed():
                try:
                    page = await ctx.new_page()
                    log("🆕 Botun sekmesi kapatılmış, yeni sekme açıldı.")
                except Exception:  # noqa: BLE001  (tarayıcının kendisi kapanmış)
                    log("🆕 Tarayıcı kapatılmış, yeniden açılıyor...")
                    try:
                        await ctx.close()
                    except Exception:  # noqa: BLE001
                        pass
                    ctx, page = await tarayici_ac(pw, args)
                await siteyi_hazirla(page)
            if a.otomatik_tut and a.yolcu == 1:
                try:
                    await listede_bekle()
                except Exception as e:  # noqa: BLE001  (sekme bu arada kapandıysa sonraki tur toparlar)
                    log(f"   sefer listesi hazırlanamadı: {str(e).splitlines()[0]}")
            for b in bacaklar:
                await durum(page, f"🔄 Tur {tur} aranıyor... (önceki: {son_ozet})", "#2f7dd3")
                try:
                    await siteyi_hazirla(page)
                    liste = (await sefer_listesinde_mi(page)
                             and await page.evaluate("() => window.__tbbBacak") == b.anahtar)
                    sonuc = await ara(page, b, a.yolcu, args.zaman_asimi, args.takilma + (45 if liste else 0), liste)
                except Exception as e:  # noqa: BLE001
                    sonuc = {"ok": False, "status": -2, "msg": str(e).splitlines()[0]}

                if not sonuc["ok"]:
                    art_arda_hata += 1
                    log(f"⚠️ {b.etiket} arama hatası ({sonuc['status']}): {sonuc['msg']}")
                    if sonuc.get("yenile") or art_arda_hata >= 3:
                        log("🔄 Sayfa yenileniyor...")
                        try:
                            await page.goto(SITE, wait_until="domcontentloaded")
                        except Exception as e:  # noqa: BLE001
                            log(f"   yenileme başarısız: {e}")
                        art_arda_hata = 0
                    continue
                art_arda_hata = 0

                trenler = sonuc["trenler"]
                uygun = 0
                for t in trenler:
                    if a.sadece_yht and t["tip"] != "YHT":
                        continue
                    yerler = eslesen_yerler(t, a.vagonlar, a.yolcu, b.saat, b.seferler)
                    if not yerler:
                        continue
                    uygun += 1
                    k = datetime.fromtimestamp(t["kalkis"] / 1000, TZ)
                    v = datetime.fromtimestamp(t["varis"] / 1000, TZ)
                    bulunan.append(f"{b.etiket} {b.tarih} {k:%H:%M}→{v:%H:%M} {t['ad']} ({t['tip']}) | "
                                   + ", ".join(f"{ad}: {n} boş" for ad, n in yerler))
                    imza |= {(b.etiket, b.tarih, t["no"], ad) for ad, _ in yerler}
                    adaylar.append((b, t, yerler[0][0]))
                log(f"🔎 {b.etiket}: {len(trenler)} sefer, {uygun} tanesinde istenen vagonda yer var")
                ozetler.append(f"{b.etiket}: {len(trenler)} sefer, {uygun} uygun")

            if bulunan:
                if imza != son_bildirilen:  # liste değişmediyse tekrar basma
                    for s in bulunan:
                        log(f"  ✅ {s}")
                if a.otomatik_tut and a.yolcu == 1 and adaylar:
                    await page.bring_to_front()

                    for b, t, sinif in adaylar:
                        await durum(page, f"YER BULUNDU! Koltuk tutuluyor: {b.tarih} {t['ad']}", "#1a9c3a")
                        log(f"🪑 Koltuk tutuluyor: {b.etiket} {t['ad']} {sinif}...")
                        try:
                            bilgi = await koltuk_tut(page, b, t, sinif, a.cinsiyet)
                        except Exception as e:  # noqa: BLE001
                            log(f"   ❗ Tutulamadı: {str(e).splitlines()[0]}")
                            continue
                        log(f"🎉 KOLTUK TUTULDU: {bilgi}")
                        log("   Site 10 dakika ayırdı. Tarayıcıda 'Devam Et' ile yolcu bilgisi ve ödemeye geç!")
                        bildir("🎉 KOLTUK TUTULDU! 10 dk içinde öde",
                               f"{bilgi}\nTarayıcıda 'Devam Et' → ödeme.")
                        mail_at("🎉 TCDD: koltuk tutuldu", f"{bilgi}\n10 dakika içinde ödeme yapılmalı.")
                        await durum(page, f"KOLTUK TUTULDU · 10 dk içinde öde!\n{bilgi}", "#1a9c3a")
                        await page.bring_to_front()
                        log("🛑 Bot durdu, sayfaya dokunmuyor. Ödemeyi bitirince pencereyi kapatabilirsin.")
                        await asyncio.Event().wait()
                    log("   Hiçbir koltuk tutulamadı, aramaya dönülüyor.")
                    bildir("Yer çıktı ama TUTAMADIM", "Hızlıysan elle dene:\n" + "\n".join(bulunan[:3]), ses="uyari")
                    imza = set()  # tekrar görünürse yine dene
                elif imza - son_bildirilen:
                    bildir("🎫 BİLET BULUNDU!", "\n".join(bulunan[:6]))
                    mail_at("🎫 TCDD: bilet bulundu", "\n".join(bulunan) + f"\n\n{SITE}")
                    await page.bring_to_front()
                    if a.bulunca_dur:
                        log("🛑 Bulundu, arama durdu. Tarayıcı açık; bileti alabilirsin. Bitince pencereyi kapat.")
                        await asyncio.Event().wait()
            son_bildirilen = imza  # yer kapanıp tekrar açılırsa yeniden bildirilir

            # Aralık, aramaların başlangıçları arasındaki süre: arama uzun sürdüyse o kadar az bekle.
            bekle = max(1.0, a.aralik * random.uniform(0.7, 1.3) - (time.monotonic() - tur_basi))
            log(f"😴 {bekle:.0f} sn sonra tekrar (tur {tur})")
            saat = datetime.now().strftime("%H:%M:%S")
            if bulunan:
                await durum(page, f"YER VAR! ({saat}, tur {tur})\n" + "\n".join(bulunan[:4]), "#1a9c3a", bekle)
            else:
                son_ozet = f"{saat} · " + (" | ".join(ozetler) or "hata")
                await durum(page, f"Son kontrol {saat} · tur {tur} · " + (" | ".join(ozetler) or "hata")
                            + "\nBu sekme botun, sefer listesinde bekliyor; siteyi kullanacaksan yeni sekme aç"
                            + guncelleme_notu,
                            "#2f7dd3" if ozetler else "#c0392b", bekle)
            await asyncio.sleep(bekle)


# --------------------------------------------------------------------------- giriş


def main() -> None:
    # Eski Windows konsolu (cp1254) emojide patlamasın.
    for akim in (sys.stdout, sys.stderr):
        try:
            akim.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if WINDOWS:
        os.system("")  # ANSI renklerini aç
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW("Bilet Avcısı")
        except Exception:  # noqa: BLE001
            pass

    p = argparse.ArgumentParser(description="TCDD bilet nöbetçisi. Argümansız açılırsa seçim ekranı gelir.")
    p.add_argument("--ayar", type=Path, help="Soru sormadan bu JSON ayar dosyasıyla başla")
    p.add_argument("--hemen", action="store_true", help="Tarayıcı açılınca Enter beklemeden başla")
    p.add_argument("--zaman-asimi", type=int, default=600, help="Tek aramanın (captcha bekleme dahil) azami süresi, sn")
    p.add_argument("--takilma", type=int, default=25,
                   help="Captcha yokken bir arama bu kadar sn sürerse askıda say ve sayfayı yenile")
    p.add_argument("--profil", default=str(VERI_DIZIN / "profil"), help="Kalıcı tarayıcı profili klasörü")
    p.add_argument("--debug-port", type=int, default=0, help="Hata ayıklama için CDP portu (yalnız localhost)")
    p.add_argument("--tarayici", help="Tarayıcı çalıştırılabilir dosyası")
    args = p.parse_args()

    print(f"🚆 Bilet Avcısı {SURUM}")
    if yeni := yeni_surum():
        print("\n" + "═" * 70 + f"\n  🆕 {guncelleme_uyarisi(yeni)}\n" + "═" * 70 + "\n")
    try:
        istasyonlar = istasyonlari_yukle()
        if args.ayar:
            ayar = Ayarlar.yukle(args.ayar)
            if not ayar:
                sys.exit(f"Ayar dosyası okunamadı: {args.ayar}")
        else:
            ayar = tui(istasyonlar)
            if ayar is None:
                print("Vazgeçildi.")
                return
        asyncio.run(calis(ayar, istasyonlar, args))
    except KeyboardInterrupt:
        log("👋 Kapatıldı.")
    except Exception as e:  # noqa: BLE001
        log(f"❌ Hata: {e}")
        if FROZEN:  # çift tıklayıp açanın penceresi hatayı okumadan kapanmasın
            input("\nKapatmak için Enter'a bas...")
        else:
            raise


if __name__ == "__main__":
    main()
