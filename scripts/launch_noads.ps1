# Starts Blitz with a proxy PAC that routes known ad domains to a dead proxy.
# Scoped to the Blitz process tree: no system DNS or hosts changes.
#
# Behaviour:
#   * regenerates the PAC when the Blitz version or the domain list changed
#   * if Blitz is already running without the PAC (autostart, taskbar icon,
#     post-update relaunch) it restarts Blitz so the PAC actually applies
#   * if a newer PAC exists than the running process, it restarts Blitz too
#   * repairs the launcher wiring of the known icons if a Blitz update reset them
#   * clears stale Blitz HTTP caches once per version or domain-list change
#     (sync_pac.py writes build\.cache-clear), so cached ad creatives cannot
#     render even before the PAC can block them; launches without a marker
#     leave the caches alone
#   * after launching, a short-lived watcher tails the app log: if Blitz finds an
#     update it waits for the install, rebuilds the PAC and restarts Blitz.
#     When no update is pending the watcher exits within seconds, unless session
#     watch is on (default): it then keeps polling for a mid-session update,
#     restarting only a freshly relaunched, PAC-less Blitz. -NoSessionWatch
#     disables that long-running part; -NoWatch skips the watcher entirely.
#   * -UseLocalProxy switches to the opt-in loopback filtering proxy instead
#     (fail-closed: Blitz is not started if the proxy cannot listen). PAC stays
#     the default; proxy mode skips watch_update.py and needs a manual relaunch
#     after a Blitz update.
param(
    [string]$Base = $PSScriptRoot,
    [string]$Exe = (Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'),
    [string]$BlitzArgs = '',
    [switch]$NoWatch,
    [switch]$NoSessionWatch,
    [switch]$UseLocalProxy,
    [switch]$NoDialog,
    [int]$ProxyPort = 0
)

$ErrorActionPreference = 'Stop'

$dialogEnabled = -not $NoDialog

function Show-FatalDialog([string]$Message) {
    if (-not $dialogEnabled) {
        return
    }
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        [void][System.Windows.Forms.MessageBox]::Show($Message, 'BlitzNoAds', 'OK', 'Error')
    }
    catch {
        $null = $_
    }
}

if (-not (Test-Path $Exe)) {
    Write-Error "Blitz.exe not found: $Exe"
    Show-FatalDialog "Blitz.exe not found: $Exe"
    exit 1
}

$buildDir = Join-Path $Base '..\build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$log = Join-Path $buildDir 'sync.log'

. (Join-Path $Base 'log_rotate.ps1')

function Write-LauncherLog([string]$Message) {
    [void](Move-LogFile -Path $log)
    "[$(Get-Date -Format 's')] $Message" | Add-Content -Path $log -Encoding UTF8
}

