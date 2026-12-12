[English](README.md) | [Türkçe](README.tr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Polski](README.pl.md) | **Português (BR)** | [Français](README.fr.md) | [Русский](README.ru.md)
Nota: esta tradução pode estar desatualizada em relação ao original em inglês, que é a versão autoritativa.

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="banner do blitz-adblock: escudo vermelho com o texto imNOTpayingUbro e uma rosa murcha sobre um raio do Blitz desfocado"></p>

<p align="center"><b>Bloqueie a pilha de publicidade dentro do aplicativo do cliente desktop do Blitz.gg no Windows — restrito apenas ao Blitz, sem necessidade de alterações de DNS ou de hosts em todo o sistema para a abordagem PAC padrão.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="Status do CI"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Lançamento mais recente"></a>
</p>

> Notas de pesquisa e ferramentas, não um fork do Blitz. O caminho padrão passa
> uma URL PAC `data:` apenas para este processo do Blitz; todo o restante do sistema é
> não afetado. O manual completo está em [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Conteúdo:** [Por quê](#por-quê) · [Recursos](#recursos) · [Início rápido](#início-rápido) ·
[Como funciona](#como-funciona) · [Verificar e diagnosticar](#verificar-e-diagnosticar) ·
[Modos](#modos) · [Ressalvas](#ressalvas) · [Documentação](#documentação) · [Segurança](#segurança) ·
[Licença](#licença)

## Por quê

A motivação é desempenho, não filosofia. Enquanto o Blitz fica ocioso em
segundo plano, ele mantém ativa a pilha Aditude / Kueez / Primis / Google Ad Manager,
gerando dezenas de solicitações de lance e pixels de sincronização de cookies por minuto.
Em uma máquina que também está executando um jogo, isso aparece como carga de CPU em
segundo plano e picos no tempo de frame. Este projeto visa apenas esse tráfego do Blitz.

## Recursos

- **PAC restrito ao Blitz (padrão).** Um PAC gerado roteia os hosts de anúncios listados para
  `127.0.0.1:10009`, uma porta em que nada escuta, para que essas solicitações falhem rapidamente.
- **Sincronização automática do PAC após atualizações do Blitz.** O launcher regenera o PAC quando
  a versão instalada do Blitz ou a lista de domínios muda, incluindo um
  observador de atualizações que reinicia o Blitz uma vez com o PAC atualizado.
- **Modo de proxy local opcional.** `-UseLocalProxy` roteia o Blitz por um pequeno
  proxy de filtragem em loopback que pode registrar os hosts `CONNECT` bloqueados; fail-closed.
- **Instaladores executáveis.** `BlitzNoAds-Setup-<version>.exe` (GUI Fluent ou
  `--silent`) instala e corrige a fiação; `BlitzNoAds-Clean-<version>.exe`
  remove a instalação, a fiação e os atalhos mesmo quando a pasta do aplicativo não existe mais.
- **Proteção contra atualizações.** O instalador registra um redirecionamento IFEO (ativado
  por padrão) para que o Blitz, ao se relançar após uma atualização, ainda caia no wrapper e
  continue bloqueando, sem retarget manual. O wrapper gera o hardlink real
  `BlitzReal.exe` ao lado do aplicativo instalado.
- **Verificação automática de atualização.** O launcher verifica os lançamentos no GitHub e oferece um
  download confirmado, com tamanho/host exibidos, + instalação silenciosa elevada no lançamento
  (`-SkipUpdateCheck` desativa); a escolha do instalador (atalho na área de trabalho,
  proteção contra atualizações) é lembrada entre atualizações silenciosas.
- **Fiação de atalhos/inicialização automática.** Os ícones existentes do Blitz e o valor `Run` de
  inicialização automática são roteados pelo launcher, com os originais vistos pela primeira vez registrados
  para que possam ser restaurados.
- **Verificar e diagnosticar.** `verify.py` mede as solicitações de anúncios bloqueadas vs. bem-sucedidas;
  `diagnose.py` imprime um relatório seguro para colar (sem conteúdo do PAC, listas de
  domínios ou URLs de netlog).
- **Desinstalação/restauração.** Restaura apenas a fiação que ainda aponta para o
  launcher e ignora qualquer coisa alterada manualmente nesse meio-tempo.

## Início rápido

### Pré-requisitos

- Windows 10 ou 11, PowerShell 5.1 ou mais recente (o incluído serve).
- Blitz instalado no caminho padrão por usuário
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`), ou passe `-Exe` para
  `launch_noads.ps1` para um local diferente.
- Python 3.9 ou mais recente para o fluxo de trabalho PAC padrão (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`), de
  https://www.python.org/downloads/. O launcher `py` e um `python.exe` real
  no `PATH` são detectados; o Alias de Execução de Aplicativo `python.exe` da Microsoft Store
  é um stub e é **rejeitado** — instale a versão do python.org
  e, se necessário, desligue o alias em Settings > Apps > Advanced
  app settings > App execution aliases. Sem Python? `scripts\make_pac.ps1`
  escreve arquivos PAC byte a byte idênticos.

### Instalador (recomendado)

1. Baixe o `BlitzNoAds-Setup-<version>.exe` mais recente da
   página de [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   e clique duas vezes nele. Aceite o prompt do UAC — o instalador
   se eleva para escrever a fiação dos atalhos. Verifique o download em relação ao
   `SHA256SUMS.txt` na página do lançamento quando um for publicado.
2. O exe não é assinado, então o SmartScreen pode mostrar "Windows protected your PC".
   Escolha **More info > Run anyway** somente se você o compilou por conta própria ou confia
   na fonte do lançamento. Detecções de antivírus em binários de lançamento: use o
   modelo de issue de falso positivo para que o hash exato e o nome da detecção sejam
   rastreados.
3. Ele extrai o aplicativo incluído para `%LOCALAPPDATA%\BlitzNoAds\app` (sem
   arquivos em todo o sistema), gera o PAC, retargeta os atalhos existentes do Blitz
   e o valor `Run` de inicialização automática por meio de `launch_noads.ps1`, e
   cria um atalho na área de trabalho `Blitz (no ads)`. Inicie o Blitz por esse
   atalho ou por qualquer ícone retargetado.

Uma entrada de desinstalação é registrada em
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`, então
**Settings > Apps > Installed apps > Blitz NoAds > Uninstall** restaura a
fiação original por meio de `scripts\uninstall.ps1` (a pasta do aplicativo pode então ser
excluída manualmente). `BlitzNoAds-Clean-<version>.exe` remove a instalação, a fiação
e os atalhos. Para compilar o instalador localmente, execute
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`;
a saída vai para `build\installer\`.

### Caminho manual (3 etapas)

1. **Gere o PAC** a partir da lista de domínios (centenas de domínios observados de anúncios, SSP
   e rastreadores em `domains.txt`):

   ```powershell
   python scripts\make_pac.py
   ```

   A saída vai para `build\`: `blitz.pac` (legível), `blitz-min.pac` (regex
   compacto) e `blitz-pac-url.txt` (URL `data:` codificada em percentual, ~6.1k
   caracteres). Sem Python, `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` produz arquivos byte a byte idênticos.

2. **Crie o atalho do launcher**, que executa `scripts\launch_noads.ps1`
   oculto e passa `--proxy-pac-url="<data URL>" --disable-quic` para
   `Blitz.exe` (a URL do PAC é lida no momento do lançamento; o QUIC é desativado porque
   UDP não pode atravessar um proxy HTTP e ignoraria o PAC):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Roteie todos os outros ícones do Blitz pelo launcher** — atalho da área de trabalho,
   entrada do Menu Iniciar, afixação na barra de tarefas e o valor de inicialização automática `HKCU\...\Run`:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Sem isso, iniciar a partir de um ícone intacto (ou no login) inicia o Blitz
   sem o PAC, que é como os anúncios voltam após uma atualização.

Se o Blitz já estiver em execução sem o PAC (ou com um PAC mais antigo), o
launcher o reinicia uma vez para que o bloqueio seja aplicado.

## Como funciona

| Etapa | O que acontece |
|---|---|
| Launcher | `launch_noads.ps1` sincroniza o PAC primeiro, depois inicia o Blitz com `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Os hosts de anúncios listados são roteados para o proxy morto `127.0.0.1:10009` e falham rapidamente; outro tráfego do Blitz passa normalmente |
| Modo proxy (opcional) | `launch_noads.ps1 -UseLocalProxy` inicia um proxy em loopback e inicia o Blitz com `--proxy-server=127.0.0.1:<port> --disable-quic` em vez disso |

Uma URL PAC `file://` é ignorada por esta compilação do Chromium (o buscador do PAC executa
na sandbox de rede), razão pela qual o PAC é passado como URL `data:`.
O caminho do PAC é **best effort**: a prova completa de ponta a ponta (toda solicitação de anúncio
falhando, Blitz totalmente funcional) não foi reproduzida de forma limpa no netlog.

## Verificar e diagnosticar

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

Um PASS do `verify.py` precisa de pelo menos 5 solicitações de anúncios com todas bloqueadas e um
caminho de CDN do Blitz funcionando; menos solicitações de anúncios imprimem INCONCLUSIVE (código de saída 3)
em vez de um falso PASS. O DNS ainda resolve sob o PAC (é o PAC quem decide,
não o DNS), por exemplo `Resolve-DnsName securepubads.g.doubleclick.net`. Não cole
`build\verify-netlog.json` em uma issue pública — ele contém URLs completas de
solicitações; compartilhe a saída de `diagnose.py` em vez disso.

## Modos

| Modo | Escopo | Comando de uma linha |
|---|---|---|
| PAC (padrão) | Apenas o processo do Blitz | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Proxy local (opcional) | Apenas o processo do Blitz | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (agressivo) | **Em todo o sistema, todos os aplicativos** | Elevado `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

O bloqueio por hosts é comprovadamente eficaz (as solicitações de anúncios falham com
`net_error -105`) mas também bloqueia esses domínios para o seu navegador e
todos os outros aplicativos. O proxy local vincula apenas a `127.0.0.1`, não é uma
fronteira de segurança (qualquer processo do mesmo usuário pode usá-lo como retransmissão) e é
fail-closed: se ele morrer, o Blitz fica sem rede. Detalhes, modelo de ameaças,
limitações e resultados ao vivo de A/B estão no manual detalhado.

## Ressalvas

- Os domínios de anúncios rotacionam. `domains.txt` é um instantâneo (centenas de domínios), não
  uma lista permanente; sincronizar apenas recodifica a lista versionada.
- Qualquer mudança do lado do cliente quebra quando o Blitz atualiza o cliente ou sua pilha de
  anúncios. Fique de olho nas janelas: atualizações no meio da sessão são tratadas apenas dentro dos
  limites do observador/watch de sessão descritos no manual detalhado.
- O Blitz traz sua própria configuração de DoH, então as entradas de hosts são respeitadas apenas
  se o aplicativo recorrer ao resolvedor do sistema — funcionou na prática, mas
  isso pode mudar entre lançamentos.
- Bloquear anúncios pode conflitar com os termos de serviço do Blitz. O caminho sem anúncios
  suportado é o Blitz Premium. Use isto na sua própria máquina, por sua
  própria conta e risco.
- Corrigir `app.asar` não funciona (o aplicativo sai com `E6 Error.`), e
  `scripts/asar_inject.py` é mantido apenas como pesquisa documentada e rejeitada.

## Documentação

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — manual detalhado: uso completo do PAC,
  manter o PAC atualizado, modo proxy (modelo de ameaças, limitações,
  A/B ao vivo), modo hosts, tabela completa de scripts, detalhes de verify/diagnose/uninstall,
  limpeza de cache, descoberta de domínios, desenvolvimento/testes, ressalvas completas.
- [docs/findings.md](docs/findings.md) — como a análise foi feita, o que foi
  medido, o que falhou e por quê.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — notas de pesquisa/design
  pós-v0.1.0.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — roteiro de redução de antivírus/SmartScreen (decisão de assinatura, transparência de lançamentos,
  resultados do VirusTotal).
- [docs/winget.md](docs/winget.md) — notas de envio ao winget: decisões de manifesto,
  evidências de validação, status do teste MOTW, checklist de PR.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Desenvolvimento: Python somente com biblioteca padrão em `scripts/`, testes herméticos `unittest`
em `tests/` (`python -m unittest discover -s tests -v`); o CI roda em
`windows-latest`. Veja o manual detalhado para a lista completa.

## Segurança

Reporte vulnerabilidades de forma privada via GitHub Security Advisories — veja
[SECURITY.md](SECURITY.md). Nunca cole `build\verify-netlog.json` ou URLs completas de
solicitações em uma issue pública; compartilhe a saída de `diagnose.py` em vez disso.

## Política de assinatura de código

A assinatura ainda não está ativa; a solicitação está em andamento
(consulte [docs/signpath-setup.md](docs/signpath-setup.md)). Verifique
builds não assinados via `SHA256SUMS.txt` e VirusTotal; detalhes estão no
README em inglês.

## Licença

Lançado sob a Licença MIT; veja [LICENSE](LICENSE) para o texto completo.
O instantâneo da Public Suffix List incluído é distribuído sob MPL-2.0
(veja [data/README.md](data/README.md)).
