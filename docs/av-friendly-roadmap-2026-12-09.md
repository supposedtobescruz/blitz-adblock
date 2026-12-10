# AV-Friendly Roadmap — Installer Güven/İtibar Yol Haritası (2026-12-09)

20 araştırma ajanının (her biri tek açıdan, birincil kaynaklara dayalı)
sentezi. Bu doküman, unsigned custom bootstrapper'ımızın neden bayraklandığını
ve hangi sırayla ne yapılacağını tek yerde toplar. Uygulama issue'ları:
#57–#64.

## Mevcut durum: ilk VirusTotal taraması (2026-12-09)

Release asset'leri (v0.1.0) + payload içindeki wrapper ilk kez VT'ye yüklendi:

| Dosya | Kötücül | Şüpheli | Dikkat çeken tespitler |
|---|---:|---:|---|
| BlitzNoAds-Setup-0.1.0.exe | 8 | 0 | **Microsoft: Trojan:Win32/Wacatac.B!ml**, Symantec ML.Attribute.HighConfidence, Bkav, Elastic, Trapmine, SentinelOne (Static AI), APEX, Tamiza |
| BlitzNoAds-Clean-0.1.0.exe | 6 | 0 | **Microsoft: Trojan:Win32/Wacatac.B!ml**, Elastic, Sangfor, APEX, Trapmine, SentinelOne |
| BlitzNoAdsWrapper.exe | 8 | 0 | Google: Detected, Bkav, Elastic, Trapmine, Varist, APEX, Tamiza, SentinelOne (Microsoft temiz) |

Yorum: tespitlerin tamamı ML/generic sınıfı; imzasız + gömülü sıkıştırılmış
payload + PowerShell child + IFEO yazımı kombinasyonu beklenen sonuç.
Microsoft'un kendisi Setup+Clean'de Wacatac.B!ml veriyor — bu, imzalama
yapılmadan kullanıcı makinelerinde Defender uyarısı/karantinası ihtimalinin
somut kanıtı.

## Risk sıralaması (araştırmalardan)

1. **IFEO Debugger kaydı** (MITRE T1546.012): en ağır sinyal. Defender'da
   bloklayan ASR kuralı yok ama Sysmon/EDR telemetrisi kesin; Malwarebytes
   geçmişte IFEO girdilerini jenerik silmiş. İmzalı wrapper + Program Files
   konumu + şeffaf amaç bildirimi riski düşürür, sıfırlamaz.
