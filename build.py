"""Tek dosyalık çalıştırılabilir üretir. Windows'ta çalıştırılırsa BiletAvcisi.exe çıkar.

    uv run --dev python build.py      ->  dist/BiletAvcisi(.exe)

PyInstaller çapraz derleme yapmaz: Windows exe'si Windows'ta (ya da GitHub Actions
windows runner'ında) üretilmelidir.
"""
import os

import PyInstaller.__main__

sep = os.pathsep
ek_veriler = [f"--add-data=alarm.mp3{sep}.", f"--add-data=istasyonlar.json{sep}."]
if os.path.exists("sasageyo.mp3"):  # telifli müzik repoda tutulmaz; varsa pakete eklenir
    ek_veriler.insert(1, f"--add-data=sasageyo.mp3{sep}.")
PyInstaller.__main__.run([
    "bilet_avcisi.py",
    "--onefile",
    "--console",
    "--name", "BiletAvcisi",
    "--noconfirm",
    "--clean",
    *ek_veriler,
    # Playwright'ın node sürücüsü (driver/) paketin veri dosyası olarak gelir; tarayıcı gömülmez,
    # sistemdeki Edge/Chrome kullanılır.
    "--collect-data=playwright",
    "--collect-submodules=questionary",
    # CI'nın yazdığı sürüm bilgisi (yeni sürüm uyarısı için) ve HTTPS sertifika listesi.
    "--hidden-import=_surum",
    "--collect-data=certifi",
])
