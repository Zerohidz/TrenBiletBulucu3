// Tanıtım sayfasının davranışı. GitHub Actions yayından önce bunu site/js/main.js'e derler (bkz. site/tsconfig.json).

// ---------------------------------------------------------------- sürüm bilgisi

/** surum.json'daki tek bir indirilebilir dosya. CI her yayında yazar. */
interface Dosya {
  dosya: string;
  boyut: number;
  sha256: string;
}

interface Surum {
  surum: string;
  yapi: number;
  tarih: string;
  windows?: Dosya;
  linux?: Dosya;
  mac_arm64?: Dosya;
  mac_intel?: Dosya;
}

/** Sayfadaki data-os / data-sha anahtarı ile surum.json alanının eşlemesi. */
const PLATFORMLAR: ReadonlyArray<[string, keyof Surum]> = [
  ["win", "windows"],
  ["lin", "linux"],
  ["mac-arm", "mac_arm64"],
  ["mac-intel", "mac_intel"],
];

function boyut(bayt: number): string {
  return (bayt / 1048576).toFixed(1).replace(".", ",") + " MB";
}

async function surumuGoster(): Promise<void> {
  const cevap = await fetch("surum.json", { cache: "no-store" });
  const s = (await cevap.json()) as Surum;

  const meta = document.getElementById("meta");
  if (meta) {
    const tarih = new Date(s.tarih).toLocaleString("tr-TR", { dateStyle: "long", timeStyle: "short" });
    meta.textContent = `Sürüm ${s.surum} · ${tarih}`;
  }

  for (const [os, alan] of PLATFORMLAR) {
    const d = s[alan] as Dosya | undefined;
    if (!d) continue;
    document.querySelectorAll<HTMLAnchorElement>(`a[data-os="${os}"]`).forEach((a) => {
      a.href = "indir/" + d.dosya;
      const etiket = a.querySelector(".size");
      if (etiket) etiket.textContent = boyut(d.boyut);
    });
    const sha = document.querySelector(`[data-sha="${os}"]`);
    if (sha) sha.textContent = "SHA-256 " + d.sha256;
  }
}

// Sürüm bilgisi gelmezse sayfa yine çalışır; düğmeler varsayılan dosya adlarına bağlıdır.
surumuGoster().catch(() => undefined);

// ---------------------------------------------------------------- temsilî vagon

// Bir koltuk boşalır, tutulur, 10 dakikalık süre (hızlandırılmış) geri sayılır, sonra baştan.
function vagonCanlandir(): void {
  const koltuklarEl = document.getElementById("seats");
  const durumEl = document.getElementById("status");
  const sayacEl = document.getElementById("timer");
  if (!koltuklarEl || !durumEl || !sayacEl) return;

  const koltuklar: HTMLDivElement[] = [];
  for (let sira = 0; sira < 5; sira++) {
    if (sira === 2) {
      const koridor = document.createElement("div");
      koridor.className = "aisle";
      koltuklarEl.append(koridor);
      continue;
    }
    for (let sutun = 0; sutun < 12; sutun++) {
      const k = document.createElement("div");
      k.className = "seat";
      koltuklarEl.append(k);
      koltuklar.push(k);
    }
  }

  const hedef = koltuklar[29];
  let sayac: number | undefined;

  const goster = (sn: number): void => {
    const dk = String(Math.floor(sn / 60)).padStart(2, "0");
    sayacEl.textContent = `${dk}:${String(sn % 60).padStart(2, "0")}`;
  };

  const tut = (): void => {
    hedef.className = "seat held";
    sayacEl.classList.add("live");
    durumEl.textContent = "Koltuk 30 senin için tutuldu. Ödemeye geç.";
  };

  const oynat = (): void => {
    window.clearInterval(sayac);
    hedef.className = "seat";
    sayacEl.classList.remove("live");
    goster(600);
    durumEl.textContent = "Bütün koltuklar dolu. Nöbet sürüyor.";
    window.setTimeout(() => {
      hedef.className = "seat free";
      durumEl.textContent = "Koltuk 30 boşaldı!";
    }, 2200);
    window.setTimeout(() => {
      tut();
      let sn = 600;
      sayac = window.setInterval(() => {
        sn -= 7;
        goster(Math.max(sn, 0));
        if (sn <= 420) {
          window.clearInterval(sayac);
          window.setTimeout(oynat, 2600);
        }
      }, 90);
    }, 4000);
  };

  // Hareketi azaltmak isteyenlere son hali durağan göster.
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    tut();
    return;
  }
  // Vagon ekrana girince başlasın.
  new IntersectionObserver(
    (girdiler, gozlemci) => {
      if (girdiler[0]?.isIntersecting) {
        gozlemci.disconnect();
        oynat();
      }
    },
    { threshold: 0.5 },
  ).observe(koltuklarEl);
}

vagonCanlandir();