2. **PowerShell child zinciri** (T1059.001): `-ExecutionPolicy Bypass`
   komut satırında puanlanan özellik; çıkarılan yerel (MOTW'suz) scriptlerde
   `RemoteSigned` aynı şekilde çalışıyor. Scriptler imzalanırsa GPO
   `AllSigned` makinelerde de çalışır.
3. **Temp-exec (Clean):** gömülü scriptlerin `%TEMP%`'e çıkarılıp çalıştırılması
   klasik dropper deseni. App dizinine çıkarma veya native'e gömme ile kalkar.
4. **İmzasız + requireAdministrator:** sarı UAC promptu; SmartScreen her
   yeni hash'te sıfırdan başlıyor (itibar sertifikada toplanamıyor).
5. **Kimlik tutarsızlığı:** manifest 1.0.0.0, const 0.1.0, Clean/Wrapper'da
   hiç attribute yok, FileVersion 0.0.0.0 (bkz. #58).

## İmzalama rotaları (ajan bulguları)

| Rota | Fiyat | TR bireysel uygunluğu | SmartScreen etkisi |
|---|---|---|---|
| **Certum Open Source Cloud** | €49/yıl | Evet (kimlik + adres kanıtı) | OV ile aynı rampa; yayıncı adı "Open Source Developer" |
| **SSL.com IV + eSigner** | ~$300 ilk yıl | Evet (devlet kimliği) | OV ile aynı rampa; kişisel isim yayıncı |
| SSL.com EV Sole Proprietor | ~$525+/yıl | Evet | **Fark yok** — EV anında geçişi Mart 2024'te kalktı |
| Azure Artifact Signing | $9.99/ay | **Hayır** — bireysel yalnız ABD/Kanada | OV ile aynı rampa (en ucuz altyapı olsaydı) |
| SignPath Foundation | Ücretsiz | Evet ama yayıncı "SignPath Foundation", her release manuel onay, kota belirsiz | OV eşdeğeri (doğrulanamadı) |
| Microsoft Store | $0 kayıt | Evet | Download anında sıfır uyarı; ama sertifikasyon riski yüksek (#62 winget/Store notları) |

Gerçekçi sıralama: Certum OSS (ticari olmayacaksa) veya SSL IV+eSigner.
Hangisi olursa olsun: aynı yayıncı kimliği sonsuza dek sabit kalmalı,
tüm exe'ler (Setup+Clean+Wrapper) imzalanmalı, timestamp'li, checksum'lar
imza sonrası hesaplanmalı.

## Sıralı aksiyon planı

1. **#58 Exe kimlik tutarlılığı** (ucuz, önce): üç exe'ye de build'den
   sürüm/şirket/product attribute'ları + per-exe manifest şablonu.
2. **#59 Deterministik build:** Roslyn csc pinleme, `/deterministic`
   `/debug:none` `/pathmap`, zip epoch/sıralama sabitleme, çift-build hash testi.
3. **#60 Heuristic yüzey:** RemoteSigned + NonInteractive, Clean temp-exec
   kaldırma, Program Files konumu değerlendirmesi, IFEO yazımını native koda taşıma.
4. **#57 İmzalama kararı + CI:** rota seçimi, release.yml'e sign+verify adımları.
5. **#61 VT hattı (workflow eklendi 2026-12-09):** release başına otomatik tarama
   + ledger + vendor FP başvuruları (Microsoft önce, sonra Malwarebytes/ESET).
6. **#62 winget:** manifestler + MOTW ampirik testi. Koşullu uygun.
7. **#63 Şeffaflık paketi:** SHA256SUMS asset'i, release notlarında hash + yönerge.
8. **#64 Provenance hijyeni:** attestation + imzalı tag (düşük öncelik, AV etkisi yok).

## VT sonuçlarının vendor bazında ilk aksiyonu

- Microsoft (Wacatac.B!ml, Setup+Clean): imzalamadan önce bile
  https://www.microsoft.com/en-us/wdsi/filesubmission "Software developer"
  olarak gönderilebilir; hash başına whitelist, her rebuild'de tekrar.
- Google (Wrapper'da "Detected"): VirusTotal üzerinden Safe Browsing itirazı zayıf;
  asıl çözüm imza + temiz itibar.
- Kalan ML motorları (Bkav, Elastic, Trapmine, SentinelOne, APEX, Tamiza, Varist,
  Sangfor, Symantec): imzalı sürümde çoğu düşer; imzasızda her release FP başvurusu
  gerekir — bu yüzden imzalama hattı (#57) kritik yol üstündedir.

## Decision record — 2026-12-10 (#43, #60)

Scope: heuristic surface reduction without moving the install location or the
IFEO registration this round. No user-visible behavior change for interactive
Clean/Setup prompts.

### Install location stays `%LOCALAPPDATA%\BlitzNoAds\app`

Rationale: the payload is per-user data, not a machine-wide service. Staying
per-user avoids an elevation requirement on every auto-update, keeps shortcuts
and the Run value in the same user hive that launch-time repair can fix without
UAC, and lets Clean remain the single elevated entry point. A Program Files
move would require re-elevating updates, per-machine cleanup of per-user
shortcuts, and would not by itself remove the unsigned-binary detections.
Revisit after signing (#57) if a machine-wide install becomes a requirement.

### IFEO writing stays in `scripts/install.ps1`

Rationale: Setup already runs install.ps1 elevated, and the IFEO registration
is coupled to wrapper deployment and shortcut wiring (two registry views, the
Debugger value, and the `-SkipIfeo` preference). Moving only the registry write
into native Setup would split one install step across two languages while
keeping the same elevated PowerShell child. A full native rewrite is worth
doing together with the installer port, not as a partial move. The `-SkipIfeo`
switch and the existing ownership checks (delete only BlitzNoAds values) are
unchanged.

### PowerShell policy and spawn surface

- Installer-spawned scripts now use `-ExecutionPolicy RemoteSigned`. Extracted
  local scripts have no Mark-of-the-Web, so RemoteSigned runs them while no
  longer advertising a policy bypass on the command line (T1059.001 signal).
  `AllSigned` GPO machines still block; signing (#57) is the long-term fix.
- `-NonInteractive` is added only where the child cannot prompt: Setup silent
  and GUI installs, and Clean's uninstall child (Clean collects its own
  prompts before spawning). The interactive Setup console flow and Clean's
  SIL/cache prompts keep their current interactivity.
- Clean no longer extracts embedded scripts to `%TEMP%`. It first uses the
  installed `scripts\*.ps1` only when all three files match the embedded
  SHA256; otherwise it writes the embedded copies into
  `<installDir>\scripts` and runs them from there.
- Setup re-hashes every extracted `scripts\*` file against the embedded
  payload `SHA256SUMS.txt` at the spawn choke point (`RunInstaller`), after
  the console prompt and before `powershell.exe` starts. A mismatch aborts
  with a visible error and a nonzero exit; the GUI path shares the same
  choke point. The launch step re-verifies the same set before starting
  `launch_noads.ps1`.

### Known follow-ups (outside this change's file ownership)

`scripts\make_shortcut.ps1` (desktop launcher) and `scripts\wiring_state.ps1`
(Run value arguments) still hard-code `-ExecutionPolicy Bypass`. They are
launch-time artifacts rather than installer children, but should switch to
RemoteSigned in a follow-up for consistency.
