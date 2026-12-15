# Resolves a usable Python 3 interpreter for the launcher scripts.
#
# The Microsoft Store "App Execution Alias" (WindowsApps\python.exe) is a stub:
# it cannot run sync_pac.py and may open the Store instead. Get-BlitzPython
# never returns it and never throws when no real Python exists; the caller
# decides whether a missing interpreter is fatal.
#
# Resolution order:
#   1. the first line of build\python-path.txt, but only when it is a real
#      interpreter: leaf name python.exe or py.exe, not under WindowsApps, the
#      file exists, and it still answers the bounded probe below. The cache
#      file is executed on every launch, so anything that fails a check is
#      ignored and a PATH candidate is resolved instead.
#   2. each candidate in order: ``py -3`` first, then ``python``. Every PATH
#      match for a candidate is probed (at most 10 per candidate) because the
#      first match can be a broken wrapper while a real interpreter follows.
# The first working interpreter is cached as UTF-8 in python-path.txt.

$script:BlitzPythonProbe = 'import sys; print((sys.version_info[0], sys.version_info[1])); print(sys.executable)'
$script:BlitzPythonProbeTimeoutMs = 5000
$script:BlitzPythonDefaultCache = Join-Path $PSScriptRoot '..\build'

function Test-BlitzPythonPath([string]$Path) {
    if (-not $Path) { return $false }
    $trimmed = $Path.Trim()
    if (-not $trimmed) { return $false }
    if ($trimmed -match 'WindowsApps') { return $false }
    if (-not (Test-Path -LiteralPath $trimmed -PathType Leaf)) { return $false }
    return $true
}

function Test-BlitzPythonCacheEntry([string]$Path) {
    # A cached path is executed on every launch: only the real interpreter
    # binaries are acceptable, never a wrapper or an arbitrary executable.
    if (-not (Test-BlitzPythonPath $Path)) { return $false }
    $leaf = [IO.Path]::GetFileName($Path.Trim())
    return ($leaf -eq 'python.exe' -or $leaf -eq 'py.exe')
}

function Invoke-BlitzPythonProbeCapture {
    # Runs one candidate probe with a hard timeout. Diagnostics.Process (not
    # the call operator) so a hung/broken candidate can be killed at the
    # deadline instead of stalling every launch. .cmd/.bat candidates run
    # through cmd.exe, which is the only way Process can start them with
    # redirected output.
    param(
        [string]$Exe,
        [switch]$UsePyLauncher,
        [int]$TimeoutMs = 5000
    )
    if (-not $Exe) { return $null }
    if ($TimeoutMs -le 0) { $TimeoutMs = 5000 }
    $inner = ''
    if ($UsePyLauncher) { $inner += '-3 ' }
    $inner += '-c "' + $script:BlitzPythonProbe + '"'
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $extension = [System.IO.Path]::GetExtension($Exe).ToLowerInvariant()
    if ($extension -eq '.cmd' -or $extension -eq '.bat') {
        $comSpec = $env:ComSpec
        if (-not $comSpec) { $comSpec = 'cmd.exe' }
        $psi.FileName = $comSpec
        $psi.Arguments = '/c ""' + $Exe + '" ' + $inner + '"'
    }
    else {
        $psi.FileName = $Exe
        $psi.Arguments = $inner
    }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    try {
        if (-not $proc.Start()) { return $null }
    }
    catch {
        return $null
    }
    # Drain both streams asynchronously before waiting: a candidate that
    # writes more than a pipe buffer of output blocks on write while
    # WaitForExit blocks on read, deadlocking until the timeout. The
    # ReadToEndAsync tasks are the BeginOutputReadLine-style drain here: a
    # scriptblock DataReceived handler takes the PS 5.1 host down (exit 5)
    # when it fires on a threadpool thread, while the tasks drain both
    # pipes to EOF in order.
    $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
    $stderrTask = $proc.StandardError.ReadToEndAsync()
    $stdout = $null
    try {
        if (-not $proc.WaitForExit($TimeoutMs)) {
            try { $proc.Kill() } catch { $null = $_ }
            try { [void]$proc.WaitForExit(2000) } catch { $null = $_ }
            return $null
        }
        # Flush the async readers to EOF after the process exits.
        try { $proc.WaitForExit() } catch { $null = $_ }
        $stdout = $stdoutTask.Result
        $null = $stderrTask.Result
        if ($proc.ExitCode -ne 0) { return $null }
    }
    catch {
        return $null
    }
    finally {
        try { $proc.Dispose() } catch { $null = $_ }
    }
    return @($stdout -split "`r?`n")
}

