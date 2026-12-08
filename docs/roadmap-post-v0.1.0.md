# Roadmap (v0.1.0 sonrası) — yarın kodlama planı

Bu doküman, araştırma/inceleme ajanlarının iki bağımsız
araştırmasının sentezidir: (1) Blitz 3.0.36 launch-vector haritası,
(2) birincil kaynaklardan zero-daemon çözüm araştırması. İlgili issue'lar:
#12 (update bypass, ana sorun), #13 (auto-update), #14 (installer kısayol
seçeneği), #15 (clean .exe). Kodlama worker'larla yapılacak;
araştırma inceleme ajanlarıyla yürütüldü.

## Sorun (ölçülmüş)

Blitz (electron-updater 6.1.4) kendini güncellediğinde `Blitz.exe --updated`
olarak **bizim argümanlarımız olmadan** yeniden başlıyor:

- Installer yolu sert kodlanmış: `Blitz-<sürüm>.exe --updated /S --force-run`
  sessiz NSIS installer'ı çalıştırıyor; installer da `Blitz.exe --updated`
  başlatıyor. Argüman ekleme noktası yok.
- Ölçülen pencere (boot-time update): PAC'siz süreç **+3 sn**'de ilk
  navigasyonda, watcher düzeltmesi en erken **+7–13 sn**'de. Yani mevcut
  koruma ilk 3 saniyeyi kaçırıyor; watcher çalışmadıysa pencere sınırsız
  (ölçülen örnek: 46 sn).
- Mid-session update + session watcher: tipik ~2,5 dk, en kötü ~5 dk
  açık pencere; process yaşı ≥600 sn ise **süresiz** defer.
- Delta update yolu da aynı: `--updated` ile relaunch.

Argümansız başlatan diğer vektörler (R1 haritası): `blitz://` deeplink
kaydı (her boot'ta direkt exe'ye yazılıyor), `ELEVATE_PERMS` elevated
relaunch (`elevate.exe` argümansız), install-dir `Blitz.lnk` pin kaynağı,
sıfırlanan kısayol/autostart (repair yalnızca launcher açılışında çalışıyor).

Kısayol taraması dışında kalanlar bugün hiç kapsanmıyor.

## Kısıtlar

1. **Arka planda sürekli süreç yok.** Blitz kapalıyken resident daemon,
   servis veya poller olmayacak. (Session watcher launch başına geçicidir;
   kalıcı çözüm exec-time olmalıdır.)
2. **Performans ~0.** Oyun sırasında maliyet yok; launch anında milisaniyelik
   iş kabul edilebilir.
3. **Kolay kullanım.** Kurulum sonrası manuel adım yok; çözüm Blitz
   güncellemelerinden sağ çıkmalı veya kendi kendini onarmalı.

## Araştırılan mekanizmalar ve hükümler

| Mekanizma | Hüküm | Gerekçe |
|---|---|---|
| IFEO Debugger + hardlink wrapper | **Önerilen (ana yol)** | Registry kalıcı; tüm launch vektörlerini (updater, deeplink, elevate) CreateProcess seviyesinde yakalar; wrapper spawn edip çıkar (resident yok); NSIS güncellemesi install dir'i komple sildiği için wrapper dir dışında yaşamalı |
| Update-feed bloklama (PAC) | Yedek / tamamlayıcı | Feed `blitz-main.blitz.gg` (GenericProvider); bloklanırsa updater hiç çalışmaz, relaunch sorunu buharlaşır. Bedel: Blitz sürümü donar; her açılışta loglanan bir hata. Önce `blitz-main`'in updater dışı ne sunduğu doğrulanmalı (netlog'da app istekleri de var) |
| `Blitz.exe`'yi stub ile değiştirme | Red | NSIS güncellemesi `$INSTDIR`'i atomik taşıyıp siler; stub ilk update'te yok olur |
| Windows Firewall (process kuralı) | Red (amaç için) | Path/IP tabanlı; hostname tanımaz, CDN IP'leriyle seçici bloklama yapılamaz |
| NRPT / DNS policy | Red | Per-process değil, makine geneli; DoH baypas edebilir |
| Scheduled Task (process trigger) | Red | Process-create trigger tipi yok; olsa bile yarış kaybedilir (argüman sonradan sokulamaz) |
| WMI `__InstanceCreationEvent` | Red | Yine sonrası ateşler + kalıcı abonelik fiilen daemon |
| electron-updater env/config knobu | Yok | Kaynaklarda env kullanımı yok; `app-update.yml` update'te eziliyor |
| Session watcher (mevcut) | Fallback olarak kalsın | 300 sn poll + genç-süreç kuralı pencereyi daraltıyor ama ~dk'larca açık bırakabiliyor |

## Önerilen tasarım (IFEO + wrapper + hardlink), POC ile doğrulanacaklar

