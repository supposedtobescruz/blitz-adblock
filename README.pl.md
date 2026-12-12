[English](README.md) | [Türkçe](README.tr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | **Polski** | [Português (BR)](README.pt-BR.md) | [Français](README.fr.md) | [Русский](README.ru.md)

To tłumaczenie może pozostawać w tyle za angielską wersją główną, która jest autorytatywna.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="baner blitz-adblock: czerwona tarcza z tekstem imNOTpayingUbro i zwiędłą różą nad rozmytym piorunem Blitz"></p>

<p align="center"><b>Blokuj stos reklamowy w aplikacji desktopowej klienta Blitz.gg w systemie Windows — tylko w zakresie Blitza, bez konieczności wprowadzania ogólnosystemowych zmian w DNS lub pliku hosts dla domyślnego podejścia PAC.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="Stan CI"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Najnowsze wydanie"></a>
</p>

> Notatki badawcze i narzędzia, nie fork Blitza. Ścieżka domyślna przekazuje
> URL PAC `data:` tylko do tego procesu Blitza; wszystko inne w systemie
> pozostaje bez zmian. Pełny podręcznik znajduje się w
> [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Spis treści:** [Dlaczego](#dlaczego) · [Funkcje](#funkcje) ·
[Szybki start](#szybki-start) · [Jak to działa](#jak-to-działa) ·
[Weryfikacja i diagnoza](#weryfikacja-i-diagnoza) · [Tryby](#tryby) ·
[Ograniczenia](#ograniczenia) · [Dokumentacja](#dokumentacja) ·
[Bezpieczeństwo](#bezpieczeństwo) · [Licencja](#licencja)

## Dlaczego

Motywacją jest wydajność, a nie filozofia. Gdy Blitz pozostaje bezczynny w
tle, utrzymuje aktywny stos Aditude / Kueez / Primis / Google Ad Manager,
generując dziesiątki żądań ofertowych i pikseli synchronizacji plików
cookie na minutę. Na maszynie, na której działa również gra, objawia się to
obciążeniem procesora w tle i skokami czasu klatki. Ten projekt jest
skierowany tylko do tego ruchu Blitza.

## Funkcje

- **PAC ograniczony do Blitza (domyślny).** Wygenerowany PAC kieruje
  wymienione hosty reklamowe do `127.0.0.1:10009`, portu, na którym nic nie
  nasłuchuje, dzięki czemu te żądania szybko kończą się niepowodzeniem.
- **Automatyczna synchronizacja PAC po aktualizacjach Blitza.** Program
  uruchamiający regeneruje PAC, gdy zmieni się zainstalowana wersja Blitza
  lub lista domen, w tym obserwator aktualizacji, który raz ponownie
  uruchamia Blitza ze świeżym PAC.
- **Opcjonalny tryb lokalnego serwera proxy.** `-UseLocalProxy` kieruje
  Blitza przez mały filtrujący serwer proxy na pętli zwrotnej, który może
  rejestrować zablokowane hosty `CONNECT`; fail-closed.
- **Instalatory exe.** `BlitzNoAds-Setup-<version>.exe` (GUI Fluent lub
  `--silent`) instaluje i poprawia okablowanie;
  `BlitzNoAds-Clean-<version>.exe` usuwa instalację, okablowanie i skróty
  nawet wtedy, gdy folder aplikacji zniknął.
- **Ochrona przed aktualizacjami.** Setup rejestruje przekierowanie IFEO
  (włączone domyślnie), dzięki czemu ponowne uruchomienie Blitza przez
  samego siebie po aktualizacji nadal trafia do wrappera i nadal blokuje,
  bez ręcznego ponownego wskazywania. Wrapper tworzy obok zainstalowanej
  aplikacji prawdziwy hardlink `BlitzReal.exe`.
- **Automatyczne sprawdzanie aktualizacji.** Program uruchamiający
  sprawdza wersje na GitHubie i przy uruchomieniu oferuje potwierdzone
  pobranie z podanym rozmiarem/hostem + cichą instalację z podniesionymi
  uprawnieniami (`-SkipUpdateCheck` wyłącza tę funkcję); wybór instalatora
  (skrót na pulpicie, ochrona przed aktualizacjami) jest zapamiętywany
  między cichymi aktualizacjami.
- **Okablowanie skrótów/autostartu.** Istniejące ikony Blitza i wartość
  `Run` autostartu są kierowane przez program uruchamiający, przy czym
  oryginalne wartości zaobserwowane po raz pierwszy są zapisywane, aby
  można je było przywrócić.
- **Weryfikacja i diagnoza.** `verify.py` mierzy zablokowane względem
  pomyślnych żądań reklamowych; `diagnose.py` wypisuje raport bezpieczny do
  wklejenia (bez zawartości PAC, list domen ani adresów URL netloga).
- **Odinstalowanie/przywracanie.** Przywraca tylko okablowanie, które nadal
  wskazuje program uruchamiający, i pomija wszystko, co zostało w
  międzyczasie zmienione ręcznie.

## Szybki start

### Wymagania wstępne

- Windows 10 lub 11, PowerShell 5.1 lub nowszy (wbudowany wystarczy).
- Blitz zainstalowany w domyślnej ścieżce per-użytkownik
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`) lub przekaż `-Exe` do
  `launch_noads.ps1`, aby wskazać inną lokalizację.
- Python 3.9 lub nowszy dla domyślnego przepływu pracy PAC (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`), z
  https://www.python.org/downloads/. Wykrywany jest program uruchamiający
  `py` oraz prawdziwy `python.exe` w `PATH`; alias wykonania aplikacji
  `python.exe` ze sklepu Microsoft Store jest atrapą (stub) i jest
  **odrzucany** — zainstaluj kompilację z python.org i, w razie potrzeby,
  wyłącz alias w Settings > Apps > Advanced app settings > App execution
  aliases (Ustawienia > Aplikacje > Zaawansowane ustawienia aplikacji >
  Aliasy wykonywania aplikacji). Brak Pythona? `scripts\make_pac.ps1`
  zapisuje pliki PAC identyczne co do bajtu.

### Instalator (zalecany)

1. Pobierz najnowsze `BlitzNoAds-Setup-<version>.exe` ze strony
   [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   i kliknij je dwukrotnie. Zaakceptuj monit UAC — instalator podnosi
   uprawnienia, aby zapisać okablowanie skrótów. Zweryfikuj pobranie
   względem `SHA256SUMS.txt` na stronie wydania, gdy taki plik zostanie
   opublikowany.
2. Plik exe jest niepodpisany, więc SmartScreen może pokazać "Windows
   protected your PC" (Windows chronił Twój komputer). Wybierz **More info >
   Run anyway** (Więcej informacji > Uruchom mimo to) tylko wtedy, gdy sam
   go zbudowałeś lub ufasz źródłu wydania. Wykrycia antywirusa w plikach
   binarnych wydania: użyj szablonu zgłoszenia o fałszywym alarmie, aby
   dokładny hash i nazwa wykrycia były śledzone.
3. Wypakowuje dołączoną aplikację do `%LOCALAPPDATA%\BlitzNoAds\app` (bez
   plików ogólnosystemowych), generuje PAC, ponownie wskazuje istniejące
   skróty Blitza i wartość `Run` autostartu przez `launch_noads.ps1`, oraz
   tworzy skrót `Blitz (no ads)` na pulpicie. Uruchom Blitza przez ten
   skrót lub dowolną przekierowaną ikonę.

Wpis odinstalowywania jest rejestrowany w
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`,
dzięki czemu **Settings > Apps > Installed apps > Blitz NoAds > Uninstall**
przywraca oryginalne okablowanie przez `scripts\uninstall.ps1` (folder
aplikacji można następnie usunąć ręcznie). `BlitzNoAds-Clean-<version>.exe`
usuwa instalację, okablowanie i skróty. Aby zamiast tego zbudować instalator
lokalnie, uruchom
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`;
wynik trafia do `build\installer\`.

### Ścieżka ręczna (3 kroki)

1. **Wygeneruj PAC** z listy domen (setki zaobserwowanych domen
   reklamowych, SSP i trackerów w `domains.txt`):

   ```powershell
   python scripts\make_pac.py
   ```

   Wynik trafia do `build\`: `blitz.pac` (czytelny), `blitz-min.pac`
   (kompaktowy regex) i `blitz-pac-url.txt` (zakodowany procentowo URL
   `data:`, ok. 6.1k znaków). Bez Pythona
   `powershell -ExecutionPolicy Bypass -File scripts\make_pac.ps1` tworzy
   pliki identyczne co do bajtu.

2. **Utwórz skrót programu uruchamiającego**, który uruchamia
   `scripts\launch_noads.ps1` w ukryciu i przekazuje
   `--proxy-pac-url="<data URL>" --disable-quic` do `Blitz.exe` (adres URL
   PAC jest odczytywany w czasie uruchomienia; QUIC jest wyłączony,
   ponieważ UDP nie może przechodzić przez serwer proxy HTTP i omijałby
   PAC):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Skieruj każdą inną ikonę Blitza przez program uruchamiający** — skrót
   na pulpicie, wpis w menu Start, przypięcie do paska zadań oraz wartość
   autostartu `HKCU\...\Run`:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Bez tego uruchomienie z nietkniętej ikony (lub przy logowaniu)
   uruchamia Blitza bez PAC, co powoduje powrót reklam po aktualizacji.

Jeśli Blitz już działa bez PAC (lub ze starszym), program uruchamiający
uruchomi go ponownie raz, aby zastosować blokadę.

## Jak to działa

| Krok | Co się dzieje |
|---|---|
| Program uruchamiający | `launch_noads.ps1` najpierw synchronizuje PAC, a następnie uruchamia Blitza z `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Wymienione hosty reklamowe są kierowane do martwego serwera proxy `127.0.0.1:10009` i szybko kończą się niepowodzeniem; pozostały ruch Blitza przechodzi normalnie |
| Tryb proxy (opcjonalny) | `launch_noads.ps1 -UseLocalProxy` uruchamia serwer proxy na pętli zwrotnej i zamiast tego uruchamia Blitza z `--proxy-server=127.0.0.1:<port> --disable-quic` |

URL PAC `file://` jest ignorowany przez tę kompilację Chromium (pobieranie
PAC działa w piaskownicy sieciowej), dlatego PAC jest przekazywany jako URL
`data:`. Podejście PAC ma charakter **best effort**: pełne sprawdzenie
end-to-end (każde żądanie reklamowe kończy się niepowodzeniem, Blitz jest
w pełni funkcjonalny) nie zostało czysto odtworzone w netlogu.

## Weryfikacja i diagnoza

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

PASS programu `verify.py` wymaga co najmniej 5 żądań reklamowych, z
których każde jest zablokowane, oraz działającej ścieżki CDN Blitza;
mniej żądań reklamowych wypisuje INCONCLUSIVE (kod wyjścia 3) zamiast
fałszywego PASS. DNS nadal rozwiązuje adresy przy PAC (decyduje PAC, nie
DNS), np. `Resolve-DnsName securepubads.g.doubleclick.net`. Nie wklejaj
`build\verify-netlog.json` do publicznego zgłoszenia — zawiera pełne adresy
URL żądań; zamiast tego udostępnij wynik `diagnose.py`.

## Tryby

| Tryb | Zakres | Jedno zdanie |
|---|---|---|
| PAC (domyślny) | Tylko proces Blitza | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Lokalny serwer proxy (opcjonalny) | Tylko proces Blitza | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (agresywny) | **Ogólnosystemowy, każda aplikacja** | Z podniesionymi uprawnieniami `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

Blokada przez hosts jest weryfikowalnie skuteczna (żądania reklamowe
kończą się błędem `net_error -105`), ale blokuje także te domeny dla
Twojej przeglądarki i każdej innej aplikacji. Lokalny serwer proxy wiąże
się tylko z `127.0.0.1`, nie jest granicą bezpieczeństwa (każdy proces tego
samego użytkownika może użyć go jako przekaźnika) i działa w trybie
fail-closed: jeśli przestanie działać, Blitz nie ma sieci. Szczegóły,
model zagrożeń, ograniczenia oraz wyniki A/B na żywo znajdują się w
szczegółowym podręczniku.

## Ograniczenia

- Domeny reklamowe rotują. `domains.txt` jest migawką (setki domen), a nie
  stałą listą; synchronizacja jedynie ponownie koduje listę zawartą w
  repozytorium.
- Każda zmiana po stronie klienta załamuje się, gdy Blitz zaktualizuje
  klienta lub swój stos reklamowy. Okna obserwacji: aktualizacje w trakcie
  sesji są obsługiwane tylko w granicach obserwatora/obserwacji sesji
  opisanych w szczegółowym podręczniku.
- Blitz ma własną konfigurację DoH, więc wpisy hosts są respektowane tylko
  wtedy, gdy aplikacja wraca do systemowego resolvera — działało to w
  praktyce, ale może się zmienić między wydaniami.
- Blokowanie reklam może naruszać warunki korzystania z Blitza. Wspieraną
  ścieżką bez reklam jest Blitz Premium. Używaj tego na własnej maszynie,
  na własne ryzyko.
- Łatanie `app.asar` nie działa (aplikacja kończy działanie z błędem
  `E6 Error.`), a `scripts/asar_inject.py` jest zachowany tylko jako
  udokumentowane, odrzucone badania.

## Dokumentacja

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — szczegółowy podręcznik:
  pełne użycie PAC, utrzymywanie PAC w aktualności, tryb proxy (model
  zagrożeń, ograniczenia, A/B na żywo), tryb hosts, pełna tabela skryptów,
  szczegóły weryfikacji/diagnozy/odinstalowania, czyszczenie pamięci
  podręcznej, odkrywanie domen, rozwój/testy, pełne ograniczenia.
- [docs/findings.md](docs/findings.md) — jak przeprowadzono analizę, co
  zmierzono, co się nie udało i dlaczego.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — notatki
  badawcze/projektowe po v0.1.0.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — plan ograniczania wykryć antywirusa/SmartScreen (decyzja dotycząca
  podpisywania, przejrzystość wydania, wyniki VirusTotal).
- [docs/winget.md](docs/winget.md) — notatki dotyczące zgłoszenia do
  winget: decyzje dotyczące manifestu, dowody walidacji, status testu
  MOTW, lista kontrolna PR.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Rozwój: Python wyłącznie z biblioteką standardową w `scripts/`, hermetyczne
testy `unittest` w `tests/` (`python -m unittest discover -s tests -v`); CI
działa na `windows-latest`. Pełny wykaz znajduje się w szczegółowym
podręczniku.

## Bezpieczeństwo

Zgłaszaj luki prywatnie przez GitHub Security Advisories — zob.
[SECURITY.md](SECURITY.md). Nigdy nie wklejaj `build\verify-netlog.json`
ani pełnych adresów URL żądań do publicznego zgłoszenia; zamiast tego
udostępnij wynik `diagnose.py`.

## Zasady podpisywania kodu

Podpisywanie nie jest jeszcze aktywne; wniosek jest w toku (zobacz
[docs/signpath-setup.md](docs/signpath-setup.md)). Kompilacje bez podpisu
weryfikuj przez `SHA256SUMS.txt` i VirusTotal; szczegóły są w angielskim
README.

## Licencja

Wydane na licencji MIT; pełny tekst znajduje się w [LICENSE](LICENSE).
Dołączona migawka Public Suffix List jest dystrybuowana na warunkach
MPL-2.0 (zob. [data/README.md](data/README.md)).
