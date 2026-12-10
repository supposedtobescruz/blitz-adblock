# Restores the original shortcut targets and Run values recorded in
# build\wiring-state.json, removes the generated desktop launcher, removes the
# IFEO debugger value and BlitzReal hardlinks when they belong to BlitzNoAds,
# and can optionally remove the managed hosts block.
#
# Only items that are still pointed at launch_noads.ps1 are restored. Anything
# the user changed in the meantime is left alone with a warning. On a clean run
# the state file is renamed to wiring-state.restored-<timestamp>.json so a second
# run is a no-op.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1 -DryRun
#   powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1 -RevertHosts
param(
    [string]$Base = $PSScriptRoot,
    [string]$StatePath = '',
    [string]$RunKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run',
    [switch]$DryRun,
    [switch]$RevertHosts,
    [string]$LauncherShortcutName = 'Blitz (no ads)',
    [string]$StartMenuDir = '',
    [string]$IfeoRootPath = '',
    [string]$BlitzInstallDir = ''
)

$ErrorActionPreference = 'Stop'

. (Join-Path $PSScriptRoot 'wiring_state.ps1')
if ([string]::IsNullOrWhiteSpace($StatePath)) {
    $StatePath = Get-WiringStatePath -Base $Base
}

$failures = 0
$restored = 0

function Test-LauncherShortcutWiring {
    param(
        [string]$TargetPath,
        [string]$Arguments
    )
    if ($TargetPath -notlike '*powershell*') { return $false }
    if ($Arguments -notlike '*launch_noads.ps1*') { return $false }
    return $true
}

$hostsPath = Join-Path $env:windir 'System32\drivers\etc\hosts'
$hasHostsBlock = $false
try {
    if (Test-Path -LiteralPath $hostsPath) {
        foreach ($line in (Get-Content -LiteralPath $hostsPath -ErrorAction Stop)) {
            if ($line -like '*# BEGIN BLITZ NOADS*') {
                $hasHostsBlock = $true
                break
            }
        }
    }
}
catch {
    $hasHostsBlock = $false
}

if ($RevertHosts) {
    if ($DryRun) {
        Write-Host 'would revert the managed hosts block'
    }
    else {
        $revertScript = Join-Path $PSScriptRoot 'hosts_revert.ps1'
        $powershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        try {
            & $powershellExe -NoProfile -ExecutionPolicy RemoteSigned -File $revertScript
            if ($LASTEXITCODE -ne 0) {
                throw "hosts_revert.ps1 exited with code $LASTEXITCODE"
            }
        }
        catch {
            Write-Warning "hosts revert failed (an elevated shell may be required): $($_.Exception.Message)"
            $failures++
        }
    }
}
elseif ($hasHostsBlock) {
    Write-Host 'note: managed hosts block detected; re-run with -RevertHosts in an elevated shell to remove it'
}

$desktop = [Environment]::GetFolderPath('Desktop')
$launcherShortcut = Join-Path $desktop ($LauncherShortcutName + '.lnk')
if (Test-Path -LiteralPath $launcherShortcut) {
    if ($DryRun) {
        Write-Host "would delete launcher shortcut: $launcherShortcut"
    }
    else {
        try {
            Remove-Item -LiteralPath $launcherShortcut -Force -ErrorAction Stop
            Write-Host "deleted launcher shortcut: $launcherShortcut"
        }
        catch {
            Write-Warning "could not delete launcher shortcut $($launcherShortcut): $($_.Exception.Message)"
            $failures++
        }
    }
}

# --- Start Menu BlitzNoAds folder cleanup ------------------------------------
if ($StartMenuDir -eq '') {
    $StartMenuDir = Join-Path ([Environment]::GetFolderPath('Programs')) 'BlitzNoAds'
}
$startMenuNames = @(
    'Blitz (no ads).lnk',
    'Uninstall BlitzNoAds.lnk',
    'BlitzNoAds Diagnose.lnk'
)
if (Test-Path -LiteralPath $StartMenuDir) {
    foreach ($name in $startMenuNames) {
        $lnk = Join-Path $StartMenuDir $name
        if (-not (Test-Path -LiteralPath $lnk)) { continue }
        if ($DryRun) {
            Write-Host "would delete Start Menu shortcut: $lnk"
            continue
        }
        try {
            Remove-Item -LiteralPath $lnk -Force -ErrorAction Stop
            Write-Host "deleted Start Menu shortcut: $lnk"
        }
        catch {
            Write-Warning "could not delete Start Menu shortcut $($lnk): $($_.Exception.Message)"
            $failures++
        }
    }
    if (-not $DryRun) {
        try {
            $leftovers = @(Get-ChildItem -LiteralPath $StartMenuDir -Force -ErrorAction Stop)
            if ($leftovers.Count -eq 0) {
                Remove-Item -LiteralPath $StartMenuDir -Force -ErrorAction Stop
                Write-Host "removed Start Menu folder: $StartMenuDir"
            }
            else {
                Write-Host "Start Menu folder kept (other entries): $StartMenuDir"
            }
        }
        catch {
            Write-Warning "could not clean Start Menu folder $($StartMenuDir): $($_.Exception.Message)"
            $failures++
        }
    }
}

