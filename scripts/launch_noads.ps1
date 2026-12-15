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
#     the default; proxy mode also spawns the watcher, whose restart goes
#     back through this launcher with BLITZ_NOADS_USE_PROXY=1 instead of
#     applying the PAC.
param(
    [string]$Base = $PSScriptRoot,
    [string]$Exe = (Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'),
    [string]$BlitzArgs = '',
    [switch]$NoWatch,
    [switch]$NoSessionWatch,
    [switch]$UseLocalProxy,
    [switch]$NoDialog,
    [switch]$SkipUpdateCheck,
    [int]$ProxyPort = 0
)

$ErrorActionPreference = 'Stop'

# Watcher restarts in proxy mode cannot pass -UseLocalProxy: they set this env
# var instead (see watch_update.py restart_blitz). Honoring it here keeps a
# mid-session update restart in proxy mode rather than falling back to PAC.
if ($env:BLITZ_NOADS_USE_PROXY -eq '1') { $UseLocalProxy = $true }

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

function Show-ConfirmDialog([string]$Message, [string]$Title) {
    if (-not $dialogEnabled) {
        return $false
    }
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        $result = [System.Windows.Forms.MessageBox]::Show($Message, $Title, 'YesNo', 'Question')
        return ($result -eq 'Yes')
    }
    catch {
        $null = $_
        return $false
    }
}

function Show-WarningDialog([string]$Message) {
    if (-not $dialogEnabled) {
        return
    }
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction Stop
        [void][System.Windows.Forms.MessageBox]::Show($Message, 'BlitzNoAds', 'OK', 'Warning')
    }
    catch {
        $null = $_
    }
}

$buildDir = Join-Path $Base '..\build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$log = Join-Path $buildDir 'sync.log'
$watchLockPath = Join-Path ([System.IO.Path]::GetFullPath((Join-Path $buildDir '..\..'))) '.update-watch.lock'
$updateApplied = $false

. (Join-Path $Base 'log_rotate.ps1')

function Write-LauncherLog([string]$Message) {
    [void](Move-LogFile -Path $log)
    "[$(Get-Date -Format 's')] $Message" | Add-Content -Path $log -Encoding UTF8
}

# Fatal exit: log first, then show the dialog, then terminate. A terminating
# Write-Error here used to abort before the dialog could appear (the default
# ErrorActionPreference is Stop), so the user only saw a window that closed.
function Write-FatalError([string]$Message) {
    Write-LauncherLog $Message
    Show-FatalDialog $Message
    exit 1
}

if (-not (Test-Path $Exe)) {
    Write-FatalError "Blitz.exe not found: $Exe"
}

