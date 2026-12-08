# Resolves a usable Python 3 interpreter for the launcher scripts.
#
# The Microsoft Store "App Execution Alias" (WindowsApps\python.exe) is a stub:
# it cannot run sync_pac.py and may open the Store instead. Get-BlitzPython
# never returns it and never throws when no real Python exists; the caller
# decides whether a missing interpreter is fatal.
#
# Resolution order:
#   1. build\python-path.txt, but only when the file exists and the
#      interpreter still answers ``-c "import sys; print(sys.executable)"``.
#   2. each candidate in order: ``py -3`` first, then ``python``.
# The first working interpreter is cached as ASCII in python-path.txt.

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
        Set-Content -Path (Join-Path $CacheDir 'python-path.txt') -Value $Exe -Encoding ASCII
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
            $cached = ((Get-Content -LiteralPath $cacheFile -Raw) -as [string])
            if ($cached) { $cached = $cached.Trim() }
            if (Test-BlitzPythonPath $cached) {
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
        $command = Get-Command $candidate -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if (-not $command) { continue }

        $launcher = ($candidate -eq 'py' -or [IO.Path]::GetFileNameWithoutExtension($candidate) -eq 'py')
        try {
            $exe = Get-BlitzPythonProbe $command.Source -UsePyLauncher:$launcher
        }
        catch {
            continue
        }
        if (-not $exe -or -not (Test-BlitzPythonPath $exe)) { continue }
        Save-BlitzPythonPath $exe $CacheDir
        return $exe
    }

    return $null
}