# --- IFEO debugger and hardlink cleanup --------------------------------------
# Remove only IFEO Debugger values that point at BlitzNoAds: a value owned by
# another tool must survive uninstall. The BlitzReal.exe hardlinks live in the
# Blitz install directory and are deleted by exact name only.
$blitzDir = if ([string]::IsNullOrWhiteSpace($BlitzInstallDir)) {
    Join-Path $env:LOCALAPPDATA 'Programs\Blitz'
}
else {
    $BlitzInstallDir
}
$ifeoRoots = if ([string]::IsNullOrWhiteSpace($IfeoRootPath)) {
    @(
        'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options',
        'HKLM:\SOFTWARE\Wow6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options'
    )
}
else {
    @($IfeoRootPath)
}

foreach ($root in $ifeoRoots) {
    $keyPath = Join-Path $root 'Blitz.exe'
    if (-not (Test-Path -LiteralPath $keyPath)) {
        Write-Host "IFEO key not present: $keyPath"
        continue
    }
    $debugger = $null
    try {
        $debugger = [string](Get-ItemProperty -LiteralPath $keyPath -Name Debugger -ErrorAction Stop).Debugger
    }
    catch {
        $debugger = $null
    }
    if ([string]::IsNullOrEmpty($debugger)) {
        Write-Host "IFEO key has no Debugger value: $keyPath"
        continue
    }
    if ($debugger -notlike '*BlitzNoAds*') {
        Write-Warning "IFEO Debugger belongs to another tool; left alone: $keyPath ($debugger)"
        continue
    }
    if ($DryRun) {
        Write-Host "would delete IFEO Debugger value: $keyPath"
        continue
    }
    try {
        Remove-ItemProperty -LiteralPath $keyPath -Name Debugger -ErrorAction Stop
        Write-Host "deleted IFEO Debugger value: $keyPath"
        $restored++
    }
    catch {
        Write-Warning "could not delete IFEO Debugger value $($keyPath): $($_.Exception.Message)"
        $failures++
    }
}

foreach ($name in @('BlitzReal.exe', 'BlitzReal_wer.dll')) {
    $hardlink = Join-Path $blitzDir $name
    if (-not (Test-Path -LiteralPath $hardlink)) { continue }
    if ($DryRun) {
        Write-Host "would delete hardlink: $hardlink"
        continue
    }
    try {
        Remove-Item -LiteralPath $hardlink -Force -ErrorAction Stop
        Write-Host "deleted hardlink: $hardlink"
        $restored++
    }
    catch {
        Write-Warning "could not delete hardlink $($hardlink): $($_.Exception.Message)"
        $failures++
    }
}

if (-not (Test-Path -LiteralPath $StatePath)) {
    Write-Host 'nothing to restore'
    if ($failures -gt 0) { exit 1 }
    exit 0
}

$state = Load-WiringState -Path $StatePath
$shell = New-Object -ComObject WScript.Shell

foreach ($entry in @($state.shortcuts)) {
    if ($null -eq $entry) { continue }
    $path = [string]$entry.path
    if ([string]::IsNullOrWhiteSpace($path)) { continue }
    if (-not (Test-Path -LiteralPath $path)) {
        Write-Host "skip (missing): $path"
        continue
    }
    try {
        $shortcut = $shell.CreateShortcut($path)
        $currentTarget = [string]$shortcut.TargetPath
        $currentArgs = [string]$shortcut.Arguments
        if (-not (Test-LauncherShortcutWiring -TargetPath $currentTarget -Arguments $currentArgs)) {
            Write-Warning "not launcher-managed, skipping: $path"
            continue
        }
        if ($DryRun) {
            Write-Host "would restore: $path"
            continue
        }
        $shortcut.TargetPath = [string]$entry.targetPath
        $shortcut.Arguments = [string]$entry.arguments
        $shortcut.WorkingDirectory = [string]$entry.workingDirectory
        $shortcut.IconLocation = [string]$entry.iconLocation
        $shortcut.Description = [string]$entry.description
        $shortcut.Save()
        Write-Host "restored: $path"
        $restored++
    }
    catch {
        Write-Warning "restore failed: $($path) - $($_.Exception.Message)"
        $failures++
    }
}

foreach ($entry in @($state.runValues)) {
    if ($null -eq $entry) { continue }
    $name = [string]$entry.name
    if ([string]::IsNullOrWhiteSpace($name)) { continue }
    $currentValue = $null
    try {
        $currentValue = [string](Get-ItemPropertyValue -Path $RunKey -Name $name -ErrorAction Stop)
    }
    catch {
        Write-Host "skip (missing Run value): $name"
        continue
    }
    if ($currentValue -notlike '*launch_noads.ps1*') {
        Write-Warning "not launcher-managed, skipping Run value: $name"
        continue
    }
    if ($DryRun) {
        Write-Host "would restore Run value: $name"
        continue
    }
    try {
        Set-ItemProperty -Path $RunKey -Name $name -Value ([string]$entry.value) -ErrorAction Stop
        Write-Host "restored Run value: $name"
        $restored++
    }
    catch {
        Write-Warning "restore failed for Run value $($name): $($_.Exception.Message)"
        $failures++
    }
}

if (-not $DryRun -and $failures -eq 0) {
    $stateDir = Split-Path -Parent $StatePath
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $archivePath = Join-Path $stateDir ("wiring-state.restored-$stamp.json")
    try {
        Move-Item -LiteralPath $StatePath -Destination $archivePath -Force -ErrorAction Stop
        Write-Host "state archived: $archivePath"
    }
    catch {
        Write-Warning "could not archive state file: $($_.Exception.Message)"
        $failures++
    }
}

Write-Host "done: $restored item(s) restored, $failures failure(s)"
if ($failures -gt 0) { exit 1 }
exit 0