# Escape hatch: BLITZADBLOCK_DISABLE=1 launches Blitz plainly (no PAC/proxy
# injection here; the IFEO wrapper honors the same switch).
if ($env:BLITZADBLOCK_DISABLE -eq '1') {
    Write-LauncherLog 'BLITZADBLOCK_DISABLE=1: launching Blitz without proxy injection'
    Start-Process -FilePath $Exe -ArgumentList $BlitzArgs
    exit 0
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

function Get-ProxyIdentityInfo([string]$Path) {
    # proxy-identity.txt holds "<port> <nonce>", one line, written by
    # local_proxy.py on startup. Missing/malformed means not live.
    if ([string]::IsNullOrWhiteSpace($Path) -or -not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    try {
        $text = ((Get-Content -LiteralPath $Path -Raw -ErrorAction Stop) -as [string]).Trim()
    }
    catch {
        return $null
    }
    if (-not $text) { return $null }
    $parts = @($text -split '\s+' | Where-Object { $_ })
    if ($parts.Count -lt 2) { return $null }
    $port = 0
    if (-not [int]::TryParse($parts[0], [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        return $null
    }
    return [pscustomobject]@{ Port = $port; Nonce = $parts[1] }
}

function Test-ProxyIdentity([int]$Port, [string]$Nonce) {
    # Identity probe: only our proxy answers /blitznoads-identity by echoing
    # the nonce from proxy-identity.txt. A plain listener on the port (or a
    # stale proxy from an earlier nonce) is rejected. Bounded 2s connect and
    # a bounded header read.
    if ($Port -le 0 -or [string]::IsNullOrWhiteSpace($Nonce)) { return $false }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync([System.Net.IPAddress]::Loopback, $Port)
        if (-not $task.Wait(2000)) { return $false }
        if (-not $client.Connected) { return $false }
        $stream = $client.GetStream()
        $stream.ReadTimeout = 2000
        $stream.WriteTimeout = 2000
        $request = "GET /blitznoads-identity HTTP/1.1`r`n" +
            "Host: 127.0.0.1`r`n" +
            "X-BlitzNoAds-Nonce: $Nonce`r`n" +
            "Connection: close`r`n`r`n"
        $requestBytes = [System.Text.Encoding]::ASCII.GetBytes($request)
        $stream.Write($requestBytes, 0, $requestBytes.Length)
        $buffer = New-Object byte[] 4096
        $data = New-Object System.Text.StringBuilder
        while ($data.ToString().IndexOf("`r`n`r`n") -lt 0 -and $data.Length -lt 8192) {
            $read = $stream.Read($buffer, 0, $buffer.Length)
            if ($read -le 0) { break }
            [void]$data.Append([System.Text.Encoding]::ASCII.GetString($buffer, 0, $read))
        }
        $text = $data.ToString()
        if ($text -notmatch '(?m)^HTTP/\S+\s+200\b') { return $false }
        $nonceMatch = [regex]::Match($text, '(?im)^X-BlitzNoAds-Nonce:\s*([^\r\n]+)')
        if (-not $nonceMatch.Success) { return $false }
        return ($nonceMatch.Groups[1].Value.Trim() -ceq $Nonce)
    }
    catch {
        return $false
    }
    finally {
        try { $client.Close() } catch { $null = $_ }
    }
}

function Stop-WatcherWithDifferentMode([string]$LockPath, [string]$DesiredMode) {
    # Mode takeover (launcher side): when the watcher lock names a live pid
    # whose mode differs from the mode this launch wants to spawn, stop the
    # old watcher best-effort so the new spawn can take the lock. A dead pid
    # or an unreadable lock needs no action.
    if ([string]::IsNullOrWhiteSpace($LockPath) -or -not (Test-Path -LiteralPath $LockPath)) {
        return
    }
    $pidValue = 0
    $mode = ''
    try {
        $lines = @((Get-Content -LiteralPath $LockPath -ErrorAction Stop) |
            Where-Object { $_ -and $_.Trim() })
        if ($lines.Count -eq 0) { return }
        $parts = @(([string]$lines[0]).Trim() -split '\s+' | Where-Object { $_ })
        if ($parts.Count -eq 0) { return }
        if (-not [int]::TryParse($parts[0], [ref]$pidValue)) { return }
        if ($parts.Count -ge 2) { $mode = $parts[1].ToLowerInvariant() }
    }
    catch {
        return
    }
    if ($mode -eq $DesiredMode.ToLowerInvariant()) { return }
    try {
        $null = Get-Process -Id $pidValue -ErrorAction Stop
    }
    catch {
        return
    }
    try { Stop-Process -Id $pidValue -Force -ErrorAction SilentlyContinue } catch { $null = $_ }
}

function ConvertTo-QuotedArgument([string]$Value) {
    # Quote for CreateProcess/CommandLineToArgvW: backslashes are literal unless
    # they precede a quote or the closing quote, where they must be doubled.
    # This is what keeps a path ending in '\' (or one containing '"') intact.
    if ($null -eq $Value) { $Value = '' }
    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append('"')
    $backslashes = 0
    foreach ($ch in $Value.ToCharArray()) {
        if ($ch -eq [char]92) {
            $backslashes++
        }
        elseif ($ch -eq [char]34) {
            [void]$builder.Append('\' * (2 * $backslashes + 1))
            [void]$builder.Append('"')
            $backslashes = 0
        }
        else {
            if ($backslashes -gt 0) {
                [void]$builder.Append('\' * $backslashes)
                $backslashes = 0
            }
            [void]$builder.Append($ch)
        }
    }
    if ($backslashes -gt 0) {
        [void]$builder.Append('\' * (2 * $backslashes))
    }
    [void]$builder.Append('"')
    return $builder.ToString()
}

function Test-CommandLineHasProxySwitch([string]$CommandLine, [string]$SwitchName) {
    # True only for --name=<non-empty value>: a bare switch, --name=, --name="",
    # or a longer --name-suffix switch must not be mistaken for the real one.
    if ([string]::IsNullOrWhiteSpace($CommandLine) -or
        [string]::IsNullOrWhiteSpace($SwitchName)) {
        return $false
    }
    $pattern = '--' + [regex]::Escape($SwitchName) + '=(?:"[^"]+"|[^\s"]+)'
    return [regex]::IsMatch($CommandLine, $pattern,
        [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
}

function Test-PacUrl([string]$Url) {
    # The PAC URL is interpolated verbatim into a Start-Process argument string,
    # so it must not be able to break out of its quotes: no CR/LF, no '"', no
    # whitespace or control characters. Only the URL shapes the generator emits
    # are accepted, and the size is bounded.
    if ([string]::IsNullOrEmpty($Url)) { return $false }
    if ($Url.Length -ge 30000) { return $false }
    if ($Url -match '[\r\n"]') { return $false }
    if ($Url -match '\s') { return $false }
    if ($Url -match '[\x00-\x1f\x7f]') { return $false }
    # Generators emit only data: URLs; anything else is not ours.
    return $Url.StartsWith(
        'data:application/x-ns-proxy-autoconfig,',
        [System.StringComparison]::OrdinalIgnoreCase)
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

function Get-BlitzMainProcessSet {
    # The IFEO wrapper launches the real exe as BlitzReal.exe, so both names are
    # the app. Direct launches without the wrapper still use Blitz.exe. With
    # IFEO a Blitz.exe main and a BlitzReal.exe main can coexist, so ALL main
    # processes are returned (oldest first); callers must not assume one
    # instance. An empty result is an empty array. A CIM failure throws:
    # unknown must stay distinguishable from "no Blitz running" so callers
    # never declare an instance already-running on a failed query.
    $processes = @(Get-CimInstance Win32_Process -Filter "Name='Blitz.exe' OR Name='BlitzReal.exe'" -ErrorAction Stop |
        Where-Object { $_.CommandLine -and $_.CommandLine -notmatch '--type=' } |
        Sort-Object CreationDate)
    return $processes
}

function Get-ProxyPacUrlFromCommandLine([string]$CommandLine) {
    # The --proxy-pac-url value (quoted or bare token), or $null when the
    # switch is absent or carries no non-empty value.
    if ([string]::IsNullOrWhiteSpace($CommandLine)) { return $null }
    $match = [regex]::Match(
        $CommandLine, '--proxy-pac-url=(?:"([^"]+)"|([^\s"]+))',
        [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if (-not $match.Success) { return $null }
    if ($match.Groups[1].Success) { return $match.Groups[1].Value }
    return $match.Groups[2].Value
}

function Test-BlitzInstancesNeedPacRestart {
    param(
        [Parameter(Position = 0)]$Processes,
        [Parameter(Position = 1)]$PacWritten,
        [Parameter(Position = 2)][string]$PacUrl = '',
        [Parameter(Position = 3)][bool]$UpdateAppliedThisLaunch = $false
    )
    # True when any main instance lacks the PAC switch, carries a PAC URL
    # different from the current one, or was started before the current PAC
    # file was written. When an update was applied this launch, instances
    # that already carry the current PAC are kept running (the mtime check is
    # skipped for them); PAC-less or wrong-URL instances still restart. No
    # instances means nothing to restart.
    foreach ($instance in @($Processes)) {
        if ($null -eq $instance) { continue }
        $instancePacUrl = Get-ProxyPacUrlFromCommandLine ([string]$instance.CommandLine)
        if ([string]::IsNullOrEmpty($instancePacUrl)) {
            return $true
        }
        if (-not [string]::IsNullOrEmpty($PacUrl) -and ($instancePacUrl -cne $PacUrl)) {
            return $true
        }
        if (-not $UpdateAppliedThisLaunch -and $instance.CreationDate -lt $PacWritten) {
            return $true
        }
    }
    return $false
}

function Test-BlitzInstanceHasLiveProxy($Process, [string]$IdentityFile = '') {
    # True only when this instance carries --proxy-server=127.0.0.1:<port>
    # with a value and that port is our live proxy. With an identity file the
    # recorded nonce must round-trip through /blitznoads-identity (a plain
    # listener or a stale proxy is rejected); without one (legacy extracted
    # callers) the loopback-port check is the fallback.
    if ($null -eq $Process) { return $false }
    if (-not (Test-CommandLineHasProxySwitch $Process.CommandLine 'proxy-server')) {
        return $false
    }
    $proxyMatch = [regex]::Match(
        $Process.CommandLine, '--proxy-server=127\.0\.0\.1:(\d+)',
        [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if (-not $proxyMatch.Success) { return $false }
    $port = [int]$proxyMatch.Groups[1].Value
    if (-not [string]::IsNullOrWhiteSpace($IdentityFile)) {
        $identity = Get-ProxyIdentityInfo $IdentityFile
        if ($null -eq $identity -or $identity.Port -ne $port) { return $false }
        return (Test-ProxyIdentity $port $identity.Nonce)
    }
    return (Test-LoopbackPort $port)
}

function Close-BlitzMainProcessSet($Processes) {
    # Stops every given main process (and its tree), then waits until no
    # Blitz main process remains. Coexisting Blitz.exe/BlitzReal.exe mains
    # must all be gone before a relaunch, not just the oldest one.
    $targets = @($Processes | Where-Object { $null -ne $_ })
    if ($targets.Count -eq 0) { return }
    foreach ($target in $targets) {
        & taskkill /F /T /PID $target.ProcessId 2>$null | Out-Null
    }
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $currentCount = @(Get-BlitzMainProcessSet).Count
        }
        catch {
            # Unknown is not success: log it and continue with the launch.
            Write-LauncherLog "WARNING: could not verify Blitz termination: $($_.Exception.Message)"
            return
        }
        if ($currentCount -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }
    try {
        $remaining = @(Get-BlitzMainProcessSet)
    }
    catch {
        # Unknown is not success: log it and continue with the launch attempt.
        Write-LauncherLog "WARNING: could not verify Blitz termination: $($_.Exception.Message)"
        return
    }
    if ($remaining.Count -gt 0) {
        $remainingPids = ($remaining | ForEach-Object { $_.ProcessId }) -join ', '
        Write-FatalError ("could not stop running Blitz (pid " + $remainingPids +
            '); close it manually and rerun')
    }
}

. (Join-Path $Base 'python_resolve.ps1')

$pythonPath = Get-BlitzPython -CacheDir $buildDir

# --- BlitzNoAds update check (before the PAC sync) ---------------------------
# The update applies Setup over the running app dir; this process continues
# with the in-memory script and the next launch uses the new version.
# That is acceptable - do not attempt a self-restart. An update failure
# must never block the Blitz launch: any failure is logged and ignored.
if ($pythonPath -and -not $SkipUpdateCheck -and $dialogEnabled) {
    try {
        $appRoot = Split-Path $Base -Parent
        $checkScript = Join-Path $Base 'check_update.py'
        $output = & $pythonPath $checkScript --app-root $appRoot 2>&1
        $code = $LASTEXITCODE
        $lines = @($output | ForEach-Object { [string]$_ } |
            Where-Object { $_.Trim() })
        $lastLine = ''
        if ($lines.Count -gt 0) { $lastLine = $lines[$lines.Count - 1] }
        if ($code -eq 10) {
            $parsed = $null
            try {
                $parsed = $lastLine | ConvertFrom-Json -ErrorAction Stop
            }
            catch {
                $null = $_
                Write-LauncherLog "WARNING: update check returned invalid JSON: $lastLine"
            }
            if ($parsed -and $parsed.asset_url -and $parsed.tag) {
                $assetName = [System.IO.Path]::GetFileName([string]$parsed.asset_name)
                if (-not $assetName) { $assetName = 'BlitzNoAds-Setup.exe' }
                $assetUri = $null
                try { $assetUri = [System.Uri][string]$parsed.asset_url } catch { $assetUri = $null }
                $assetHost = if ($assetUri) { $assetUri.Host } else { 'unknown host' }
                $assetSizeText = ''
                if ($parsed.asset_size) {
                    $assetSizeText = ' (' + [math]::Round(([double]$parsed.asset_size) / 1MB, 1) + ' MB)'
                }
                $confirmMessage = "Blitz NoAds $($parsed.tag) is available (current $($parsed.current)). Download $assetName$assetSizeText from $assetHost and install it now? Blitz will not be force-closed."
                $confirm = Show-ConfirmDialog $confirmMessage 'Blitz NoAds update'
                if ($confirm) {
                    try {
                        $assetHostName = if ($assetUri) { $assetUri.Host.ToLowerInvariant() } else { '' }
                        $trustedAssetHost = ($assetHostName -eq 'github.com' -or
                            $assetHostName.EndsWith('.github.com') -or
                            $assetHostName -eq 'githubusercontent.com' -or
                            $assetHostName.EndsWith('.githubusercontent.com'))
                        if (-not $assetUri -or $assetUri.Scheme -ne 'https' -or -not $trustedAssetHost) {
                            throw "refusing update download from untrusted URL: $($parsed.asset_url)"
                        }
                        $updatesDir = Join-Path $buildDir 'updates'
                        New-Item -ItemType Directory -Force -Path $updatesDir | Out-Null
                        $dest = Join-Path $updatesDir $assetName
                        Invoke-WebRequest -Uri $parsed.asset_url -OutFile $dest -TimeoutSec 120 -UseBasicParsing
                        if ($parsed.asset_size -and (Get-Item -LiteralPath $dest).Length -ne [long]$parsed.asset_size) {
                            throw "downloaded size mismatch for $assetName"
                        }
                        # Integrity, fail closed: fetch the release's SHA256SUMS.txt
                        # (sibling of the asset URL) and verify before RunAs. A
                        # missing sums entry or a failed fetch refuses the update.
                        $sumsUri = $null
                        try { $sumsUri = New-Object System.Uri($assetUri, 'SHA256SUMS.txt') } catch { $null = $_ }
                        $sumsHostName = if ($sumsUri) { $sumsUri.Host.ToLowerInvariant() } else { '' }
                        $trustedSumsHost = ($sumsHostName -eq 'github.com' -or
                            $sumsHostName.EndsWith('.github.com') -or
                            $sumsHostName -eq 'githubusercontent.com' -or
                            $sumsHostName.EndsWith('.githubusercontent.com'))
                        if (-not $sumsUri -or $sumsUri.Scheme -ne 'https' -or -not $trustedSumsHost) {
                            throw "refusing update: SHA256SUMS.txt from untrusted URL for $assetName"
                        }
                        $sumsDest = Join-Path $updatesDir 'SHA256SUMS.txt'
                        try {
                            Invoke-WebRequest -Uri $sumsUri.AbsoluteUri -OutFile $sumsDest -TimeoutSec 120 -UseBasicParsing
                        }
                        catch {
                            throw "refusing update: could not fetch SHA256SUMS.txt: $($_.Exception.Message)"
                        }
                        $expectedHash = $null
                        foreach ($sumLine in (Get-Content -LiteralPath $sumsDest)) {
                            $parts = @($sumLine.Trim() -split '\s+' | Where-Object { $_ })
                            if ($parts.Count -ge 2) {
                                $sumName = [System.IO.Path]::GetFileName($parts[1].TrimStart('*'))
                                if ($sumName -eq $assetName) {
                                    $expectedHash = $parts[0].ToLowerInvariant()
                                    break
                                }
                            }
                        }
                        if (-not $expectedHash) {
                            throw "refusing update: no SHA256SUMS.txt entry for $assetName"
                        }
                        $actualHash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLowerInvariant()
                        if ($actualHash -ne $expectedHash) {
                            throw "refusing update: SHA256 mismatch for $assetName"
                        }
                        $proc = Start-Process $dest -Verb RunAs -ArgumentList '--silent' -Wait -PassThru
                        Write-LauncherLog "update installer exit code: $($proc.ExitCode)"
                        if ($proc.ExitCode -eq 0) {
                            $updateApplied = $true
                            $installedVersion = ''
                            $versionFile = Join-Path $appRoot 'version.txt'
                            if (Test-Path -LiteralPath $versionFile) {
                                $installedVersion = (Get-Content -LiteralPath $versionFile -Raw).Trim()
                            }
                            $expectedVersion = ([string]$parsed.tag).TrimStart('v')
                            if ($installedVersion -and $installedVersion -ne $expectedVersion) {
                                Write-LauncherLog "WARNING: installed version '$installedVersion' does not match update tag '$($parsed.tag)'"
                            }
                            elseif ($installedVersion) {
                                Write-LauncherLog "update verified: version $installedVersion installed"
                            }
                        }
                    }
                    catch {
                        Write-LauncherLog "WARNING: update download/install failed: $($_.Exception.Message)"
                    }
                }
                else {
                    Write-LauncherLog "update declined ($($parsed.tag))"
                }
            }
            elseif ($parsed) {
                Write-LauncherLog "WARNING: update available but no download URL: $lastLine"
            }
        }
        elseif ($code -eq 0) {
            if ($lastLine) { Write-LauncherLog "update check: $lastLine" }
        }
        else {
            Write-LauncherLog "WARNING: update check failed (exit $code): $lastLine"
        }
    }
    catch {
        Write-LauncherLog "WARNING: update check failed: $($_.Exception.Message)"
    }
}
elseif (-not $dialogEnabled) {
    Write-LauncherLog 'update check skipped (dialogs disabled)'
}

if (-not $UseLocalProxy) {
    # --- keep the PAC current before launch -------------------------------
    $sync = Join-Path $Base 'sync_pac.py'
    if ((Test-Path $sync) -and $pythonPath) {
        try {
            $output = & $pythonPath $sync --quiet 2>&1
            if ($LASTEXITCODE -ne 0 -or $output) { Write-LauncherLog $output }
            if ($LASTEXITCODE -ne 0) {
                Show-WarningDialog ('PAC sync failed (exit ' + $LASTEXITCODE + '). Blitz may launch with the previous PAC; the ad list could be outdated. Details in build\sync.log.')
            }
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
            Write-FatalError ('No PAC files found and Python 3 is missing, so they ' +
                'cannot be generated. ' + (Get-PythonMissingMessage))
        }
        Write-FatalError "PAC URL missing: $pacUrlFile (run make_pac.py first)"
    }
    if (-not $pythonPath) {
        Write-LauncherLog ('WARNING: using an existing PAC that may be stale; ' +
            'scripts\sync_pac.py cannot rebuild it because Python 3 is missing. ' +
            (Get-PythonMissingMessage))
    }

    $pacUrl = (Get-Content $pacUrlFile -Raw).Trim()
    if (-not (Test-PacUrl $pacUrl)) {
        Write-FatalError ("PAC URL invalid: $pacUrlFile (no line breaks, quotes or " +
            'whitespace allowed; regenerate with make_pac.py)')
    }
    $pacWritten = (Get-Item $pacUrlFile).LastWriteTime

    if ($updateApplied) {
        Write-LauncherLog 'update applied this launch; PAC instances carrying the current PAC are kept running (stale-mtime restart skipped for them)'
    }

    # --- make sure every running instance actually uses the PAC -----------
    # With IFEO several mains can coexist; a single PAC-less or stale
    # instance means the restart path applies to all of them. A failed query
    # is unknown, not "none": warn, skip the reuse exit, and launch normally.
    $running = $null
    try {
        $running = @(Get-BlitzMainProcessSet)
    }
    catch {
        Write-LauncherLog "WARNING: could not query running Blitz processes: $($_.Exception.Message); continuing with launch"
        $running = $null
    }
    if ($null -ne $running -and $running.Count -gt 0) {
        $runningPids = ($running | ForEach-Object { $_.ProcessId }) -join ', '
        if (-not (Test-BlitzInstancesNeedPacRestart -Processes $running -PacWritten $pacWritten -PacUrl $pacUrl -UpdateAppliedThisLaunch $updateApplied)) {
            Write-LauncherLog "Blitz already running with PAC (pid $runningPids)"
            if (Test-Path -LiteralPath (Join-Path $buildDir '.cache-clear')) {
                Write-LauncherLog 'WARNING: cache clear pending (.cache-clear marker present); restart Blitz through the launcher to apply it'
                Show-WarningDialog 'A cache clear is pending, but Blitz is already running. Restart Blitz through this launcher to apply it.'
            }
            exit 0
        }
        $anyPacless = $false
        foreach ($instance in $running) {
            if (-not (Test-CommandLineHasProxySwitch $instance.CommandLine 'proxy-pac-url')) {
                $anyPacless = $true
            }
        }
        $reason = if ($anyPacless) { 'without PAC' } else { 'with an outdated PAC' }
        Write-LauncherLog "restarting Blitz (pid $runningPids) $reason"
        Close-BlitzMainProcessSet $running
    }
}
else {
    # A running proxy-mode Blitz is reused only when its recorded loopback
    # port still answers the identity probe. Otherwise the old proxy is gone
    # and Blitz is already fail-closed, so restart both. A failed process
    # query is unknown, not "none": warn and launch normally.
    $running = $null
    try {
        $running = @(Get-BlitzMainProcessSet)
    }
    catch {
        Write-LauncherLog "WARNING: could not query running Blitz processes: $($_.Exception.Message); continuing with launch"
        $running = $null
    }
    if ($null -ne $running -and $running.Count -gt 0) {
        $runningPids = ($running | ForEach-Object { $_.ProcessId }) -join ', '
        $proxyIdentityFile = Join-Path $buildDir 'proxy-identity.txt'
        $allLiveProxy = $true
        foreach ($instance in $running) {
            if (-not (Test-BlitzInstanceHasLiveProxy $instance $proxyIdentityFile)) {
                $allLiveProxy = $false
                break
            }
        }
        if ($allLiveProxy) {
            Write-LauncherLog "Blitz already running with local proxy (pid $runningPids)"
            if (Test-Path -LiteralPath (Join-Path $buildDir '.cache-clear')) {
                Write-LauncherLog 'WARNING: cache clear pending (.cache-clear marker present); restart Blitz through the launcher to apply it'
                Show-WarningDialog 'A cache clear is pending, but Blitz is already running. Restart Blitz through this launcher to apply it.'
            }
            exit 0
        }
        Write-LauncherLog "restarting Blitz (pid $runningPids) without a live local proxy on every instance"
        Close-BlitzMainProcessSet $running
    }
}

# --- repair shortcuts after a Blitz update ----------------------------------
# Throttled: repair only needs to run when Blitz.exe itself changed. The stamp
# file records exe length+mtime of the last successful repair spawn; an
# unchanged exe skips the powershell spawn entirely.
$repair = Join-Path $Base 'repair_shortcuts.ps1'
$repairStampFile = Join-Path $buildDir '.repair-stamp.txt'
if (Test-Path $repair) {
    $exeStamp = ''
    try {
        $exeItem = Get-Item -LiteralPath $Exe
        $exeStamp = "$($exeItem.Length):$($exeItem.LastWriteTimeUtc.Ticks)"
    }
    catch {
        $exeStamp = ''
    }
    $repairStamp = ''
    if (Test-Path -LiteralPath $repairStampFile) {
        try { $repairStamp = (Get-Content -LiteralPath $repairStampFile -Raw).Trim() } catch { $repairStamp = '' }
    }
    if ($exeStamp -and $repairStamp -eq $exeStamp) {
        Write-LauncherLog 'repair skipped (Blitz exe unchanged since last repair)'
    }
    else {
        try {
            $out = & powershell -NoProfile -ExecutionPolicy RemoteSigned -File $repair 2>&1
            $repairExit = $LASTEXITCODE
            foreach ($line in $out) { if ($line) { Write-LauncherLog $line } }
            if ($repairExit -eq 0) {
                if ($exeStamp) {
                    try { Set-Content -LiteralPath $repairStampFile -Value $exeStamp -Encoding ASCII } catch { $null = $_ }
                }
            }
            else {
                Write-LauncherLog "WARNING: repair_shortcuts.ps1 exited $repairExit"
            }
        }
        catch {
            Write-LauncherLog "repair failed: $($_.Exception.Message)"
        }
    }
}

# --- clear stale caches when sync_pac.py requested it ---------------------------
# Cheap precheck mirroring clear_cache.ps1 (marker absent -> exit 0 there):
# only spawn the powershell child when the marker actually requests a clear.
$clear = Join-Path $Base 'clear_cache.ps1'
$cacheClearMarker = Join-Path $buildDir '.cache-clear'
if ((Test-Path $clear) -and (Test-Path -LiteralPath $cacheClearMarker)) {
    try {
        $out = & powershell -NoProfile -ExecutionPolicy RemoteSigned -File $clear 2>&1
        $clearExit = $LASTEXITCODE
        foreach ($line in $out) { if ($line) { Write-LauncherLog $line } }
        if ($clearExit -ne 0) {
            Write-LauncherLog "WARNING: clear_cache.ps1 exited $clearExit"
            Show-WarningDialog ('Cache clear failed (exit ' + $clearExit + '). Cached ad creatives may still render. Details in build\sync.log.')
        }
    }
    catch {
        Write-LauncherLog "cache clear failed: $($_.Exception.Message)"
        Show-WarningDialog 'Cache clear failed. Cached ad creatives may still render. Details in build\sync.log.'
    }
}

if ($UseLocalProxy) {
    # --- start the loopback proxy before Blitz ----------------------------
    # Fail-closed: if the proxy cannot bind and answer on its port, do not
    # launch Blitz at all. A Blitz with --proxy-server pointing at a dead port
    # has no network path, so starting it would only produce a broken window.
    $proxyScript = Join-Path $Base 'local_proxy.py'
    if (-not (Test-Path $proxyScript)) {
        Write-FatalError "local proxy script missing: $proxyScript"
    }
    if (-not $pythonPath) {
        Write-FatalError ('Python 3 is required for local proxy mode. ' + (Get-PythonMissingMessage))
    }

    $proxyPort = $ProxyPort
    if ($proxyPort -ne 0 -and ($proxyPort -lt 1 -or $proxyPort -gt 65535)) {
        Write-FatalError "ProxyPort must be 0 or 1-65535: $proxyPort"
    }
    # 0 lets the proxy bind an ephemeral port and report it on stdout. Probing a
    # free port here and passing it on would leave a TOCTOU window: another
    # process can take the port before the proxy binds it.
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
    if ($proxyPort -eq 0) {
        Write-LauncherLog "starting local proxy on an ephemeral loopback port (pid $($proxyProc.Id))"
    }
    else {
        Write-LauncherLog "starting local proxy on 127.0.0.1:$proxyPort (pid $($proxyProc.Id))"
    }

    $listenPort = 0
    if ($proxyPort -eq 0) {
        # Read the "PORT <n>" line the proxy flushes once it is listening.
        for ($i = 0; $i -lt 40; $i++) {
            if ($proxyProc.HasExited) { break }
            if (Test-Path -LiteralPath $proxyOut) {
                $text = Get-Content -LiteralPath $proxyOut -Raw -ErrorAction SilentlyContinue
                if ($text -match '(?m)^PORT (\d+)\s*$') {
                    $listenPort = [int]$Matches[1]
                    break
                }
            }
            Start-Sleep -Milliseconds 250
        }
        if ($listenPort -le 0 -or $proxyProc.HasExited) {
            $listenPort = 0
        }
    }
    else {
        $listening = $false
        for ($i = 0; $i -lt 10; $i++) {
            if ($proxyProc.HasExited) { break }
            if (Test-LoopbackPort $proxyPort) { $listening = $true; break }
            Start-Sleep -Milliseconds 500
        }
        if ($listening -and -not $proxyProc.HasExited) {
            $listenPort = $proxyPort
        }
    }
    if ($listenPort -le 0) {
        $where = if ($proxyPort -eq 0) { 'an ephemeral loopback port' } else { "127.0.0.1:$proxyPort" }
        if (-not $proxyProc.HasExited) {
            try { Stop-Process -Id $proxyProc.Id -Force } catch { $null = $_ }
        }
        Write-FatalError "local proxy failed to listen on $where; Blitz not started"
    }

    $arguments = '--proxy-server=127.0.0.1:' + $listenPort + ' --disable-quic'
    if ($BlitzArgs) { $arguments += ' ' + $BlitzArgs }
    # The IFEO wrapper reads this file in proxy mode; Blitz still receives the
    # proxy switch directly here for launches that do not go through the wrapper.
    $proxyPortFile = Join-Path $buildDir 'proxy-port.txt'
    try {
        $proxyPortTmp = $proxyPortFile + '.tmp-' + $PID
        Set-Content -LiteralPath $proxyPortTmp -Value ([string]$listenPort) -Encoding ASCII
        Move-Item -LiteralPath $proxyPortTmp -Destination $proxyPortFile -Force
    }
    catch {
        Write-LauncherLog "WARNING: could not write proxy port file: $($_.Exception.Message)"
    }
    Start-Process -FilePath $Exe -ArgumentList $arguments
    Write-LauncherLog "launched Blitz with local proxy on 127.0.0.1:$listenPort"
    # Watch proxy-mode launches too. The watcher restarts through this
    # launcher with BLITZ_NOADS_USE_PROXY=1 (watch_update.py restart_blitz),
    # so the fresh proxy is started by this script before Blitz relaunches
    # instead of the watcher applying a PAC directly.
    if (-not $NoWatch) {
        Stop-WatcherWithDifferentMode $watchLockPath 'proxy'
        $watch = Join-Path $Base 'watch_update.py'
        if ((Test-Path $watch) -and $pythonPath) {
            $proxyAppLog = Join-Path $env:APPDATA 'Blitz\app.log'
            $watchLogSize = 0
            if (Test-Path $proxyAppLog) {
                $watchLogSize = (Get-Item $proxyAppLog).Length
            }
            $watchArgs = (ConvertTo-QuotedArgument $watch) +
                ' --since-bytes ' + $watchLogSize + ' --proxy-mode'
            if (-not $NoSessionWatch) { $watchArgs += ' --session' }
            Start-Process -FilePath $pythonPath `
                -ArgumentList $watchArgs `
                -WindowStyle Hidden
        }
    }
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

# PAC mode: a leftover proxy-port.txt would make the IFEO wrapper inject
# --proxy-server instead of the PAC, so remove it before launching.
$proxyPortFile = Join-Path $buildDir 'proxy-port.txt'
if (Test-Path -LiteralPath $proxyPortFile) {
    Remove-Item -LiteralPath $proxyPortFile -Force -ErrorAction SilentlyContinue
}

Start-Process -FilePath $Exe -ArgumentList $arguments
Write-LauncherLog 'launched Blitz with PAC'

# --- watch this launch for an update -------------------------------------
if (-not $NoWatch) {
    Stop-WatcherWithDifferentMode $watchLockPath 'pac'
    $watch = Join-Path $Base 'watch_update.py'
    if ((Test-Path $watch) -and $pythonPath) {
        # Pass one pre-quoted argument string: Start-Process joins an array with
        # its own rules, which corrupts paths containing spaces or ending in '\'.
        $watchArgs = (ConvertTo-QuotedArgument $watch) +
            ' --since-bytes ' + $logSize
        if (-not $NoSessionWatch) { $watchArgs += ' --session' }
        Start-Process -FilePath $pythonPath `
            -ArgumentList $watchArgs `
            -WindowStyle Hidden
    }
}
