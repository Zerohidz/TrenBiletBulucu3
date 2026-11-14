# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Aile ve arkadaşlar. Sahibi (zerohidz) linki elden paylaşıyor. Dolu bir YHT seferine bilet arayan,
teknik olmayan biri: programı indirip açacak, yer açılınca alarmı duyup 10 dakika içinde ödemeyi yapacak.

## Product Purpose
`biletbulucu.zerohidz.com` masaüstü programın (Bilet Avcısı) indirme sayfası. Ziyaretçi doğru sürümü
(Windows / Linux) indirip ilk açılıştaki engelleri (SmartScreen, chmod) aşabilmeli. Başarı: indirip çalıştırabilmek.

## Positioning
TCDD sitesinde dolu seferi kendisi izler, yer açılınca koltuğu seçer ve site koltuğu 10 dakika ayırır.
Doğrulama kutucuğunu çözmez, kullanıcıyı sesle çağırır.

## Operating Context
Program gerçek bir tarayıcı açıp (Windows'ta Edge, Linux'ta Chrome/Chromium) sefer listesinde bekler.
Sürüm bilgisi, dosya adı, boyut ve SHA-256 `surum.json`'dan çalışma anında okunur. Sayfa `site/` altında
tek statik HTML; `.github/workflows/yayin.yml` derleyip sunucuya yükler.

## Capabilities and Constraints
- Statik tek dosya, build adımı yok. `surum.json` fetch'i ve `indir/` linkleri korunmalı.
- Programın imzası yok (Windows uyarısı çıkar).
- TCDD ile bağı yok; sayfa TCDD'yi taklit etmemeli (logo, marka yok).

## Brand Commitments
Ad: "Bilet Bulucu" (program dosyası "BiletAvcisi"). Dil Türkçe, sade, samimi "sen" dili.

## Evidence on Hand
Kullanıcı yorumu, indirme sayısı, ekran görüntüsü yok; uydurulmayacak.

## Product Principles
- Önce indirme: doğru dosya ilk ekranda.
- Engelleri önceden söyle (SmartScreen, chmod, captcha, 10 dakika).
- Abartı yok; kişisel bir araç.

## Accessibility & Inclusion
Görsellerde insan figürü kullanılmaz (sahibin isteği: kadın görseli olmasın; vektör çizim tercih edildi).
