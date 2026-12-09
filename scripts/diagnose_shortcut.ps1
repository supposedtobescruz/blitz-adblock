# Runs scripts\diagnose.py from a Start Menu shortcut and keeps the console
# window open so the report stays readable after the process exits.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\diagnose_shortcut.ps1
param(
    [string]$Base = $PSScriptRoot,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'

$appRoot = Split-Path -Parent $Base
$cacheDir = Join-Path $appRoot 'build'
$python = $null
try {
    . (Join-Path $Base 'python_resolve.ps1')
    $python = Get-BlitzPython -CacheDir $cacheDir
}
catch {
    Write-Host "WARNING: Python probe failed: $($_.Exception.Message)"
}

if (-not $python) {
    Write-Host 'Python 3 not found; diagnose.py needs Python 3.'
    Write-Host 'Install Python 3 from python.org, then run this shortcut again.'
    Write-Host 'The report is optional: Blitz NoAds itself does not need Python.'
}
else {
    Write-Host "python: $python"
    try {
        & $python (Join-Path $Base 'diagnose.py')
        if ($LASTEXITCODE -ne 0) {
            Write-Host "diagnose.py exited with code $LASTEXITCODE"
        }
    }
    catch {
        Write-Host "diagnose.py failed: $($_.Exception.Message)"
    }
}

if (-not $NoPause) {
    [void](Read-Host 'Press Enter to close')
}
