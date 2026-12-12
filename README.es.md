[English](README.md) | [Türkçe](README.tr.md) | [Deutsch](README.de.md) | **Español** | [Polski](README.pl.md) | [Português (BR)](README.pt-BR.md) | [Français](README.fr.md) | [Русский](README.ru.md)

Esta traducción puede ir por detrás de la versión maestra en inglés, que es la autoritativa.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="banner de blitz-adblock: escudo rojo con el texto imNOTpayingUbro y una rosa marchita sobre un rayo de Blitz desenfocado"></p>

<p align="center"><b>Bloquea la pila de publicidad dentro de la aplicación del cliente de escritorio de Blitz.gg en Windows — limitada únicamente a Blitz, sin necesidad de cambios de DNS ni de hosts en todo el sistema para el enfoque PAC predeterminado.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="Estado de CI"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Última versión"></a>
</p>

> Notas de investigación y herramientas, no un fork de Blitz. La ruta
> predeterminada pasa una URL PAC `data:` solo a este proceso de Blitz; todo lo
> demás en el sistema no se ve afectado. El manual completo está en
> [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Contenido:** [Por qué](#por-qué) · [Características](#características) ·
[Inicio rápido](#inicio-rápido) · [Cómo funciona](#cómo-funciona) ·
[Verificar y diagnosticar](#verificar-y-diagnosticar) · [Modos](#modos) ·
[Advertencias](#advertencias) · [Documentación](#documentación) ·
[Seguridad](#seguridad) · [Licencia](#licencia)

## Por qué

La motivación es el rendimiento, no la filosofía. Mientras Blitz permanece
inactivo en segundo plano, mantiene activa la pila de Aditude / Kueez /
Primis / Google Ad Manager, generando decenas de solicitudes de puja y
píxeles de sincronización de cookies por minuto. En una máquina que también
ejecuta un juego, eso se manifiesta como carga de CPU en segundo plano y
picos en el tiempo por fotograma. Este proyecto apunta únicamente a ese
tráfico de Blitz.

## Características

- **PAC con ámbito limitado a Blitz (predeterminado).** Un PAC generado
  enruta los hosts publicitarios enumerados a `127.0.0.1:10009`, un puerto
  en el que nada escucha, de modo que esas solicitudes fallan rápidamente.
- **Sincronización automática del PAC tras las actualizaciones de Blitz.**
  El lanzador regenera el PAC cuando cambia la versión instalada de Blitz o
  la lista de dominios, incluido un vigilante de actualizaciones que
  reinicia Blitz una vez con el PAC actualizado.
- **Modo de proxy local opcional.** `-UseLocalProxy` enruta Blitz a través
  de un pequeño proxy de filtrado en loopback que puede registrar los hosts
  `CONNECT` bloqueados; fail-closed.
- **Instaladores exe.** `BlitzNoAds-Setup-<version>.exe` (GUI Fluent o
  `--silent`) instala y parchea el cableado; `BlitzNoAds-Clean-<version>.exe`
  elimina la instalación, el cableado y los accesos directos incluso cuando
  la carpeta de la aplicación ya no existe.
- **Protección frente a actualizaciones.** Setup registra una redirección
  IFEO (activada de forma predeterminada) para que, cuando Blitz se relance
  a sí mismo tras una actualización, siga llegando al envoltorio y continúe
  bloqueando, sin necesidad de volver a apuntarlo manualmente. El envoltorio
  crea junto a la aplicación instalada el hardlink real `BlitzReal.exe`.
- **Comprobación automática de actualizaciones.** El lanzador comprueba las
  versiones de GitHub y ofrece, al iniciar, una descarga confirmada que
  muestra el tamaño/host + instalación silenciosa elevada
  (`-SkipUpdateCheck` lo desactiva); la elección del instalador (acceso
  directo en el escritorio, protección frente a actualizaciones) se recuerda
  entre actualizaciones silenciosas.
- **Cableado de accesos directos/inicio automático.** Los iconos de Blitz
  existentes y el valor `Run` de inicio automático se enrutan a través del
  lanzador, y los valores originales vistos por primera vez se registran
  para poder restaurarlos.
- **Verificar y diagnosticar.** `verify.py` mide las solicitudes
  publicitarias bloqueadas frente a las exitosas; `diagnose.py` imprime un
  informe seguro para pegar (sin contenido del PAC, listas de dominios ni
  URL del netlog).
- **Desinstalación/restauración.** Restaura únicamente el cableado que
  todavía apunta al lanzador y omite todo lo que se haya cambiado
  manualmente mientras tanto.

## Inicio rápido

### Requisitos previos

- Windows 10 u 11, PowerShell 5.1 o más nuevo (el incluido es válido).
- Blitz instalado en la ruta predeterminada por usuario
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`), o pasa `-Exe` a
  `launch_noads.ps1` para una ubicación diferente.
- Python 3.9 o más nuevo para el flujo de trabajo PAC predeterminado
  (`make_pac.py`, `sync_pac.py`, `watch_update.py`, `verify.py`), desde
  https://www.python.org/downloads/. Se detectan el lanzador `py` y un
  `python.exe` real en `PATH`; el alias de ejecución de la aplicación
  `python.exe` de Microsoft Store es un stub y se **rechaza** — instala la
  compilación de python.org y, si es necesario, desactiva el alias en
  Settings > Apps > Advanced app settings > App execution aliases
  (Configuración > Aplicaciones > Configuración avanzada de aplicaciones >
  Alias de ejecución de aplicaciones). ¿Sin Python? `scripts\make_pac.ps1`
  escribe archivos PAC idénticos a nivel de bytes.

### Instalador (recomendado)

1. Descarga el `BlitzNoAds-Setup-<version>.exe` más reciente desde la
   página de [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   y haz doble clic en él. Acepta el aviso de UAC — el instalador se eleva
   para escribir el cableado de accesos directos. Verifica la descarga
   contra `SHA256SUMS.txt` en la página de la versión cuando se publique
   uno.
2. El exe no está firmado, por lo que SmartScreen puede mostrar "Windows
   protected your PC" (Windows protegió tu PC). Elige **More info > Run
   anyway** (Más información > Ejecutar de todos modos) solo si lo
   compilaste tú o confías en la fuente de la versión. Detecciones de
   antivirus en binarios de las versiones: usa la plantilla de incidencia
   por falso positivo para que se rastreen el hash exacto y el nombre de la
   detección.
3. Extrae la aplicación incluida en `%LOCALAPPDATA%\BlitzNoAds\app` (sin
   archivos en todo el sistema), genera el PAC, vuelve a apuntar los accesos
   directos de Blitz existentes y el valor `Run` de inicio automático a
   través de `launch_noads.ps1`, y crea un acceso directo
   `Blitz (no ads)` en el escritorio. Inicia Blitz a través de ese acceso
   directo o de cualquier icono redirigido.

Se registra una entrada de desinstalación en
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`, de
modo que **Settings > Apps > Installed apps > Blitz NoAds > Uninstall**
restaura el cableado original mediante `scripts\uninstall.ps1` (la carpeta
de la aplicación puede eliminarse manualmente después).
`BlitzNoAds-Clean-<version>.exe` elimina la instalación, el cableado y los
accesos directos. Para compilar el instalador localmente en su lugar,
ejecuta `powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`;
la salida va a `build\installer\`.

### Ruta manual (3 pasos)

1. **Genera el PAC** desde la lista de dominios (cientos de dominios
   observados de publicidad, SSP y rastreadores en `domains.txt`):

   ```powershell
   python scripts\make_pac.py
   ```

   La salida va a `build\`: `blitz.pac` (legible), `blitz-min.pac` (regex
   compacta) y `blitz-pac-url.txt` (URL `data:` codificada en porcentaje,
   ~6.1k caracteres). Sin Python, `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` produce archivos idénticos a nivel de bytes.

2. **Crea el acceso directo del lanzador**, que ejecuta
   `scripts\launch_noads.ps1` oculto y pasa
   `--proxy-pac-url="<data URL>" --disable-quic` a `Blitz.exe` (la URL del
   PAC se lee en el momento del inicio; QUIC se desactiva porque UDP no
   puede atravesar un proxy HTTP y eludiría el PAC):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Enruta todos los demás iconos de Blitz a través del lanzador** —
   acceso directo del escritorio, entrada del menú Inicio, acceso fijado a
   la barra de tareas y el valor de inicio automático `HKCU\...\Run`:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Sin esto, iniciar desde un icono intacto (o al iniciar sesión) arranca
   Blitz sin el PAC, que es como vuelven los anuncios después de una
   actualización.

Si Blitz ya se está ejecutando sin el PAC (o con uno anterior), el lanzador
lo reinicia una vez para que se aplique el bloqueo.

## Cómo funciona

| Paso | Qué sucede |
|---|---|
| Lanzador | `launch_noads.ps1` sincroniza primero el PAC, y después inicia Blitz con `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Los hosts publicitarios enumerados se enrutan al proxy muerto `127.0.0.1:10009` y fallan rápidamente; el resto del tráfico de Blitz pasa con normalidad |
| Modo proxy (opcional) | `launch_noads.ps1 -UseLocalProxy` inicia un proxy de loopback e inicia Blitz con `--proxy-server=127.0.0.1:<port> --disable-quic` en su lugar |

Una URL PAC `file://` es ignorada por esta compilación de Chromium (el
módulo de obtención del PAC se ejecuta en la zona aislada de red), por lo
que el PAC se pasa como URL `data:`. La ruta del PAC es **de mejor
esfuerzo**: la prueba completa de extremo a extremo (todas las solicitudes
publicitarias fallan, Blitz funciona por completo) no se reprodujo
limpiamente en el netlog.

## Verificar y diagnosticar

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

Un PASS de `verify.py` necesita al menos 5 solicitudes publicitarias con
todas bloqueadas y una ruta de CDN de Blitz operativa; menos solicitudes
publicitarias imprimen INCONCLUSIVE (código de salida 3) en lugar de un
falso PASS. DNS sigue resolviendo con el PAC (decide el PAC, no DNS), p.
ej. `Resolve-DnsName securepubads.g.doubleclick.net`. No pegues
`build\verify-netlog.json` en una incidencia pública — contiene URL de
solicitudes completas; comparte en su lugar la salida de `diagnose.py`.

## Modos

| Modo | Alcance | Resumen en una línea |
|---|---|---|
| PAC (predeterminado) | Solo el proceso de Blitz | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Proxy local (opcional) | Solo el proceso de Blitz | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (agresivo) | **En todo el sistema, cada aplicación** | `scripts\hosts_apply.ps1` elevado / `scripts\hosts_revert.ps1` |

El bloqueo por hosts es verificablemente eficaz (las solicitudes
publicitarias fallan con `net_error -105`) pero también bloquea esos
dominios para tu navegador y para todas las demás aplicaciones. El proxy
local se enlaza solo a `127.0.0.1`, no es un límite de seguridad (cualquier
proceso del mismo usuario puede usarlo como relé) y es fail-closed: si
muere, Blitz se queda sin red. Los detalles, el modelo de amenazas, las
limitaciones y los resultados A/B en vivo están en el manual detallado.

## Advertencias

- Los dominios publicitarios rotan. `domains.txt` es una instantánea
  (cientos de dominios), no una lista permanente; la sincronización solo
  vuelve a codificar la lista incluida en el repositorio.
- Cualquier cambio del lado del cliente se rompe cuando Blitz actualiza el
  cliente o su pila publicitaria. Ventanas de vigilancia: las
  actualizaciones a mitad de sesión solo se gestionan dentro de los límites
  del vigilante/de vigilancia de sesión descritos en el manual detallado.
- Blitz incluye su propia configuración DoH, por lo que las entradas de
  hosts solo se respetan si la aplicación vuelve al resolver del sistema —
  funcionó en la práctica, pero puede cambiar entre versiones.
- Bloquear anuncios puede entrar en conflicto con las condiciones de
  servicio de Blitz. La vía compatible sin anuncios es Blitz Premium.
  Úsalo en tu propia máquina, bajo tu propio riesgo.
- Parchear `app.asar` no funciona (la aplicación sale con `E6 Error.`), y
  `scripts/asar_inject.py` se conserva solo como investigación documentada
  y rechazada.

## Documentación

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — manual detallado: uso
  completo del PAC, mantener el PAC al día, modo proxy (modelo de amenazas,
  limitaciones, A/B en vivo), modo hosts, tabla completa de scripts,
  detalles de verificar/diagnosticar/desinstalar, limpieza de caché,
  descubrimiento de dominios, desarrollo/pruebas, advertencias completas.
- [docs/findings.md](docs/findings.md) — cómo se hizo el análisis, qué se
  midió, qué falló y por qué.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — notas de
  investigación/diseño posteriores a v0.1.0.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — hoja de ruta de reducción de antivirus/SmartScreen (decisión de firma,
  transparencia de versiones, resultados de VirusTotal).
- [docs/winget.md](docs/winget.md) — notas de envío a winget: decisiones
  del manifiesto, evidencia de validación, estado de la prueba MOTW, lista
  de verificación de la PR.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Desarrollo: Python solo con biblioteca estándar en `scripts/`, pruebas
herméticas `unittest` en `tests/`
(`python -m unittest discover -s tests -v`); CI se ejecuta en
`windows-latest`. Consulta el manual detallado para la lista completa.

## Seguridad

Informa de vulnerabilidades en privado mediante GitHub Security Advisories —
consulta [SECURITY.md](SECURITY.md). Nunca pegues `build\verify-netlog.json`
ni URL de solicitudes completas en una incidencia pública; comparte en su
lugar la salida de `diagnose.py`.

## Política de firma de código

La firma aún no está activa; la solicitud está en curso (véase
[docs/signpath-setup.md](docs/signpath-setup.md)). Verifica las
compilaciones sin firmar con `SHA256SUMS.txt` y VirusTotal; los detalles
están en el README en inglés.

## Licencia

Publicado bajo la Licencia MIT; consulta [LICENSE](LICENSE) para el texto
completo. La instantánea incluida de la Public Suffix List se distribuye
bajo MPL-2.0 (consulta [data/README.md](data/README.md)).
