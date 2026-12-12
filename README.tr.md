[English](README.md) | **Türkçe** | [Deutsch](README.de.md) | [Español](README.es.md) | [Polski](README.pl.md) | [Português (BR)](README.pt-BR.md) | [Français](README.fr.md) | [Русский](README.ru.md)

Bu çeviri İngilizce ana metnin gerisinde kalabilir; esas olan İngilizce sürümdür.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="blitz-adblock bannerı: bulanık bir Blitz yıldırım simgesinin üzerinde, imNOTpayingUbro yazısı ve solmuş bir gül bulunan kırmızı kalkan"></p>

<p align="center"><b>Windows'ta Blitz.gg masaüstü istemcisinin uygulama içi reklam yığınını engelleyin — yalnızca Blitz ile sınırlı ve varsayılan PAC yaklaşımı için sistem genelinde DNS veya hosts değişikliği gerektirmeyen bir çözüm.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="CI durumu"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="En son sürüm"></a>
</p>

> Araştırma notları ve araçlarıdır, Blitz'in bir çatalı (fork) değildir. Varsayılan yol,
> `data:` PAC URL'sini yalnızca bu Blitz sürecine iletir; sistemdeki her şey
> etkilenmez. Tam kılavuz [docs/README-DETAIL.md](docs/README-DETAIL.md) içindedir.