function Get-FreeLoopbackPort {
    $listener = $null
    try {
        $listener = New-Object -TypeName System.Net.Sockets.TcpListener `
            -ArgumentList ([System.Net.IPAddress]::Loopback), 0
        $listener.Start()
        return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    }
    finally {
        if ($listener) {
            try { $listener.Stop() } catch { $null = $_ }
        }
    }
}

function Test-LoopbackPort([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync([System.Net.IPAddress]::Loopback, $Port)
        if (-not $task.Wait(500)) { return $false }
        return $client.Connected
    }
    catch {
        return $false
    }
    finally {
        try { $client.Close() } catch { $null = $_ }
    }
}

function ConvertTo-QuotedArgument([string]$Value) {
    return '"' + ($Value -replace '"', '\"') + '"'
}

function Get-PythonMissingMessage {
    $message = 'Python 3 not found. Install Python 3.9+ from ' +
        'https://www.python.org/downloads/ (the ''py'' launcher or a real ' +
        'python.exe on PATH both work; the Microsoft Store stub is not usable).'
    if (Test-Path (Join-Path $Base 'make_pac.ps1')) {
        $message += ' You can also generate the PAC files without Python via ' +
            'scripts\make_pac.ps1.'
    }
    return $message
}

function Get-BlitzMainProcess {
    Get-CimInstance Win32_Process -Filter "Name='Blitz.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -notmatch '--type=' } |
        Sort-Object CreationDate |
        Select-Object -First 1
}

. (Join-Path $Base 'python_resolve.ps1')

$pythonPath = Get-BlitzPython -CacheDir $buildDir

if (-not $UseLocalProxy) {
    # --- keep the PAC current before launch -------------------------------
    $sync = Join-Path $Base 'sync_pac.py'
    if ((Test-Path $sync) -and $pythonPath) {
        try {
            $output = & $pythonPath $sync --quiet 2>&1
            if ($LASTEXITCODE -ne 0 -or $output) { Write-LauncherLog $output }
        }
        catch {
            Write-LauncherLog "sync failed: $($_.Exception.Message)"
        }
    }

    $pacUrlFile = Join-Path $Base 'blitz-pac-url.txt'
    foreach ($candidate in @(
            (Join-Path $Base 'blitz-pac-url.txt'),
            (Join-Path $buildDir 'blitz-pac-url.txt'),
            (Join-Path $Base '..\build\blitz-pac-url.txt'))) {
        if (Test-Path $candidate) { $pacUrlFile = $candidate; break }
    }
    if (-not (Test-Path $pacUrlFile)) {
        if (-not $pythonPath) {
            $message = 'No PAC files found and Python 3 is missing, so they ' +
                'cannot be generated. ' + (Get-PythonMissingMessage)
            Write-LauncherLog $message
            Write-Error $message
            Show-FatalDialog $message
            exit 1
        }
        Write-Error "PAC URL missing: $pacUrlFile (run make_pac.py first)"
        Show-FatalDialog "PAC URL missing: $pacUrlFile (run make_pac.py first)"
        exit 1
    }
    if (-not $pythonPath) {
        Write-LauncherLog ('WARNING: using an existing PAC that may be stale; ' +
            'scripts\sync_pac.py cannot rebuild it because Python 3 is missing. ' +
            (Get-PythonMissingMessage))
    }

    $pacUrl = (Get-Content $pacUrlFile -Raw).Trim()
    $pacWritten = (Get-Item $pacUrlFile).LastWriteTime

    # --- make sure the running instance actually uses the PAC -------------
    $running = Get-BlitzMainProcess
    if ($running) {
        $hasPac = $running.CommandLine -match '--proxy-pac-url'
        $stalePac = $running.CreationDate -lt $pacWritten
        if ($hasPac -and -not $stalePac) {
            Write-LauncherLog "Blitz already running with PAC (pid $($running.ProcessId))"
            exit 0
        }
        $reason = if (-not $hasPac) { 'without PAC' } else { 'with an outdated PAC' }
        Write-LauncherLog "restarting Blitz (pid $($running.ProcessId)) $reason"
        & taskkill /F /T /PID $running.ProcessId 2>$null | Out-Null
        for ($i = 0; $i -lt 30; $i++) {
            if (-not (Get-Process Blitz -ErrorAction SilentlyContinue)) { break }
            Start-Sleep -Milliseconds 500
        }
    }
}
else {
    # A running proxy-mode Blitz is reused only when its recorded loopback
    # port still accepts connections. Otherwise the old proxy is gone and
    # Blitz is already fail-closed, so restart both.
    $running = Get-BlitzMainProcess
    if ($running) {
        $proxyMatch = [regex]::Match(
            $running.CommandLine, '--proxy-server=127\.0\.0\.1:(\d+)')
        if ($proxyMatch.Success -and
            (Test-LoopbackPort ([int]$proxyMatch.Groups[1].Value))) {
            Write-LauncherLog "Blitz already running with local proxy (pid $($running.ProcessId))"
            exit 0
        }
        Write-LauncherLog "restarting Blitz (pid $($running.ProcessId)) without a live local proxy"
        & taskkill /F /T /PID $running.ProcessId 2>$null | Out-Null
        for ($i = 0; $i -lt 30; $i++) {
            if (-not (Get-Process Blitz -ErrorAction SilentlyContinue)) { break }
            Start-Sleep -Milliseconds 500
        }
    }
}

# --- repair shortcuts after a Blitz update ----------------------------------
$repair = Join-Path $Base 'repair_shortcuts.ps1'
if (Test-Path $repair) {
    try {
        $out = & powershell -NoProfile -ExecutionPolicy Bypass -File $repair 2>&1
        foreach ($line in $out) { if ($line) { Write-LauncherLog $line } }
    }
    catch {
        Write-LauncherLog "repair failed: $($_.Exception.Message)"
    }
}

# --- clear stale caches when sync_pac.py requested it ---------------------------
$clear = Join-Path $Base 'clear_cache.ps1'
if (Test-Path $clear) {
    try {
        $out = & powershell -NoProfile -ExecutionPolicy Bypass -File $clear 2>&1
        foreach ($line in $out) { if ($line) { Write-LauncherLog $line } }
    }
    catch {
        Write-LauncherLog "cache clear failed: $($_.Exception.Message)"
    }
}

if ($UseLocalProxy) {
    # --- start the loopback proxy before Blitz ----------------------------
    # Fail-closed: if the proxy cannot bind and answer on its port, do not
    # launch Blitz at all. A Blitz with --proxy-server pointing at a dead port
    # has no network path, so starting it would only produce a broken window.
    $proxyScript = Join-Path $Base 'local_proxy.py'
    if (-not (Test-Path $proxyScript)) {
        Write-Error "local proxy script missing: $proxyScript"
        exit 1
    }
    if (-not $pythonPath) {
        Write-Error ('Python 3 is required for local proxy mode. ' + (Get-PythonMissingMessage))
        exit 1
    }

    $proxyPort = $ProxyPort
    if ($proxyPort -eq 0) {
        $proxyPort = Get-FreeLoopbackPort
    }
    elseif ($proxyPort -lt 1 -or $proxyPort -gt 65535) {
        Write-Error "ProxyPort must be 0 or 1-65535: $proxyPort"
        exit 1
    }
    $proxyLog = Join-Path $buildDir 'local-proxy.log'
    $proxyOut = Join-Path $buildDir 'local-proxy.out'
    $proxyErr = Join-Path $buildDir 'local-proxy.err'
    $proxyArgs = @(
        (ConvertTo-QuotedArgument $proxyScript),
        '--port', "$proxyPort",
        '--log', (ConvertTo-QuotedArgument $proxyLog),
        '--watch-blitz',
        '--startup-grace', '60',
        '--max-seconds', '43200'
    ) -join ' '

    $proxyProc = Start-Process -FilePath $pythonPath `
        -ArgumentList $proxyArgs `
        -WindowStyle Hidden `
        -RedirectStandardOutput $proxyOut `
        -RedirectStandardError $proxyErr `
        -PassThru
    Write-LauncherLog "starting local proxy on 127.0.0.1:$proxyPort (pid $($proxyProc.Id))"

    $listening = $false
    for ($i = 0; $i -lt 10; $i++) {
        if ($proxyProc.HasExited) { break }
        if (Test-LoopbackPort $proxyPort) { $listening = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $listening) {
        Write-LauncherLog "local proxy failed to listen on 127.0.0.1:$proxyPort"
        if (-not $proxyProc.HasExited) {
            try { Stop-Process -Id $proxyProc.Id -Force } catch { $null = $_ }
        }
        Write-Error "local proxy failed to listen on 127.0.0.1:$proxyPort; Blitz not started"
        Show-FatalDialog "local proxy failed to listen on 127.0.0.1:$proxyPort; Blitz not started"
        exit 1
    }

    $arguments = '--proxy-server=127.0.0.1:' + $proxyPort + ' --disable-quic'
    if ($BlitzArgs) { $arguments += ' ' + $BlitzArgs }
    Start-Process -FilePath $Exe -ArgumentList $arguments
    Write-LauncherLog "launched Blitz with local proxy on 127.0.0.1:$proxyPort"
    # No watch_update.py here: its update relaunch path rebuilds and applies a
    # PAC. Proxy-mode users relaunch through this script after an update.
    return
}

# --- launch ---------------------------------------------------------------
$appLog = Join-Path $env:APPDATA 'Blitz\app.log'
$logSize = 0
if (Test-Path $appLog) {
    $logSize = (Get-Item $appLog).Length
}

$arguments = '--proxy-pac-url="' + $pacUrl + '" --disable-quic'
if ($BlitzArgs) { $arguments += ' ' + $BlitzArgs }

Start-Process -FilePath $Exe -ArgumentList $arguments
Write-LauncherLog 'launched Blitz with PAC'

# --- watch this launch for an update -------------------------------------
if (-not $NoWatch) {
    $watch = Join-Path $Base 'watch_update.py'
    if ((Test-Path $watch) -and $pythonPath) {
        $watchArgs = @($watch, '--since-bytes', $logSize)
        if (-not $NoSessionWatch) { $watchArgs += '--session' }
        Start-Process -FilePath $pythonPath `
            -ArgumentList $watchArgs `
            -WindowStyle Hidden
    }
}
