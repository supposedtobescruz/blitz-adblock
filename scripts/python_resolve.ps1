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
#      file exists, and it still answers
#      ``-c "import sys; print(sys.executable)"``. The cache file is executed on
#      every launch, so anything that fails a check is ignored and a PATH
#      candidate is resolved instead.
#   2. each candidate in order: ``py -3`` first, then ``python``. Every PATH
#      match for a candidate is probed (at most 10 per candidate) because the
#      first match can be a broken wrapper while a real interpreter follows.
# The first working interpreter is cached as UTF-8 in python-path.txt.

$script:BlitzPythonProbe = 'import sys; print(sys.executable)'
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

function Get-BlitzPythonProbe([string]$Exe, [switch]$UsePyLauncher) {
    if ($UsePyLauncher) {
        $lines = @(& $Exe -3 -c $script:BlitzPythonProbe 2>$null)
    }
    else {
        $lines = @(& $Exe -c $script:BlitzPythonProbe 2>$null)
    }
    for ($i = $lines.Count - 1; $i -ge 0; $i--) {
        $line = ([string]$lines[$i]).Trim()
        if ($line) { return $line }
    }
    return $null
}

function Save-BlitzPythonPath([string]$Exe, [string]$CacheDir) {
    if (-not $CacheDir) { return }
    try {
        New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
        Set-Content -LiteralPath (Join-Path $CacheDir 'python-path.txt') -Value $Exe -Encoding UTF8
    }
    catch {
        # An unwritable cache only costs a re-probe on the next launch.
        $null = $_
    }
}

function Get-BlitzPython {
    param(
        [string]$CacheDir = $script:BlitzPythonDefaultCache,
        [string[]]$Candidates = @('py', 'python')
    )
    $cacheFile = $null
    if ($CacheDir) {
        $cacheFile = Join-Path $CacheDir 'python-path.txt'
        if (Test-Path -LiteralPath $cacheFile) {
            $cached = ((Get-Content -LiteralPath $cacheFile -Raw -Encoding UTF8) -as [string])
            # Only the first line is meaningful; trailing lines are ignored.
            if ($cached) { $cached = ($cached -split "`r?`n")[0].Trim() }
            if (Test-BlitzPythonCacheEntry $cached) {
                try {
                    $exe = Get-BlitzPythonProbe $cached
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
                $exe = Get-BlitzPythonProbe $source -UsePyLauncher:$launcher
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
