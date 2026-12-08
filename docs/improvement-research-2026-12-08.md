# blitz-adblock Geliştirme Araştırması ve Önerileri — 2026-12-08

Bu doküman, `supposedtobescruz/blitz-adblock` reposunun mevcut durumunun
bağımsız incelemesi ve önceliklendirilmiş iyileştirme önerileridir. Kod
değişikliği önermez; her maddeye karşılık gelen GitHub issue'su açılmıştır.

Kapsam (istenen odak): **teknik engelleme**, **domain listesi kalitesi**,
**ürünleşme + kalite**. Hukuk/rakip analizi kapsam dışı bırakıldı (README'deki
TOS uyarısı aynen geçerli).

## Yöntem ve kanıtlar

- Repo denetimi: `README.md`, `docs/findings.md`, 12 script'in tamamı,
  `domains.txt` istatistikleri. Python dosyaları `py_compile`'dan geçti.
- Kurulu Blitz üzerinde salt-okunur incelemeler (hiçbir dosya değiştirilmedi):
  - Sürüm: `app.asar` içindeki `package.json` → **3.0.35** (dokümanlar 3.0.24'te kalmış).
  - `src/**/*.js` taraması: `setProxy`/`session.set` kullanımı **0 hit**; `E6` token'ı yok.
  - Electron-updater log kalıpları ve `app.log`'da saatlik güncelleme kontrolü doğrulandı.
  - `%APPDATA%\Blitz\Network\Cookies` kopyası (sqlite) host_key analizi.
- Üretilen `build/blitz-min.pac`, Node ile çalıştırılıp `FindProxyForURL`
  davranışları host host ölçüldü.
- `verify.analyze()` sentetik netlog ile çalıştırılarak PASS kriteri test edildi.
- Birincil web kaynakları: Electron dokümanları (command-line switches, session,
  fuses), Microsoft CreateProcess belgesi, Public Suffix List verisi,
  EasyList/EasyPrivacy listeleri (yerel kesişim analizi), mitmproxy ve
  PSScriptAnalyzer dokümanları.

Sınırlamalar: Canlı Blitz açılış testi yapılmadı (kullanıcının çalışan
uygulaması öldürülüp cache temizlenmedi); bu yüzden önerilerin çoğu
"prototip + A/B ölçümü" olarak yazıldı. Web araması kota hatası verdiği için
kaynaklar doğrudan resmi URL'lerden çekildi.

## Yönetici özeti

Projenin çekirdek fikri (Blitz'e özgü PAC, `data:` URL, `--disable-quic`)
doğru ve 3.0.35'te de ayakta: uygulama proxy ayarını koddan ezmiyor, updater
marker'ları hâlâ geçerli. Sorun mimaride değil, üç yerde:

1. **Domain listesi bayatlıyor ve yanlış genişliyor** — liste 3.0.24
   döneminden; 3.0.35 cookie'lerinde listede olmayan 14 reklam hostu var, 102
   domain artık hiç görülmüyor. Üstüne `-2 etiket` collapse kuralı
   `com.tr`'nin tamamını, tüm CloudFront dağıtımlarını ve `bing.com`'u
   blokluyor (#1, #3).
2. **Doğrulama güvenilmez** — `verify.py`, hiç reklam isteği görmezse bile
   PASS veriyor; Google Analytics istekleri kör noktada (#2).
3. **Ürün yolu kırılgan** — test/CI yok, Python keşfi Store stub'ında
   tökezleyebilir, cache her açılışta temizleniyor, uninstall yok (#5–#8).

Uzun vadeli mimari aday: PAC + ölü port yerine `--proxy-server` ile yerel
bir filtre proxy. Bilgi kanıtı güçlü (Electron dokümanı + 3.0.35'te
`setProxy` yokluğu) ama canlı A/B ölçümü olmadan varsayılan yapılmamalı (#4).

## Bulgular

### F1 — Domain collapse aşırı blokluyor (P0, #1)

`base_domains()` son 2 etikete indirgiyor. PSL doğrulaması
(`public_suffix_list.dat`): `com.tr` ICANN suffix'i (satır 5869),
`cloudfront.net` PRIVATE suffix (satır 11475). Node ile üretilen PAC üzerinde:

| Host | Sonuç |
|---|---|
| `anything.com.tr` | `PROXY 127.0.0.1:10009` ❌ (`domains.txt:112`'de `com.tr` birebir var) |
| `other-dist.cloudfront.net` | `PROXY` ❌ (`dn0qt3r0xannq.cloudfront.net`'ten genişledi) |
| `x.bing.com` | `PROXY` ❌ (`c.bing.com`'dan genişledi) |
| `ADFORM.NET`, `adform.net.` | `DIRECT` (olası bypass; compact PAC lower/triling-dot kırpmıyor) |

### F2 — verify.py sahte PASS (P0, #2)

Kriter `ad_success == 0 and blitz_requests > 0`. Sentetik netlog
demonstrasyonu: `ad_total=0`, `blitz_requests=1`, GA isteği başarılı →
`PASS`. Mevcut `build/verify-netlog.json`'da da `google-analytics.com` ve
`googletagmanager.com` istekleri başarılı olmuş, verify bunları saymıyor.

### F3 — Liste tazeliği: keşif mekanizması yok (P1, #3)

3.0.35 Cookies analizi (360 host_key, 980 cookie):

- Listede olmayıp PAC'in `DIRECT` geçirdiği reklam hostlarından bir kısmı:
  `adrta.com`, `deliverimp.com`, `ghtinc.com`, `metaxads.com`, `progrtb.com`,
  `zxyvrtd.com`, `nativeagents.ai`, `adipolo.live`, `aidemsrv.com`,
  `aralego.com`, `givemelink.cc`, `hmidssp.com`, `ck.silvermob.com`.
- En sık "listesiz" host `championselect.net` (31 kayıt) — Blitz veri ortağı;
  körlemesine "cookie'deki her host = ad" yaklaşımı oyunu bozar → allowlist şart.
- 102/427 domain mevcut cookie setinde yok (inceleme adayı, silme kanıtı değil).
- Upstream kesişimi: EasyList+EasyPrivacy (98.579 `||host` kuralı) mevcut
  listenin 309/427'sini doğruluyor ama yeni 14 hostun sadece 2'sini kapsıyor.
  **Sonuç:** Upstream = doğrulama sinyali; birincil keşif kaynağı gözlenen
  Blitz trafiği (cookie/netlog/proxy logu) olmalı.

### F4 — PAC mimarisinin tavanları (P1, #4)

- Windows komut satırı sınırı 32.767 karakter (Microsoft). Bugün: 316 base,
  6.015 karakterlik `data:` URL → tavan ≈ 2.237 base. Guard yok.
- Bloklanan hostlar loglanmıyor (ölü port) → keşif geri beslemesi yok.
- Electron resmi dokümanı `--proxy-server`'ın HTTP/HTTPS/WebSocket'i
  kapsadığını söylüyor; HTTPS'te `CONNECT host:443` düz metin görüldüğü için
  MITM gerekmeden host bazlı, anında kapatma + loglama mümkün.
  3.0.35 asar taramasında `setProxy` yok → komut satırı ezilmiyor.

### F5 — Güncelleme penceresi (P3, #11)

Blitz saatlik kontrol yapıyor (`app.log`, 3.0.35), watcher yalnızca açılışta
150 sn bakıyor. Oturum ortasında inen güncelleme PAC'siz `quitAndInstall`
relaunch yapar; ikon tıklamasına kadar blok düşmüş olur. Önceki scheduler
deneyimi geri alınmıştı (commit `5792bff`) — karar yeniden verilmeli,
"oyun ortasında zorla restart yok" kuralıyla.

### F6 — asar yaması: kapalı konu olarak bırakın

Güncel kanıt: `src/**/*.js` içinde `E6`, `integrity`, `createHash` (sha256
hariç updater delta kodu), `asar` token'ları yok; `E6 Error` asar verisinin
tamamında ve exe ASCII aramasında bulunamadı. Electron tarafında gömülü
asar bütünlüğü opt-in bir fuse (`embeddedAsarIntegrityValidation`) ve
Blitz exe'sinde fuse sentinel'i bulunamadı. Yani `E6` açıklaması muhtemelen
exe/app seviyesinde bir kontrol; PAC/proxy yolu varken ROI düşük. Öneri:
`asar_inject.py`'yi araştırma artefaktı olarak tutun, yeni efor harcamayın.

### F7 — Ürünleşme/kalite boşlukları (P1–P3, #5–#10)

- Test/CI/pyproject yok. Saf fonksiyonlar teste hazır.
- `Resolve-Python` yalnızca `python` deniyor; Store stub riski, `py` yok,
  eksik Python'da sessiz başarısızlık (gizli pencere).
- Cache her açılışta `-Force` ile taşınıyor; `sync_pac`'in `.cache-clear`
  marker tasarımı bypass ediliyor.
- Uninstall yok; kısayol yedekleri geri yüklenemez append-text.
- LICENSE/issue template/release yok → dışarıdan katkı ve kullanım belirsiz.
- `build/*.log` rotation yok; fatal launcher hatası görünmez; netlog
  paylaşım uyarısı yok.

## Mimari alternatif karşılaştırması

| Yaklaşım | Kapsam | 3.0.35 kanıtı | Karar |
|---|---|---|---|
| PAC `data:` URL (mevcut) | Blitz süreci | Çalışıyor; ~2.237 base tavanı, logsuz | Varsayılan kalsın, #1/#2 düzeltmeleriyle |
| Yerel `--proxy-server` proxy | Blitz süreci | `setProxy` yok; CONNECT ile MITM'siz bloklama | **Prototip + A/B (#4)**, varsayılan yapma |
| HTTP üzerinden PAC sunucusu (`http://127.0.0.1`) | Blitz süreci | Komut satırı tavanını kaldırır | Proxy prototipinden önce/ayrıca ucuz adım olabilir |
| hosts dosyası | Sistem geneli | DoH nedeniyle kırılgan, her uygulamayı etkiler | Agresif fallback olarak kalsın |
| `--host-resolver-rules` | Blitz süreci | Electron dokümanı: yalnız resolver'a uygulanır | PAC/proxy ile gereksiz karmaşıklık |
| Windows Firewall süreç kuralı (IP bazlı) | Blitz süreci | CDN rotasyonu/anycast ile IP listesi bayatlar | Reddet |
| Sistem proxy/WPAD | Kullanıcı geneli | hosts ile aynı global etki | Reddet |
| asar yamalama | Blitz süreci | F6'daki kanıtlar | Ertele/kapat |

## Yol haritası (öneri)

1. **#1 + #2 (P0):** Yanlış bloklama ve sahte PASS. İkisi de küçük, lokal kanıtlı düzeltmeler.
2. **#5 (P1):** Test/CI iskeleti — #1/#2 testleri buraya yerleşir; sonrası için kilit.
3. **#3 (P1):** Keşif scripti; 3.0.35'in 14 yeni hostuyla gerçek diff üretir.
4. **#4 (P1):** Proxy prototipi A/B; başarılıysa #3 beslemesi de buradan gelir, PAC tavanı kalkar.
5. **#6–#8 (P2):** İlk çalıştırma, cache marker, uninstall — kullanım şikayetlerini kapatır.
6. **#9–#11 (P3):** diagnose/rotation, LICENSE/release, uzun-oturum kararı.

Bağımlılıklar: #1, PSL eşleştirme mantığını #3/#4 ile paylaşacak — önce
#1'deki ortak `registrable_domain()` helper'ını yazmak tekrarı önler.
#3'ün ürettiği provenance notları #10'daki CONTRIBUTING kriterlerine bağlanır.

## Issue listesi

| # | Öncelik | Başlık |
|---|---|---|
| [#1](https://github.com/supposedtobescruz/blitz-adblock/issues/1) | P0 | PSL-aware domain collapsing: com.tr / cloudfront.net / bing.com aşırı bloklama |
| [#2](https://github.com/supposedtobescruz/blitz-adblock/issues/2) | P0 | verify.py sahte PASS: hiç ad isteği görülmezse de PASS veriyor |
| [#3](https://github.com/supposedtobescruz/blitz-adblock/issues/3) | P1 | Domain keşif scripti: Cookies + netlog aday üretimi, allowlist, upstream çapraz kontrol |
| [#4](https://github.com/supposedtobescruz/blitz-adblock/issues/4) | P1 | Yerel filtreleyen proxy prototipi (--proxy-server) — PAC ile A/B |
| [#5](https://github.com/supposedtobescruz/blitz-adblock/issues/5) | P1 | Test paketi + CI: pytest, PSScriptAnalyzer, windows-latest workflow, pyproject |
| [#6](https://github.com/supposedtobescruz/blitz-adblock/issues/6) | P2 | Python bağımlılığı / ilk çalıştırma: py launcher + Store stub koruması |
| [#7](https://github.com/supposedtobescruz/blitz-adblock/issues/7) | P2 | Cache temizliği her açılışta yapılıyor: marker mekanizmasına dön |
| [#8](https://github.com/supposedtobescruz/blitz-adblock/issues/8) | P2 | Uninstall/restore scripti + yapılandırılmış kısayol state (JSON) |
| [#9](https://github.com/supposedtobescruz/blitz-adblock/issues/9) | P3 | Desteklenebilirlik: diagnose çıktısı, log rotation, görünür fatal hata, netlog uyarısı |
| [#10](https://github.com/supposedtobescruz/blitz-adblock/issues/10) | P3 | Repo hijyeni: LICENSE, issue template, CONTRIBUTING, ilk release/CHANGELOG |
| [#11](https://github.com/supposedtobescruz/blitz-adblock/issues/11) | P3 | Uzun oturumda güncelleme boşluğu: saatlik updater kontrolü vs açılış watcher kararı |

## Kaynaklar

- Repo: `scripts/make_pac.py` (`base_domains`), `scripts/verify.py`
  (`analyze`, PASS kriteri), `scripts/sync_pac.py`, `scripts/watch_update.py`,
  `scripts/launch_noads.ps1` — satır satır yerel denetim.
- Kurulu Blitz 3.0.35: `app.asar` (`package.json`, `src/blitz-entry.js`,
  `src/autoUpdater/index.js`, `src/createWindow.js`, `src/handleUncaughtException.js`),
  `%APPDATA%\Blitz\app.log`, `%APPDATA%\Blitz\Network\Cookies`.
- Electron: <https://www.electronjs.org/docs/latest/api/command-line-switches>
  (`--proxy-server`, `--proxy-pac-url`, `--host-resolver-rules`),
  `docs/api/session.md` + `docs/api/structures/proxy-config.md`,
  `docs/tutorial/fuses.md` (GitHub `electron/electron`).
- Microsoft Learn: CreateProcess komut satırı 32.767 karakter sınırı
  (`processthreadsapi/nf-processthreadsapi-createprocessa`);
  PSScriptAnalyzer `Invoke-ScriptAnalyzer -EnableExit` (CI kullanımı).
- Public Suffix List: <https://publicsuffix.org/list/public_suffix_list.dat>
  (`com.tr` satır 5869, `cloudfront.net` satır 11475).
- EasyList/EasyPrivacy: <https://easylist.to/> (yerel indirme + `||host` kesişimi).
- mitmproxy: <https://docs.mitmproxy.org/stable/concepts/modes/>
  (regular proxy mimari referansı).
