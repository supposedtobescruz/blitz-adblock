# Clears Blitz HTTP cache and Service Worker cache so cached ad creatives from
# before an update cannot render. The folders are moved into a timestamped
# backup under %LOCALAPPDATA%\BlitzNoAds, not deleted.
#
# Normally called automatically by launch_noads.ps1 after a version or
# domain-list change (sync_pac.py writes build\.cache-clear in that case).
# Without the marker it does nothing; -Force skips that check.
param(
    [string]$BlitzDir = (Join-Path $env:APPDATA 'Blitz'),
    [string]$BackupDir = (Join-Path $env:LOCALAPPDATA 'BlitzNoAds'),
    [string]$Marker,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$buildDir = Join-Path $PSScriptRoot '..\build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
if (-not $Marker) { $Marker = Join-Path $buildDir '.cache-clear' }

if (-not $Force) {
    if (-not (Test-Path $Marker)) {
        Write-Host 'cache clear not requested'
        exit 0
    }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $BackupDir ("cache-backup-" + $stamp)
New-Item -ItemType Directory -Force -Path $backup | Out-Null

$moved = 0
$present = 0
$failed = 0
foreach ($name in @('Cache', 'Code Cache', 'Service Worker')) {
    $src = Join-Path $BlitzDir $name
    if (Test-Path $src) {
        $present++
        try {
            Move-Item $src (Join-Path $backup ($name -replace ' ', '_')) -Force -ErrorAction Stop
            $moved++
        }
        catch {
            Write-Host "could not move ${name}: $($_.Exception.Message)"
            $failed++
        }
    }
}

if ($failed -gt 0) {
    Write-Host "cache clear failed for $failed of $present folder(s); marker retained: $Marker"
    exit 1
}

if (Test-Path $Marker) { Remove-Item $Marker -Force }

# Keep only the newest two cache backups; pruning is best-effort after a
# successful clear and must not turn that success into a failure.
try {
    $backups = @(Get-ChildItem -LiteralPath $BackupDir -Directory -Filter 'cache-backup-*' -ErrorAction SilentlyContinue |
        Sort-Object -Property @{ Expression = 'LastWriteTime'; Descending = $true }, @{ Expression = 'Name'; Descending = $true })
    if ($backups.Count -gt 2) {
        foreach ($old in $backups[2..($backups.Count - 1)]) {
            Remove-Item -LiteralPath $old.FullName -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
catch {
    Write-Host "could not prune cache backups: $($_.Exception.Message)"
}

Write-Host "cleared $moved folder(s), backup: $backup"
exit 0