function Get-BlitzPythonProbe {
    param(
        [string]$Exe,
        [switch]$UsePyLauncher,
        [int]$TimeoutMs = 0
    )
    if ($TimeoutMs -le 0) { $TimeoutMs = $script:BlitzPythonProbeTimeoutMs }
    $lines = Invoke-BlitzPythonProbeCapture -Exe $Exe -UsePyLauncher:$UsePyLauncher -TimeoutMs $TimeoutMs
    if ($null -eq $lines) { return $null }
    $versionOk = $false
    $exeLine = $null
    foreach ($raw in $lines) {
        $line = ([string]$raw).Trim()
        if ($line -match '^\(\s*(\d+)\s*,\s*(\d+)') {
            $major = [int]$Matches[1]
            $minor = [int]$Matches[2]
            if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 9)) {
                $versionOk = $true
            }
            continue
        }
        if ($line) { $exeLine = $line }
    }
    if (-not $versionOk) { return $null }
    return $exeLine
}

function Save-BlitzPythonPath([string]$Exe, [string]$CacheDir) {
    if (-not $CacheDir) { return }
    $cacheFile = Join-Path $CacheDir 'python-path.txt'
    $tempFile = $cacheFile + '.tmp-' + $PID + '-' + [guid]::NewGuid().ToString('N')
    try {
        New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
        Set-Content -LiteralPath $tempFile -Value $Exe -Encoding UTF8 -ErrorAction Stop
        Move-Item -LiteralPath $tempFile -Destination $cacheFile -Force -ErrorAction Stop
    }
    catch {
        # An unwritable cache only costs a re-probe on the next launch.
        $null = $_
        try {
            if (Test-Path -LiteralPath $tempFile) {
                Remove-Item -LiteralPath $tempFile -Force -ErrorAction SilentlyContinue
            }
        }
        catch { $null = $_ }
    }
}

function Get-BlitzPython {
    param(
        [string]$CacheDir = $script:BlitzPythonDefaultCache,
        [string[]]$Candidates = @('py', 'python'),
        [int]$ProbeTimeoutMs = 5000
    )
    $cacheFile = $null
    if ($CacheDir) {
        $cacheFile = Join-Path $CacheDir 'python-path.txt'
        if (Test-Path -LiteralPath $cacheFile) {
            $cached = $null
            try {
                $cached = ((Get-Content -LiteralPath $cacheFile -Raw -Encoding UTF8 -ErrorAction Stop) -as [string])
            }
            catch {
                $cached = $null
            }
            # Only the first line is meaningful; trailing lines are ignored.
            if ($cached) { $cached = ($cached -split "`r?`n")[0].Trim() }
            if (Test-BlitzPythonCacheEntry $cached) {
                try {
                    $exe = Get-BlitzPythonProbe $cached -TimeoutMs $ProbeTimeoutMs
                    if ($exe -and (Test-BlitzPythonPath $exe)) { return $exe }
                }
                catch {
                    $null = $_
                }
            }
        }
    }

    foreach ($candidate in $Candidates) {
        if (-not $candidate) { continue }
        $launcher = ($candidate -eq 'py' -or [IO.Path]::GetFileNameWithoutExtension($candidate) -eq 'py')
        $commands = @(Get-Command $candidate -All -ErrorAction SilentlyContinue)
        $probes = 0
        $seen = @{}
        foreach ($command in $commands) {
            if ($null -eq $command) { continue }
            $source = [string]$command.Source
            if (-not $source) { continue }
            if ($source -match 'WindowsApps') { continue }
            $key = $source.ToLower()
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            if ($probes -ge 10) { break }
            $probes++

            try {
                $exe = Get-BlitzPythonProbe $source -UsePyLauncher:$launcher -TimeoutMs $ProbeTimeoutMs
            }
            catch {
                continue
            }
            if (-not $exe -or -not (Test-BlitzPythonPath $exe)) { continue }
            Save-BlitzPythonPath $exe $CacheDir
            return $exe
        }
    }

    return $null
}