1. **Wrapper** (`BlitzNoAdsWrapper.exe`, GUI subsystem, install dir dışında:
   `%LOCALAPPDATA%\Programs\Blitz\` dışında, örn.
   `%LOCALAPPDATA%\BlitzNoAds\app\wrapper\`). Install sırasında admin ile **iki registry
   view'a** yazılır (caller bitness'ına bağlı okuma): `HKLM\...\IFEO\Blitz.exe`
   ve `HKLM\SOFTWARE\Wow6432Node\...\IFEO\Blitz.exe`,
   `Debugger = "\"<wrapper tam yolu>\""`.
2. **Wrapper davranışı** (yalnızca Blitz.exe açılışlarında, milisaniyeler):
   - argv[1] = orijinal exe yolu token'ı atılır; argv[2..] korunur.
   - `--type=` içeren çocuk çağrıları dokunulmadan `BlitzReal.exe`'ye aktarılır.
   - Kill-switch: `BLITZADBLOCK_DISABLE=1` env'i varsa argümansız başlatır.
   - Hardlink tazeleme: `%LOCALAPPDATA%\Programs\Blitz\BlitzReal.exe`
     yoksa veya dosya indeksi/versiyonu güncel `Blitz.exe` ile uyuşmuyorsa
     `CreateHardLink` ile yenile (`blitzreal_wer.dll` linki de).
   - Ana sürece `--proxy-pac-url` (veya proxy modu bayrağı) + `--disable-quic`
     ekle (zaten varsa ekleme), `BlitzReal.exe`'yi başlatıp **hemen çık**.
3. **Yan etkiler (bilinçli kabul / ele alınacaklar):**
   - Süreç adı `BlitzReal.exe` olur: tüm scriptlerimiz
     (`launch_noads`, `verify`, `watch_update`, `diagnose`, session watch)
     iki adı da tanıyacak şekilde güncellenmeli.
   - Tek-instance kilidi exe adına duyarlı: IFEO'suz direkt `Blitz.exe`
     açılışı isim uyumsuzluğu yaratır; kill-switch ve uninstall bunu çözer.
   - AV/EDR: IFEO Debugger tekniği MITRE T1546.012 olarak izleniyor;
     imzasız wrapper karantina riski var. İsim/yol seçimi "debugger"
     çağrışımından uzak tutulmalı; yine de risk tam kalkmaz, POC'ta
     bu makinede Defender davranışı ölçülmeli.
   - Makine geneli etki: HKLM kaydı diğer Windows kullanıcılarını da
     wrapper'dan geçirir (hepsi aynı PAC'a gider; tek kullanıcılı
     makinelerde sorun değil).
   - Fail-closed riski: wrapper çökerse Blitz açılmaz. Kill-switch +
     sağlam try/catch + hızlı uninstall şart.
4. **Ampirik doğrulanacaklar (POC checklist):**
   - [ ] NSIS relaunch yolu (`ExecShellAsUser` → CreateProcess) bu Windows
     sürümünde IFEO prepend'i gerçekten tetikliyor mu? (delta + full update
     ile canlı test)
   - [ ] argv formatı: wrapper'ın argv[1]/argv[2..] varsayımı pratikte doğru mu?
   - [ ] `BlitzReal.exe` aynı dizinde Electron'u (resources, DLL, WER) tam
     çalıştırıyor mu, userData/login bozuluyor mu?
   - [ ] Defender/EDR bu makinede wrapper'a ve IFEO yazımına nasıl tepki veriyor?
   - [ ] `blitz-main.blitz.gg` feed dışında ne sunuyor (feed-block yedeği için)?

## Yarın kodlama sırası

1. **Installer exe** (sürüyor): bitir, gerçek exe derle, release asset yükle.
2. **#12 POC**: IFEO wrapper prototipi (yeni küçük C# programı +
   install/uninstall entegrasyonu + `BlitzReal.exe` süreç adı desteği
   scriptlerde) ve yukarıdaki checklist'in canlı doğrulaması. POC tutarsa
   kalıcı çözüm; tutmazsa feed-block yedeğine düş (#12'de karar raporu).
3. **#13 Auto-update**: launch-anında günde 1 kez sürüm kontrolü + Setup
   sessiz modu (`--silent`) veya zip üzerine açma; Blitz oturumu ortasına
   dokunmadan.
4. **#14 Kısayol seçeneği**: installer'da onay adımı + Start Menu kısayolları;
   install.ps1 parametreleri.
5. **#15 Clean .exe**: Setup ile aynı release'te; IFEO/hardlink dahil tam
   geri alma (2'deki çözümün uninstall yükümlülükleriyle birlikte).

## Kaynaklar

- R1 (launch haritası): kurulu Blitz 3.0.36 `app.asar` (`src/autoUpdater/*`,
  `src/blitz-entry.js`, `src/autoLaunch.js`, `src/pinApp`), `app.log`
  ölçümleri (2026-12-03 ve 2026-12-08 update olayları), repo script denetimi.
- R2 (mekanizmalar): MS Learn/Archive IFEO ve GFlags belgeleri, Raymond
  Chen (Old New Thing) IFEO prepend yazısı, MITRE ATT&CK T1546.012,
  Electron application-distribution + app/process docs,
  electron-updater/electron-builder kaynak ve NSIS şablonları,
  Task Scheduler/NRPT/Firewall belgeleri. Tam URL listesi #12 issue yorumunda.
