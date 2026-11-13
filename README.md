# 🚆 Tren Bilet Bulucu 3

TCDD bilet nöbetçisi. Gerçek bir tarayıcı açar, sen istersen giriş yaparsın, sonra açık
bırakıp gidersin. Bot belli aralıklarla arar ve istediğin vagonda yer çıkınca alarm verir:
masaüstü bildirimi, ses ve isteğe bağlı mail.

## Kullanım

```bash
uv sync
uv run python bilet_avcisi.py
```

Seçim ekranı açılır:
- İstasyon adını yazarken tamamlama gelir. Türkçe karakter gerekmez: `sogut` → SÖĞÜTLÜÇEŞME.
  Varış listesinde sadece kalkıştan gidilebilen istasyonlar çıkar.
- Tarih listeden seçilir, gün adlarıyla birlikte gösterilir.
- Saat aralığı için hazır seçenekler var: tüm gün, sabah, öğle, akşam, gece ya da özel aralık.
- Vagonlar işaretleme kutusuyla seçilir, kişi sayısı ve arama sıklığı listeden belirlenir.
- Bir sonraki açılışta **"Son aramayı tekrarla"** seçeneği çıkar.

Sonra tarayıcı açılır. İstersen giriş yap, doğrulama çıkarsa çöz, terminalde Enter'a bas.
Giriş bilgisi profil klasöründe saklanır.

Yer bulununca ses çalar ve bildirim gelir (Windows'ta en üstte bir uyarı penceresi açılır).
Doğrulama kutucuğu çıkarsa da aynı şekilde haber verir.

Mail için ortam değişkenleri (Gmail'de uygulama şifresi kullanılır):
`SMTP_USER`, `SMTP_PASS`, `MAIL_TO`, isteğe bağlı `SMTP_HOST` ve `SMTP_PORT`.

## Windows exe

`BiletAvcisi.exe` tek dosyadır. Python, Playwright, ses dosyası ve istasyon listesi
içindedir. Tarayıcı olarak Windows'ta hazır kurulu gelen **Edge** kullanılır, ek bir şey
indirmeye gerek yoktur. Ayarlar ve profil `%LOCALAPPDATA%\BiletAvcisi` klasöründe tutulur.

Exe'yi üretmenin iki yolu var:
- GitHub Actions: `.github/workflows/windows-exe.yml`. "Run workflow" deyince exe üretilir,
  ardından Windows'ta Edge ile gerçek bir arama denenir. Exe artifact olarak indirilir.
- Bir Windows makinede: `uv sync --dev && uv run --dev python build.py` → `dist\BiletAvcisi.exe`.

İmzasız exe olduğu için ilk açılışta SmartScreen "Windows bilgisayarınızı korudu" diyebilir.
"Ek bilgi → Yine de çalıştır" ile geçilir.

## Nasıl çalışıyor, eskilerden farkı ne?

- **TCDD_PYTHON_BOT (Selenium):** formu dolduruyor, kartlara tek tek tıklıyor, DOM'dan
  koltuk sayısı okuyordu. Site arayüzü değişince kırıldı.
- **TrenBiletBulucu2 (saf web):** API'yi doğrudan çağırıyordu. Önce CORS engeline
  takıldı, sonra Cloudflare Turnstile captcha'sı eklendi.
- **Bu sürüm:** iki yaklaşımı birleştiriyor. Gerçek tarayıcıda TCDD sayfası açılır. Arama
  için sitenin kendi Vuex store'undaki `loadTrainList` action'ı sayfanın içinden çağrılır.
  Böylece istek sitenin kendi axios'u üzerinden gider; `captcha-token`, `captcha-session`
  ve oturum header'larını site kendisi ekler. Sonuç JSON olarak gelir, DOM okunmaz.

**Captcha:** bot captcha'yı çözmez. Site başarılı bir doğrulamadan sonra 10 dakika token
istemiyor. Sonraki doğrulamalar gerçek Chromium'da genelde görünmeden geçiyor. Kutucuk
çıkarsa bot ses ve bildirimle haber verir ve sen işaretleyene kadar bekler.

**Kırılırsa:** site yeniden build edilirse webpack global'inin adı (`webpackChunk...`) ya da
store action adı (`loadTrainList`) değişebilir. `JS_STORE_BUL` ve `JS_ARA`'ya bak.
