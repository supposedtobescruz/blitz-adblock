[English](README.md) | **Deutsch** | [Türkçe](README.tr.md) | [Español](README.es.md) | [Polski](README.pl.md) | [Português (BR)](README.pt-BR.md) | [Français](README.fr.md) | [Русский](README.ru.md)

Diese Übersetzung kann hinter dem englischen Original zurückbleiben; maßgeblich ist die englische Fassung.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="blitz-adblock-Banner: roter Schild mit dem Text imNOTpayingUbro und einer verwelkten Rose über einem verschwommenen Blitz-Symbol"></p>

<p align="center"><b>Blockieren Sie den In-App-Werbestack des Blitz.gg-Desktopclients unter Windows — nur auf Blitz beschränkt und ohne systemweite DNS- oder Hosts-Änderungen für den Standard-PAC-Ansatz.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="CI-Status"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Neueste Version"></a>
</p>

> Recherchenotizen und Werkzeuge, kein Fork von Blitz. Der Standardweg übergibt eine
> `data:`-PAC-URL nur an diesen Blitz-Prozess; alles andere auf dem System bleibt
> unberührt. Das vollständige Handbuch finden Sie in [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Inhalt:** [Warum](#warum) · [Funktionen](#funktionen) · [Schnellstart](#schnellstart) ·
[So funktioniert es](#so-funktioniert-es) · [Verifizieren und diagnostizieren](#verifizieren-und-diagnostizieren) ·
[Modi](#modi) · [Einschränkungen](#einschränkungen) · [Dokumentation](#dokumentation) · [Sicherheit](#sicherheit) ·
[Lizenz](#lizenz)

## Warum

Die Motivation ist Leistung, nicht Philosophie. Während Blitz im Hintergrund
im Leerlauf läuft, hält er den Stack aus Aditude / Kueez / Primis / Google Ad
Manager am Leben und erzeugt pro Minute Dutzende von Bid-Requests und
Cookie-Sync-Pixeln. Auf einem Rechner, auf dem zugleich ein Spiel läuft, zeigt
sich das als Hintergrund-CPU-Last und Frame-Time-Spitzen. Dieses Projekt zielt
nur auf diesen Blitz-Datenverkehr.

## Funktionen

- **Auf Blitz beschränkte PAC (Standard).** Eine generierte PAC leitet gelistete
  Werbehosts an `127.0.0.1:10009`, einen Port, auf dem nichts lauscht, sodass
  diese Anfragen schnell fehlschlagen.
- **Automatischer PAC-Abgleich nach Blitz-Updates.** Der Launcher generiert die
  PAC neu, wenn sich die installierte Blitz-Version oder die Domainliste ändert,
  einschließlich eines Update-Watchers, der Blitz einmal mit der frischen PAC
  neu startet.
- **Optionaler lokaler Proxy-Modus.** `-UseLocalProxy` leitet Blitz durch einen
  kleinen Loopback-Filterproxy, der blockierte `CONNECT`-Hosts protokollieren
  kann; fail-closed.
- **Installer-Exes.** `BlitzNoAds-Setup-<version>.exe` (Fluent-GUI oder
  `--silent`) installiert und patcht die Verdrahtung; `BlitzNoAds-Clean-<version>.exe`
  entfernt Installation, Verdrahtung und Verknüpfungen, selbst wenn der
  App-Ordner nicht mehr existiert.
- **Update-Schutz.** Setup registriert eine IFEO-Umleitung (standardmäßig an),
  sodass Blitz, wenn er sich nach einem Update selbst neu startet, weiterhin
  im Wrapper landet und weiter blockiert, ohne manuelle Neuausrichtung. Der
  Wrapper startet den echten `BlitzReal.exe`-Hardlink neben der installierten
  App.
- **Automatische Update-Prüfung.** Der Launcher prüft die GitHub-Releases und
  bietet beim Start einen bestätigten Download mit angezeigter Größe/Host +
  erhöhte stille Installation an (`-SkipUpdateCheck` schaltet dies ab); die
  Installer-Auswahl (Desktop-Verknüpfung, Update-Schutz) wird über stille
  Updates hinweg gespeichert.
- **Verdrahtung von Verknüpfungen/Autostart.** Vorhandene Blitz-Symbole und der
  Autostart-Wert `Run` werden über den Launcher geleitet, wobei erstmals
  gesehene Originale aufgezeichnet werden, damit sie wiederhergestellt werden
  können.
- **Verifizieren und diagnostizieren.** `verify.py` misst blockierte gegenüber
  erfolgreichen Werbeanfragen; `diagnose.py` gibt einen zum Einfügen sicheren
  Bericht aus (ohne PAC-Inhalte, Domainlisten oder Netlog-URLs).
- **Deinstallation/Wiederherstellung.** Stellt nur Verdrahtungen wieder her,
  die noch auf den Launcher zeigen, und überspringt alles, was inzwischen
  manuell geändert wurde.

## Schnellstart

### Voraussetzungen

- Windows 10 oder 11, PowerShell 5.1 oder neuer (die mitgelieferte ist in
  Ordnung).
- Blitz ist am Standardpfad pro Benutzer installiert
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`), oder übergeben Sie `-Exe` an
  `launch_noads.ps1` für einen anderen Speicherort.
- Python 3.9 oder neuer für den Standard-PAC-Workflow (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`), von
  https://www.python.org/downloads/. Der `py`-Launcher und ein echtes
  `python.exe` auf `PATH` werden erkannt; der Microsoft-Store-`python.exe`
  App Execution Alias ist ein Stub und wird **abgelehnt** — installieren Sie
  den python.org-Build und schalten Sie bei Bedarf den Alias unter Settings > Apps > Advanced
  app settings > App execution aliases aus. Kein Python? `scripts\make_pac.ps1`
  schreibt byteidentische PAC-Dateien.

### Installer (empfohlen)

1. Laden Sie die neueste `BlitzNoAds-Setup-<version>.exe` von der
   [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)-Seite
   herunter und doppelklicken Sie sie. Akzeptieren Sie die UAC-Eingabeaufforderung
   — der Installer erhöht die Rechte, um die Verknüpfungs-Verdrahtung zu
   schreiben. Verifizieren Sie den Download anhand von `SHA256SUMS.txt` auf der
   Release-Seite, wenn eine veröffentlicht ist.
2. Die Exe ist unsigniert, sodass SmartScreen möglicherweise "Windows protected your PC"
   (Windows hat Ihren PC geschützt) anzeigt. Wählen Sie **More info > Run anyway**
   (Weitere Infos > Trotzdem ausführen) nur, wenn Sie sie selbst gebaut haben
   oder der Release-Quelle vertrauen. Antivirus-Erkennungen bei
   Release-Binärdateien: Verwenden Sie die Vorlage für False-Positive-Issues,
   damit exakter Hash und Erkennungsname nachverfolgt werden.
3. Er extrahiert die mitgelieferte App nach `%LOCALAPPDATA%\BlitzNoAds\app`
   (keine systemweiten Dateien), generiert die PAC, richtet die vorhandenen
   Blitz-Verknüpfungen und den Autostart-Wert `Run` über `launch_noads.ps1` neu
   aus und erstellt eine Desktop-Verknüpfung `Blitz (no ads)`. Starten Sie
   Blitz über diese Verknüpfung oder ein beliebiges neu ausgerichtetes Symbol.

Ein Deinstallationseintrag wird unter
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds` registriert,
sodass **Settings > Apps > Installed apps > Blitz NoAds > Uninstall** die
ursprüngliche Verdrahtung über `scripts\uninstall.ps1` wiederherstellt (der
App-Ordner kann danach manuell gelöscht werden). `BlitzNoAds-Clean-<version>.exe`
entfernt Installation, Verdrahtung und Verknüpfungen. Um den Installer stattdessen
lokal zu bauen, führen Sie
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1` aus; die
Ausgabe landet in `build\installer\`.

### Manueller Weg (3 Schritte)

1. **Generieren Sie die PAC** aus der Domainliste (Hunderte beobachteter
   Werbe-, SSP- und Tracker-Domains in `domains.txt`):

   ```powershell
   python scripts\make_pac.py
   ```

   Die Ausgabe geht nach `build\`: `blitz.pac` (lesbar), `blitz-min.pac`
   (kompaktes Regex) und `blitz-pac-url.txt` (prozentkodierte `data:`-URL,
   ~6.1k Zeichen). Ohne Python erzeugt `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` byteidentische Dateien.

2. **Erstellen Sie die Launcher-Verknüpfung**, die `scripts\launch_noads.ps1`
   verborgen ausführt und `--proxy-pac-url="<data URL>" --disable-quic` an
   `Blitz.exe` übergibt (die PAC-URL wird zur Startzeit gelesen; QUIC wird
   deaktiviert, weil UDP keinen HTTP-Proxy durchqueren kann und die PAC
   umgehen würde):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Leiten Sie jedes andere Blitz-Symbol über den Launcher** — Desktop-Verknüpfung,
   Startmenü-Eintrag, Taskleisten-Anheftung und den Autostart-Wert
   `HKCU\...\Run`:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Ohne diesen Schritt startet Blitz beim Start über ein unberührtes Symbol
   (oder bei der Anmeldung) ohne die PAC, und genau so kommen die Werbeanzeigen
   nach einem Update zurück.

Wenn Blitz bereits ohne die PAC (oder mit einer älteren) läuft, startet der
Launcher ihn einmal neu, damit die Blockierung greift.

## So funktioniert es

| Schritt | Was passiert |
|---|---|
| Launcher | `launch_noads.ps1` gleicht zuerst die PAC ab und startet dann Blitz mit `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Gelistete Werbehosts werden an den toten Proxy `127.0.0.1:10009` geleitet und schlagen schnell fehl; sonstiger Blitz-Datenverkehr geht normal durch |
| Proxy-Modus (optional) | `launch_noads.ps1 -UseLocalProxy` startet einen Loopback-Proxy und startet Blitz stattdessen mit `--proxy-server=127.0.0.1:<port> --disable-quic` |

Eine `file://`-PAC-URL wird von diesem Chromium-Build ignoriert (der
PAC-Fetcher läuft in der Netzwerk-Sandbox), weshalb die PAC als `data:`-URL
übergeben wird. Der PAC-Weg ist **best effort**: Der vollständige
Ende-zu-Ende-Nachweis (jede Werbeanfrage schlägt fehl, Blitz voll funktionsfähig)
wurde im Netlog nicht sauber reproduziert.

## Verifizieren und diagnostizieren

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

Ein `verify.py`-PASS benötigt mindestens 5 Werbeanfragen, die alle blockiert
sind, und einen funktionierenden Blitz-CDN-Pfad; weniger Werbeanfragen geben
INCONCLUSIVE (Exit-Code 3) aus statt eines falschen PASS. DNS löst auch unter
der PAC noch auf (die PAC entscheidet, nicht DNS), z. B.
`Resolve-DnsName securepubads.g.doubleclick.net`. Fügen Sie
`build\verify-netlog.json` nicht in ein öffentliches Issue ein — sie enthält
vollständige Anfrage-URLs; teilen Sie stattdessen die Ausgabe von `diagnose.py`.

## Modi

| Modus | Geltungsbereich | Einzeiler |
|---|---|---|
| PAC (Standard) | Nur Blitz-Prozess | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Lokaler Proxy (optional) | Nur Blitz-Prozess | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (aggressiv) | **Systemweit, jede App** | Erhöhter `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

Die Hosts-Blockierung ist nachweislich wirksam (Werbeanfragen schlagen mit
`net_error -105` fehl), blockiert diese Domains aber auch für Ihren Browser und
jede andere App. Der lokale Proxy bindet nur an `127.0.0.1`, ist keine
Sicherheitsgrenze (jeder Prozess desselben Benutzers kann ihn als Relay
nutzen) und ist fail-closed: Wenn er stirbt, hat Blitz kein Netzwerk. Details,
Bedrohungsmodell, Einschränkungen und Live-A/B-Ergebnisse stehen im
ausführlichen Handbuch.

## Einschränkungen

- Werbe-Domains rotieren. `domains.txt` ist eine Momentaufnahme (Hunderte von
  Domains), keine dauerhafte Liste; der Abgleich kodiert nur die eingecheckte
  Liste neu.
- Jede clientseitige Änderung bricht, wenn Blitz den Client oder seinen
  Werbestack aktualisiert. Achten Sie auf die Zeitfenster: Mid-Session-Updates
  werden nur innerhalb der im ausführlichen Handbuch beschriebenen
  Watcher-/Session-Watch-Grenzen behandelt.
- Blitz liefert seine eigene DoH-Konfiguration mit, sodass Hosts-Einträge nur
  respektiert werden, wenn die App auf den System-Resolver zurückfällt — in
  der Praxis hat es funktioniert, kann sich aber zwischen Releases ändern.
- Das Blockieren von Werbung kann gegen die Nutzungsbedingungen von Blitz
  verstoßen. Der unterstützte werbefreie Weg ist Blitz Premium. Nutzen Sie dies
  auf Ihrem eigenen Rechner und auf eigenes Risiko.
- Das Patchen von `app.asar` funktioniert nicht (die App beendet sich mit
  `E6 Error.`), und `scripts/asar_inject.py` bleibt nur als dokumentierte,
  abgelehnte Recherche erhalten.

## Dokumentation

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — ausführliches Handbuch:
  vollständige PAC-Nutzung, PAC aktuell halten, Proxy-Modus (Bedrohungsmodell,
  Einschränkungen, Live-A/B), Hosts-Modus, vollständige Skripttabelle,
  Details zu Verifizieren/Diagnostizieren/Deinstallieren, Cache leeren,
  Domain-Erkennung, Entwicklung/Tests, vollständige Einschränkungen.
- [docs/findings.md](docs/findings.md) — wie die Analyse durchgeführt wurde,
  was gemessen wurde, was fehlschlug und warum.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) —
  Forschungs-/Designnotizen nach v0.1.0.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — Roadmap zur Verringerung von Antivirus-/SmartScreen-Erkennungen
  (Signierungsentscheidung, Release-Transparenz, VirusTotal-Ergebnisse).
- [docs/winget.md](docs/winget.md) — Notizen zur winget-Einreichung:
  Manifest-Entscheidungen, Validierungsnachweise, MOTW-Teststatus,
  PR-Checkliste.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Entwicklung: Nur-Standardbibliothek-Python unter `scripts/`, hermetische
`unittest`-Tests in `tests/` (`python -m unittest discover -s tests -v`); CI
läuft auf `windows-latest`. Die vollständige Liste finden Sie im ausführlichen
Handbuch.

## Sicherheit

Melden Sie Schwachstellen privat über GitHub Security Advisories — siehe
[SECURITY.md](SECURITY.md). Fügen Sie `build\verify-netlog.json` oder
vollständige Anfrage-URLs niemals in ein öffentliches Issue ein; teilen Sie
stattdessen die Ausgabe von `diagnose.py`.

## Richtlinie zur Code-Signierung

Die Signierung ist noch nicht aktiv; der Antrag läuft (siehe
[docs/signpath-setup.md](docs/signpath-setup.md)). Prüfen Sie unsignierte
Builds über `SHA256SUMS.txt` und VirusTotal; Details stehen in der
englischen README.

## Lizenz

Veröffentlicht unter der MIT-Lizenz; den vollständigen Text finden Sie in
[LICENSE](LICENSE). Die mitgelieferte Momentaufnahme der Public Suffix List
wird unter MPL-2.0 vertrieben (siehe [data/README.md](data/README.md)).