**İçindekiler:** [Neden](#neden) · [Özellikler](#özellikler) · [Hızlı başlangıç](#hızlı-başlangıç) ·
[Nasıl çalışır](#nasıl-çalışır) · [Doğrulama ve tanı](#doğrulama-ve-tanı) ·
[Modlar](#modlar) · [Uyarılar](#uyarılar) · [Belgeler](#belgeler) · [Güvenlik](#güvenlik) ·
[Lisans](#lisans)

## Neden

Gerekçe felsefe değil, performanstır. Blitz arka planda boşta beklerken
Aditude / Kueez / Primis / Google Ad Manager yığınını canlı tutar ve her
dakika onlarca teklif isteği ile çerez senkronizasyon pikseli üretir. Bir
oyunun da çalıştığı bir makinede bu, arka plan CPU yükü ve kare süresi
sıçramaları olarak kendini gösterir. Bu proje yalnızca bu Blitz trafiğini
hedefler.

## Özellikler

- **Blitz ile sınırlı PAC (varsayılan).** Üretilen bir PAC, listelenen reklam
  hostlarını hiçbir şeyin dinlemediği bir bağlantı noktası olan
  `127.0.0.1:10009` adresine yönlendirir, böylece bu istekler hızlı bir
  şekilde başarısız olur.
- **Blitz güncellemelerinden sonra otomatik PAC senkronizasyonu.** Başlatıcı,
  kurulu Blitz sürümü veya alan adı listesi değiştiğinde PAC'i yeniden üretir;
  buna, Blitz'i yeni PAC ile bir kez yeniden başlatan bir güncelleme
  izleyicisi de dahildir.
- **İsteğe bağlı yerel proxy modu.** `-UseLocalProxy`, Blitz'i engellenen
  `CONNECT` hostlarını kaydedebilen küçük bir loopback filtreleme proxy'si
  üzerinden yönlendirir; hata durumunda bağlantıyı kapatır (fail-closed).
- **Yükleyici exe dosyaları.** `BlitzNoAds-Setup-<version>.exe` (Fluent GUI
  veya `--silent`) bağlantıları kurar ve yamalar; `BlitzNoAds-Clean-<version>.exe`
  uygulama klasörü artık yokken bile kurulumu, bağlantıları ve kısayolları
  kaldırır.
- **Güncelleme koruması.** Setup, varsayılan olarak açık bir IFEO
  yönlendirmesi kaydeder, böylece Blitz bir güncellemeden sonra kendini
  yeniden başlattığında bile sarmalayıcıya (wrapper) ulaşır ve engellemeyi
  sürdürür; elle yeniden hedefleme gerekmez. Sarmalayıcı, kurulu uygulamanın
  yanında gerçek `BlitzReal.exe` hardlink'ini oluşturur.
- **Otomatik güncelleme denetimi.** Başlatıcı, GitHub sürümlerini denetler ve
  açılışta boyutu/hostu gösterilen, onaylanan bir indirme + yükseltilmiş
  sessiz kurulum sunar (`-SkipUpdateCheck` bunu devre dışı bırakır); yükleyici
  tercihi (masaüstü kısayolu, güncelleme koruması) sessiz güncellemeler boyunca
  hatırlanır.
- **Kısayol/otomatik başlatma bağlantıları.** Mevcut Blitz simgeleri ve
  otomatik başlatma `Run` değeri başlatıcı üzerinden yönlendirilir; ilk kez
  görülen özgün değerler, geri yüklenebilmeleri için kaydedilir.
- **Doğrulama ve tanı.** `verify.py`, engellenen reklam istekleri ile başarılı
  olanları ölçer; `diagnose.py` yapıştırılmaya güvenli bir rapor yazdırır
  (PAC içerikleri, alan adı listeleri veya netlog URL'leri olmadan).
- **Kaldırma/geri yükleme.** Yalnızca hâlâ başlatıcıyı işaret eden bağlantıları
  geri yükler ve bu arada elle değiştirilmiş her şeyi atlar.

## Hızlı başlangıç

### Ön koşullar

- Windows 10 veya 11, PowerShell 5.1 veya daha yenisi (birlikte gelen sürüm
  yeterlidir).
- Blitz, varsayılan kullanıcıya özgü konuma (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`)
  kuruludur; farklı bir konum için `launch_noads.ps1` öğesine `-Exe` geçirin.
- Varsayılan PAC iş akışı (`make_pac.py`, `sync_pac.py`, `watch_update.py`,
  `verify.py`) için Python 3.9 veya daha yenisi gerekir:
  https://www.python.org/downloads/. `py` başlatıcısı ve `PATH` üzerindeki gerçek
  bir `python.exe` algılanır; Microsoft Store `python.exe` Uygulama Yürütme Takma Adı (App
  Execution Alias) bir yer tutucudur ve **reddedilir** — python.org sürümünü kurun
  ve gerekirse takma adı Settings > Apps > Advanced app settings > App execution
  aliases altında kapatın. Python yok mu? `scripts\make_pac.ps1`, bayt bayta
  özdeş PAC dosyaları yazar.

### Yükleyici (önerilen)

1. En son `BlitzNoAds-Setup-<version>.exe` dosyasını
   [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   sayfasından indirin ve çift tıklayın. UAC istemini kabul edin — yükleyici,
   kısayol bağlantılarını yazmak için yükseltilmiş haklarla çalışır. Yayımlanan
   bir dosya varsa indirmeyi sürüm sayfasındaki `SHA256SUMS.txt` ile doğrulayın.
2. Exe imzalı değildir, bu nedenle SmartScreen "Windows protected your PC"
   (Windows bilgisayarınızı korudu) iletisini gösterebilir. **More info > Run
   anyway** (Daha fazla bilgi > Yine de çalıştır) seçeneğini yalnızca dosyayı
   kendiniz derlediyseniz veya sürüm kaynağına güveniyorsanız seçin. Sürüm
   ikili dosyalarındaki antivirüs algılamaları için, tam hash ve algılama adı
   izlenebilsin diye yanlış pozitif sorun şablonunu kullanın.
3. Paketli uygulamayı `%LOCALAPPDATA%\BlitzNoAds\app` konumuna çıkarır (sistem
   genelinde dosya yok), PAC'i üretir, mevcut Blitz kısayollarını ve otomatik
   başlatma `Run` değerini `launch_noads.ps1` üzerinden yeniden hedefler ve bir
   `Blitz (no ads)` masaüstü kısayolu oluşturur. Blitz'i bu kısayoldan veya
   yeniden hedeflenmiş herhangi bir simgeden başlatın.

`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds` altında
bir kaldırma girdisi kaydedilir, böylece **Settings > Apps > Installed apps >
Blitz NoAds > Uninstall** özgün bağlantıları `scripts\uninstall.ps1` ile geri
yükler (uygulama klasörü sonrasında elle silinebilir). `BlitzNoAds-Clean-<version>.exe`
kurulumu, bağlantıları ve kısayolları kaldırır. Bunun yerine yükleyiciyi yerelde
derlemek için `powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`
komutunu çalıştırın; çıktı `build\installer\` klasörüne yazılır.

### Manuel yol (3 adım)

1. **PAC'i üretin** alan adı listesinden (gözlemlenen yüzlerce reklam, SSP ve
   izleyici alan adı `domains.txt` içindedir):

   ```powershell
   python scripts\make_pac.py
   ```

   Çıktı `build\` klasörüne gider: `blitz.pac` (okunabilir), `blitz-min.pac`
   (yoğunlaştırılmış regex) ve `blitz-pac-url.txt` (yüzde kodlu `data:` URL,
   ~6.1k karakter). Python olmadan, `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` bayt bayta özdeş dosyaları üretir.

2. **Başlatıcı kısayolunu oluşturun**; bu kısayol `scripts\launch_noads.ps1`
   öğesini gizli çalıştırır ve `Blitz.exe` öğesine
   `--proxy-pac-url="<data URL>" --disable-quic` iletir (PAC URL'i başlatma
   sırasında okunur; QUIC devre dışı bırakılır, çünkü UDP HTTP proxy üzerinden
   geçemez ve PAC'i atlardı):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Diğer tüm Blitz simgelerini başlatıcı üzerinden yönlendirin** — masaüstü
   kısayolu, Başlat menüsü girdisi, görev çubuğu sabitleme ve
   `HKCU\...\Run` otomatik başlatma değeri:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Bu yapılmazsa, dokunulmamış bir simgeden (veya oturum açıldığında) başlatmak
   Blitz'i PAC olmadan başlatır; reklamların bir güncellemeden sonra geri
   gelmesinin nedeni budur.

Blitz, PAC olmadan (veya eski bir PAC ile) zaten çalışıyorsa başlatıcı,
engellemenin uygulanması için onu bir kez yeniden başlatır.

## Nasıl çalışır

| Adım | Ne olur |
|---|---|
| Başlatıcı | `launch_noads.ps1` önce PAC'i senkronize eder, ardından Blitz'i `--proxy-pac-url="<data URL>" --disable-quic` ile başlatır |
| PAC | Listelenen reklam hostları ölü proxy `127.0.0.1:10009` adresine yönlendirilir ve hızla başarısız olur; diğer Blitz trafiği normal olarak geçer |
| Proxy modu (isteğe bağlı) | `launch_noads.ps1 -UseLocalProxy` bir loopback proxy başlatır ve Blitz'i bunun yerine `--proxy-server=127.0.0.1:<port> --disable-quic` ile başlatır |

Bu Chromium sürümünde bir `file://` PAC URL'i yoksayılır (PAC getiricisi ağ
korumalı alanında çalışır), bu nedenle PAC bir `data:` URL olarak iletilir.
PAC yolu **en iyi çaba** niteliğindedir: uçtan uca tam kanıt (her reklam
isteğinin başarısız olması, Blitz'in tam işlevsel olması) netlog'da temiz bir
şekilde yeniden üretilemedi.

## Doğrulama ve tanı

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

Bir `verify.py` PASS sonucu için, her biri engellenmiş en az 5 reklam isteği
ve çalışan bir Blitz CDN yolu gerekir; daha az reklam isteği, sahte bir PASS
yerine INCONCLUSIVE (çıkış kodu 3) yazdırır. PAC altında DNS hâlâ çözümlenir
(PAC karar verir, DNS değil), örneğin `Resolve-DnsName securepubads.g.doubleclick.net`.
`build\verify-netlog.json` dosyasını herkese açık bir soruna yapıştırmayın —
tam istek URL'lerini içerir; bunun yerine `diagnose.py` çıktısını paylaşın.

## Modlar

| Mod | Kapsam | Tek satırlık komut |
|---|---|---|
| PAC (varsayılan) | Yalnızca Blitz süreci | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Yerel proxy (isteğe bağlı) | Yalnızca Blitz süreci | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (agresif) | **Sistem genelinde, her uygulama** | Yükseltilmiş `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

Hosts engellemesi doğrulanabilir şekilde etkilidir (reklam istekleri
`net_error -105` ile başarısız olur) ama bu alan adlarını tarayıcınız ve diğer
her uygulama için de engeller. Yerel proxy yalnızca `127.0.0.1` adresine
bağlanır, bir güvenlik sınırı değildir (aynı kullanıcıya ait herhangi bir
süreç onu bir aktarma olarak kullanabilir) ve hata durumunda bağlantıyı
kapatır (fail-closed): ölürse Blitz'in ağı kalmaz. Ayrıntılar, tehdit modeli,
sınırlamalar ve canlı A/B sonuçları ayrıntılı kılavuzdadır.

## Uyarılar

- Reklam alan adları döner. `domains.txt` kalıcı bir liste değil, bir anlık
  görüntüdür (yüzlerce alan adı); senkronizasyon yalnızca denetimde tutulan
  listeyi yeniden kodlar.
- Blitz istemciyi veya reklam yığınını güncellediğinde istemci tarafındaki her
  değişiklik bozulur. İzleme pencerelerine dikkat edin: oturum ortası
  güncellemeler yalnızca ayrıntılı kılavuzda açıklanan izleyici/oturum izleme
  sınırları içinde ele alınır.
- Blitz kendi DoH yapılandırmasını getirir, bu nedenle hosts girdilerine
  yalnızca uygulama sistem çözümleyicisine geri dönerse uyulur — pratikte işe
  yaradı, ancak bu sürümler arasında değişebilir.
- Reklamları engellemek Blitz'in hizmet şartlarıyla çelişebilir. Desteklenen
  reklamsız yol Blitz Premium'dur. Bunu kendi makinenizde, kendi riskinizle
  kullanın.
- `app.asar` yamalama işe yaramaz (uygulama `E6 Error.` ile çıkar) ve
  `scripts/asar_inject.py` yalnızca belgelenmiş, reddedilmiş bir araştırma
  olarak tutulur.

## Belgeler

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — ayrıntılı kılavuz: tam PAC
  kullanımı, PAC'i güncel tutma, proxy modu (tehdit modeli, sınırlamalar, canlı
  A/B), hosts modu, eksiksiz betikler tablosu, doğrulama/tanı/kaldırma
  ayrıntıları, önbellek temizleme, alan adı keşfi, geliştirme/testler, tam
  uyarılar.
- [docs/findings.md](docs/findings.md) — çözümlemenin nasıl yapıldığı, neyin
  ölçüldüğü, neyin başarısız olduğu ve neden.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — v0.1.0 sonrası
  araştırma/tasarım notları.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — antivirüs/SmartScreen azaltma yol haritası (imzalama kararı, sürüm
  şeffaflığı, VirusTotal sonuçları).
- [docs/winget.md](docs/winget.md) — winget gönderim notları: manifest
  kararları, doğrulama kanıtları, MOTW test durumu, PR denetim listesi.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Geliştirme: `scripts/` altında yalnızca standart kitaplık kullanan Python,
`tests/` içinde izole `unittest` testleri (`python -m unittest discover -s tests -v`);
CI, `windows-latest` üzerinde çalışır. Tam liste için ayrıntılı kılavuza bakın.

## Güvenlik

Güvenlik açıklarını GitHub Security Advisories üzerinden gizlice bildirin —
bkz. [SECURITY.md](SECURITY.md). `build\verify-netlog.json` dosyasını veya tam
istek URL'lerini herkese açık bir soruna asla yapıştırmayın; bunun yerine
`diagnose.py` çıktısını paylaşın.

## Kod imzalama ilkesi

İmzalama henüz etkin değil; başvuru sürüyor (bkz.
[docs/signpath-setup.md](docs/signpath-setup.md)). İmzasız derlemeleri
`SHA256SUMS.txt` ve VirusTotal ile doğrulayın; ayrıntılar İngilizce
README'dedir.

## Lisans

MIT Lisansı altında yayımlanmıştır; tam metin için [LICENSE](LICENSE) dosyasına
bakın. Projeye dahil edilen Public Suffix List anlık görüntüsü MPL-2.0 altında
dağıtılır (bkz. [data/README.md](data/README.md)).
