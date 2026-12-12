[English](README.md) | [Türkçe](README.tr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Polski](README.pl.md) | [Português (BR)](README.pt-BR.md) | **Français** | [Русский](README.ru.md)
Note : cette traduction peut être en retard par rapport au fichier maître en anglais, qui fait foi.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="bannière blitz-adblock : bouclier rouge avec le texte imNOTpayingUbro et une rose fanée sur un éclair Blitz flou"></p>

<p align="center"><b>Bloquez la pile publicitaire intégrée au client de bureau Blitz.gg sous Windows — limitée au seul Blitz, sans nécessiter de modifications DNS ou de hosts à l'échelle du système pour l'approche PAC par défaut.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="Statut CI"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Dernière version"></a>
</p>

> Notes de recherche et outils, et non un fork de Blitz. Le chemin par défaut transmet une
> URL PAC `data:` à ce seul processus Blitz ; tout le reste du système n'est pas
> affecté. Le manuel complet se trouve dans [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Contenu :** [Pourquoi](#pourquoi) · [Fonctionnalités](#fonctionnalités) · [Démarrage rapide](#démarrage-rapide) ·
[Fonctionnement](#fonctionnement) · [Vérifier et diagnostiquer](#vérifier-et-diagnostiquer) ·
[Modes](#modes) · [Réserves](#réserves) · [Documentation](#documentation) · [Sécurité](#sécurité) ·
[Licence](#licence)

## Pourquoi

La motivation est la performance, pas la philosophie. Pendant que Blitz tourne en arrière-plan
au repos, il maintient active la pile Aditude / Kueez / Primis / Google Ad Manager,
en générant des dizaines de requêtes d'enchères et de pixels de synchronisation de cookies par minute.
Sur une machine qui exécute également un jeu, cela se traduit par une charge CPU en arrière-plan
et des pics de temps d'image. Ce projet ne cible que ce trafic de Blitz.

## Fonctionnalités

- **PAC limité à Blitz (par défaut).** Un PAC généré route les hôtes publicitaires listés vers
  `127.0.0.1:10009`, un port sur lequel rien n'écoute, de sorte que ces requêtes échouent rapidement.
- **Synchronisation automatique du PAC après les mises à jour de Blitz.** Le lanceur régénère le PAC lorsque
  la version installée de Blitz ou la liste de domaines change, y compris un
  observateur de mises à jour qui redémarre Blitz une fois avec le PAC à jour.
- **Mode proxy local optionnel.** `-UseLocalProxy` fait passer Blitz par un petit
  proxy de filtrage en boucle locale qui peut journaliser les hôtes `CONNECT` bloqués ; fail-closed.
- **Exécutables d'installation.** `BlitzNoAds-Setup-<version>.exe` (GUI Fluent ou
  `--silent`) installe et corrige le câblage ; `BlitzNoAds-Clean-<version>.exe`
  supprime l'installation, le câblage et les raccourcis même lorsque le dossier de l'application a disparu.
- **Protection contre les mises à jour.** Le programme d'installation enregistre une redirection IFEO (activée
  par défaut) afin que Blitz, lorsqu'il se relance après une mise à jour, aboutisse toujours dans le wrapper et
  continue de bloquer, sans re-ciblage manuel. Le wrapper lance le lien physique réel
  `BlitzReal.exe` à côté de l'application installée.
- **Vérification automatique des mises à jour.** Le lanceur vérifie les versions sur GitHub et propose un
  téléchargement confirmé, taille/hôte affichés, + installation silencieuse élevée au lancement
  (`-SkipUpdateCheck` permet de s'y soustraire) ; le choix de l'installateur (raccourci sur le bureau,
  protection contre les mises à jour) est mémorisé d'une mise à jour silencieuse à l'autre.
- **Câblage raccourcis/démarrage automatique.** Les icônes Blitz existantes et la valeur `Run` de
  démarrage automatique sont routées via le lanceur, les originaux vus pour la première fois étant enregistrés
  afin de pouvoir être restaurés.
- **Vérifier et diagnostiquer.** `verify.py` mesure les requêtes publicitaires bloquées par rapport aux réussies ;
  `diagnose.py` affiche un rapport sûr à coller (aucun contenu de PAC, aucune liste de
  domaines ni URL de netlog).
- **Désinstallation/restauration.** Restaure uniquement le câblage qui pointe toujours vers le
  lanceur, et ignore tout ce qui a été modifié manuellement entre-temps.

## Démarrage rapide

### Prérequis

- Windows 10 ou 11, PowerShell 5.1 ou plus récent (celui fourni convient).
- Blitz installé au chemin par défaut par utilisateur
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`), ou passez `-Exe` à
  `launch_noads.ps1` pour un autre emplacement.
- Python 3.9 ou plus récent pour le flux de travail PAC par défaut (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`), depuis
  https://www.python.org/downloads/. Le lanceur `py` et un véritable
  `python.exe` dans le `PATH` sont détectés ; l'alias d'exécution d'application `python.exe` du Microsoft Store
  est un stub et est **rejeté** — installez la version de python.org
  et, si nécessaire, désactivez l'alias sous Settings > Apps > Advanced
  app settings > App execution aliases. Pas de Python ? `scripts\make_pac.ps1`
  écrit des fichiers PAC identiques octet pour octet.

### Programme d'installation (recommandé)

1. Téléchargez le dernier `BlitzNoAds-Setup-<version>.exe` depuis la
   page [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   et double-cliquez dessus. Acceptez l'invite UAC — l'installateur
   s'élève pour écrire le câblage des raccourcis. Vérifiez le téléchargement par rapport au
   `SHA256SUMS.txt` de la page de version lorsqu'un tel fichier est publié.
2. L'exe n'est pas signé, SmartScreen peut donc afficher "Windows protected your PC".
   Choisissez **More info > Run anyway** uniquement si vous l'avez compilé vous-même ou si vous faites confiance
   à la source de la version. Détections antivirus sur les binaires de version : utilisez le
   modèle d'issue de faux positif afin que le hash exact et le nom de la détection soient
   suivis.
3. Il extrait l'application incluse vers `%LOCALAPPDATA%\BlitzNoAds\app` (aucun
   fichier à l'échelle du système), génère le PAC, recible les raccourcis Blitz existants
   et la valeur `Run` de démarrage automatique via `launch_noads.ps1`, et
   crée un raccourci sur le bureau `Blitz (no ads)`. Lancez Blitz via ce
   raccourci ou toute icône reciblée.

Une entrée de désinstallation est enregistrée sous
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`, de sorte que
**Settings > Apps > Installed apps > Blitz NoAds > Uninstall** restaure le
câblage d'origine via `scripts\uninstall.ps1` (le dossier de l'application peut ensuite être
supprimé manuellement). `BlitzNoAds-Clean-<version>.exe` supprime l'installation, le câblage
et les raccourcis. Pour compiler l'installateur localement à la place, exécutez
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1` ;
la sortie arrive dans `build\installer\`.

### Voie manuelle (3 étapes)

1. **Générez le PAC** à partir de la liste de domaines (des centaines de domaines publicitaires, SSP
   et de traqueurs observés dans `domains.txt`) :

   ```powershell
   python scripts\make_pac.py
   ```

   La sortie va dans `build\` : `blitz.pac` (lisible), `blitz-min.pac` (regex
   compacte) et `blitz-pac-url.txt` (URL `data:` percent-encodée, ~6.1k
   caractères). Sans Python, `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` produit des fichiers identiques octet pour octet.

2. **Créez le raccourci du lanceur**, qui exécute `scripts\launch_noads.ps1`
   masqué et transmet `--proxy-pac-url="<data URL>" --disable-quic` à
   `Blitz.exe` (l'URL du PAC est lue au moment du lancement ; QUIC est désactivé car
   UDP ne peut pas traverser un proxy HTTP et contournerait le PAC) :

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Routez toutes les autres icônes Blitz via le lanceur** — raccourci sur le bureau,
   entrée du menu Démarrer, épinglage à la barre des tâches et valeur de démarrage automatique `HKCU\...\Run` :

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Sans cela, lancer depuis une icône intacte (ou à la connexion) démarre Blitz
   sans le PAC, ce qui explique le retour des publicités après une mise à jour.

Si Blitz tourne déjà sans le PAC (ou avec un PAC plus ancien), le
lanceur le redémarre une fois afin que le blocage s'applique.

## Fonctionnement

| Étape | Ce qui se passe |
|---|---|
| Lanceur | `launch_noads.ps1` synchronise d'abord le PAC, puis démarre Blitz avec `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Les hôtes publicitaires listés sont routés vers le proxy mort `127.0.0.1:10009` et échouent rapidement ; le reste du trafic Blitz passe normalement |
| Mode proxy (optionnel) | `launch_noads.ps1 -UseLocalProxy` démarre un proxy en boucle locale et lance Blitz avec `--proxy-server=127.0.0.1:<port> --disable-quic` à la place |

Une URL PAC `file://` est ignorée par cette compilation de Chromium (le récupérateur du PAC tourne
dans le bac à sable réseau), ce qui explique que le PAC soit transmis sous forme d'URL `data:`.
Le chemin du PAC relève du **best effort** : la preuve complète de bout en bout (chaque requête publicitaire
échouant, Blitz entièrement fonctionnel) n'a pas été reproduite proprement dans le netlog.

## Vérifier et diagnostiquer

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

Un PASS de `verify.py` exige au moins 5 requêtes publicitaires toutes bloquées et un
chemin CDN Blitz fonctionnel ; moins de requêtes publicitaires affichent INCONCLUSIVE (code de sortie 3)
au lieu d'un faux PASS. Le DNS se résout toujours sous le PAC (c'est le PAC qui décide,
pas le DNS), par exemple `Resolve-DnsName securepubads.g.doubleclick.net`. Ne collez pas
`build\verify-netlog.json` dans une issue publique — il contient des URL de requêtes complètes ;
partagez plutôt la sortie de `diagnose.py`.

## Modes

| Mode | Portée | One-liner |
|---|---|---|
| PAC (par défaut) | Processus Blitz uniquement | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Proxy local (optionnel) | Processus Blitz uniquement | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (agressif) | **À l'échelle du système, toutes les applications** | Élevé `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

Le blocage par hosts est vérifiablement efficace (les requêtes publicitaires échouent avec
`net_error -105`) mais il bloque aussi ces domaines pour votre navigateur et
toutes les autres applications. Le proxy local ne se lie qu'à `127.0.0.1`, n'est pas une
frontière de sécurité (tout processus du même utilisateur peut l'utiliser comme relais), et est
fail-closed : s'il meurt, Blitz n'a plus de réseau. Les détails, le modèle de menace,
les limitations et les résultats A/B en conditions réelles se trouvent dans le manuel détaillé.

## Réserves

- Les domaines publicitaires tournent. `domains.txt` est un instantané (des centaines de domaines), pas
  une liste permanente ; la synchronisation ne fait que ré-encoder la liste versionnée.
- Tout changement côté client casse lorsque Blitz met à jour le client ou sa pile
  publicitaire. Surveillez les fenêtres : les mises à jour en pleine session ne sont gérées que dans les
  limites de l'observateur/de surveillance de session décrites dans le manuel détaillé.
- Blitz fournit sa propre configuration DoH, les entrées hosts ne sont donc respectées que
  si l'application retombe sur le résolveur système — cela a fonctionné en pratique, mais
  cela peut changer entre les versions.
- Bloquer les publicités peut entrer en conflit avec les conditions d'utilisation de Blitz. La voie sans publicité
  prise en charge est Blitz Premium. Utilisez ceci sur votre propre machine, à vos
  propres risques.
- Corriger `app.asar` ne fonctionne pas (l'application se termine avec `E6 Error.`), et
  `scripts/asar_inject.py` n'est conservé que comme recherche documentée et rejetée.

## Documentation

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — manuel détaillé : usage complet du PAC,
  maintien du PAC à jour, mode proxy (modèle de menace, limitations,
  A/B en conditions réelles), mode hosts, tableau complet des scripts, détails verify/diagnose/uninstall,
  vidage du cache, découverte de domaines, développement/tests, réserves complètes.
- [docs/findings.md](docs/findings.md) — comment l'analyse a été menée, ce qui a été
  mesuré, ce qui a échoué et pourquoi.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — notes de recherche/conception
  post-v0.1.0.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — feuille de route de réduction antivirus/SmartScreen (décision de signature, transparence des versions,
  résultats VirusTotal).
- [docs/winget.md](docs/winget.md) — notes de soumission winget : décisions de manifeste,
  preuves de validation, statut du test MOTW, checklist de PR.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Développement : Python bibliothèque standard uniquement sous `scripts/`, tests hermétiques `unittest`
dans `tests/` (`python -m unittest discover -s tests -v`) ; la CI tourne sur
`windows-latest`. Voir le manuel détaillé pour la liste complète.

## Sécurité

Signalez les vulnérabilités en privé via GitHub Security Advisories — voir
[SECURITY.md](SECURITY.md). Ne collez jamais `build\verify-netlog.json` ni des URL de requêtes complètes
dans une issue publique ; partagez plutôt la sortie de `diagnose.py`.

## Politique de signature de code

La signature n'est pas encore active ; la demande est en cours (voir
[docs/signpath-setup.md](docs/signpath-setup.md)). Vérifiez les builds non
signés via `SHA256SUMS.txt` et VirusTotal ; les détails sont dans le README
en anglais.

## Licence

Publié sous la licence MIT ; voir [LICENSE](LICENSE) pour le texte complet.
L'instantané de la Public Suffix List fourni est distribué sous MPL-2.0
(voir [data/README.md](data/README.md)).
