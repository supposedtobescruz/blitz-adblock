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
    [string]$BlitzInstallDir = '',
    [string]$UninstallKeyPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds',
    [string]$AppDir = '',
    [switch]$SkipAppTreeRemoval,
    [switch]$ElevatedRelaunch,
    [switch]$WhatIf
)

$ErrorActionPreference = 'Stop'

# -WhatIf is the dry-run alias: it must never mutate or elevate.
$DryRun = $DryRun -or $WhatIf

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

function Remove-TreeExceptFile {
    param(
        [string]$TreePath,
        [string[]]$KeepFiles = @()
    )
    $keepFullPaths = @()
    foreach ($keepFile in @($KeepFiles)) {
        if (-not [string]::IsNullOrWhiteSpace([string]$keepFile)) {
            $keepFullPaths += [System.IO.Path]::GetFullPath([string]$keepFile)
        }
    }
    foreach ($item in @(Get-ChildItem -LiteralPath $TreePath -Force -ErrorAction Stop)) {
        $itemFull = [System.IO.Path]::GetFullPath($item.FullName)
        if ($item.PSIsContainer) {
            $containsKeep = $false
            foreach ($keepFull in $keepFullPaths) {
                if ($keepFull.StartsWith($itemFull.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
                    $containsKeep = $true
                    break
                }
            }
            if ($containsKeep) {
                Remove-TreeExceptFile -TreePath $item.FullName -KeepFiles $keepFullPaths
                $remaining = @(Get-ChildItem -LiteralPath $item.FullName -Force -ErrorAction Stop)
                if ($remaining.Count -eq 0) {
                    Remove-Item -LiteralPath $item.FullName -Force -ErrorAction Stop
                }
            }
            else {
                Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction Stop
            }
        }
        elseif ($keepFullPaths -notcontains $itemFull) {
            Remove-Item -LiteralPath $item.FullName -Force -ErrorAction Stop
        }
    }
}

function Test-CurrentPrincipalIsAdministrator {
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return [bool]$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch {
        return $false
    }
}

function Test-BlitzNoAdsIfeoPresent {
    param(
        [string[]]$Roots
    )
    foreach ($root in @($Roots)) {
        if ([string]::IsNullOrWhiteSpace([string]$root)) { continue }
        $keyPath = Join-Path ([string]$root) 'Blitz.exe'
        if (-not (Test-Path -LiteralPath $keyPath)) { continue }
        $debugger = $null
        try {
            $debugger = [string](Get-ItemProperty -LiteralPath $keyPath -Name Debugger -ErrorAction Stop).Debugger
        }
        catch {
            $debugger = $null
        }
        if (-not [string]::IsNullOrEmpty($debugger) -and $debugger -like '*BlitzNoAds*') {
            return $true
        }
    }
    return $false
}

function Stop-ProcessFromPidFile {
    param(
        [string]$Path,
        [string]$Label
    )
    # Best-effort only: the first integer line of the pid file is the PID.
    # Any failure is a warning and never fails the uninstall.
    try {
        if ([string]::IsNullOrWhiteSpace($Path) -or -not (Test-Path -LiteralPath $Path)) { return }
        $pidText = ''
        foreach ($line in @(Get-Content -LiteralPath $Path -ErrorAction Stop)) {
            $trimmed = ([string]$line).Trim()
            if ($trimmed -match '^\d+$') {
                $pidText = $trimmed
                break
            }
        }
        if ([string]::IsNullOrWhiteSpace($pidText)) {
            Write-Warning "no pid found in ${Label} pid file (continuing): $Path"
            return
        }
        $processId = [int]$pidText
        if ($processId -le 0) { return }
        try {
            Stop-Process -Id $processId -Force -ErrorAction Stop
            Write-Host "stopped $Label process $processId`: $Path"
        }
        catch {
            Write-Warning "could not stop $Label process $processId (continuing): $($_.Exception.Message)"
        }
    }
    catch {
        Write-Warning "could not read $Label pid file $Path (continuing): $($_.Exception.Message)"
    }
}

function Invoke-UninstallSelfCleanup {
    param(
        [string]$UninstallKeyPath,
        [string]$AppDir = '',
        [string]$Base = '',
        [switch]$DryRun,
        [switch]$SkipAppTreeRemoval,
        [string]$RunningScript = ''
    )
    # Removes this tool's own HKCU uninstall registration and (unless skipped)
    # the app tree. Only runs when every restore step succeeded: on failure the
    # registration and tree stay in place so the caller can retry. Clean passes
    # -SkipAppTreeRemoval because it deletes the tree itself, synchronously and
    # only after this script succeeded; the detached deletion here is for the
    # registered Settings uninstaller, which has no such caller.
    if ($failures -gt 0) {
        Write-Host "uninstall registration and app tree kept (restore reported $failures failure(s))"
        return
    }

    # The tree is only touched after owning-key deletion is verified below.
    $uninstallKeyOk = $true
    if (-not (Test-Path -LiteralPath $UninstallKeyPath)) {
        Write-Host "uninstall registry key not present: $UninstallKeyPath"
    }
    elseif ($DryRun) {
        Write-Host "would delete uninstall registry key: $UninstallKeyPath"
    }
    else {
        try {
            $ownerString = ''
            try {
                $ownerString = [string](Get-ItemProperty -LiteralPath $UninstallKeyPath -Name UninstallString -ErrorAction Stop).UninstallString
            }
            catch {
                $ownerString = ''
            }
            if (-not [string]::IsNullOrEmpty($ownerString) -and
                $ownerString -notlike '*uninstall.ps1*' -and
                $ownerString -notlike '*BlitzNoAds*') {
                Write-Warning "uninstall registry key belongs to another tool; left alone: $UninstallKeyPath ($ownerString)"
                $uninstallKeyOk = $false
                $script:failures++
            }
            else {
                Remove-Item -LiteralPath $UninstallKeyPath -Recurse -Force -ErrorAction Stop
                if (Test-Path -LiteralPath $UninstallKeyPath) {
                    throw "uninstall registry key still present after deletion: $UninstallKeyPath"
                }
                Write-Host "deleted uninstall registry key: $UninstallKeyPath"
            }
        }
        catch {
            Write-Warning "could not delete uninstall registry key $($UninstallKeyPath): $($_.Exception.Message)"
            $script:failures++
            $uninstallKeyOk = $false
        }
    }
    if (-not $uninstallKeyOk) {
        Write-Warning 'aborting self-cleanup: uninstall registry key was not deleted; app tree kept for retry'
        return
    }

    $treePath = $AppDir
    if ([string]::IsNullOrWhiteSpace($treePath)) {
        $treePath = Split-Path -Parent $Base
    }
    if ([string]::IsNullOrWhiteSpace($treePath)) { return }
    $treePath = [System.IO.Path]::GetFullPath($treePath)
    if ($DryRun) {
        Write-Host "would schedule app tree removal: $treePath"
        return
    }
    if ($SkipAppTreeRemoval) {
        Write-Host "app tree removal skipped (-SkipAppTreeRemoval): $treePath"
        return
    }
    if ($treePath -eq [System.IO.Path]::GetPathRoot($treePath)) {
        Write-Warning "refusing to delete filesystem root as app tree: $treePath"
        return
    }
    # A source checkout also has scripts\uninstall.ps1; never delete a tree
    # that looks like one. Installed payloads have no .git entry.
    if (Test-Path -LiteralPath (Join-Path $treePath '.git')) {
        Write-Warning "refusing to delete app tree that looks like a source checkout: $treePath"
        return
    }
    # Positive identification: an installed tree carries the wrapper config or
    # wiring state (the state file is archived to wiring-state.restored-*
    # before self-cleanup, so that archive counts as the same marker). A tree
    # with source markers but no install markers is never deleted, unless the
    # caller named the tree explicitly with -AppDir.
    $treeBuildPath = Join-Path $treePath 'build'
    $hasRestoredState = $false
    if (Test-Path -LiteralPath $treeBuildPath) {
        $hasRestoredState = @(Get-ChildItem -LiteralPath $treeBuildPath -Filter 'wiring-state.restored-*.json' -File -ErrorAction SilentlyContinue).Count -gt 0
    }
    $hasInstallMarker = (Test-Path -LiteralPath (Join-Path $treePath 'wrapper\wrapper.config.json')) -or
        (Test-Path -LiteralPath (Join-Path $treeBuildPath 'wiring-state.json')) -or $hasRestoredState
    $hasSourceMarkers = (Test-Path -LiteralPath (Join-Path $treePath 'pyproject.toml')) -and
        (Test-Path -LiteralPath (Join-Path $treePath 'domains.txt'))
    $explicitAppDir = -not [string]::IsNullOrWhiteSpace($AppDir)
    if ($hasSourceMarkers -and -not $hasInstallMarker -and -not $explicitAppDir) {
        Write-Warning "refusing to delete app tree without installed markers (source-tree markers present): $treePath"
        $script:failures++
        return
    }
    $runningScript = $RunningScript
    if ([string]::IsNullOrWhiteSpace($runningScript)) {
        $runningScript = $PSCommandPath
    }
    if ([string]::IsNullOrWhiteSpace($runningScript)) {
        $runningScript = $MyInvocation.MyCommand.Path
    }
    $runningFull = ''
    if (-not [string]::IsNullOrWhiteSpace($runningScript)) {
        $runningFull = [System.IO.Path]::GetFullPath($runningScript)
    }
    if ([string]::IsNullOrEmpty($runningFull) -or
        -not $runningFull.StartsWith($treePath.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Warning "running script is not inside the app tree; app tree kept: $treePath"
        return
    }

    # Stop the update watcher and local proxy before any deletion so neither
    # can restart or rewrite wiring mid-removal. Best-effort warnings only.
    $treeParent = Split-Path -Parent $treePath
    if (-not [string]::IsNullOrWhiteSpace($treeParent)) {
        Stop-ProcessFromPidFile -Path (Join-Path $treeParent '.update-watch.lock') -Label 'update watcher'
    }
    Stop-ProcessFromPidFile -Path (Join-Path $treeBuildPath '.update-watch.lock') -Label 'update watcher'
    Stop-ProcessFromPidFile -Path (Join-Path $treeBuildPath 'local-proxy.pid') -Label 'local proxy'

    # Schedule the detached deleter first: it sleeps, then removes whatever
    # remains, including the keep-set files below once this process exited.
    # Only after scheduling succeeded are tree contents deleted synchronously.
    try {
        $powershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $escapedTree = $treePath.Replace("'", "''")
        $parentTree = Split-Path -Parent $treePath
        $escapedParent = $parentTree.Replace("'", "''")
        $cleanupCommand = "Start-Sleep -Seconds 2; " +
            "Remove-Item -LiteralPath '$escapedTree' -Recurse -Force -ErrorAction SilentlyContinue; " +
            "if (Test-Path -LiteralPath '$escapedParent') { " +
            "if (@(Get-ChildItem -LiteralPath '$escapedParent' -Force -ErrorAction SilentlyContinue).Count -eq 0) { " +
            "Remove-Item -LiteralPath '$escapedParent' -Force -ErrorAction SilentlyContinue } }"
        Start-Process -FilePath $powershellExe -WindowStyle Hidden `
            -ArgumentList @('-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'RemoteSigned', '-Command', $cleanupCommand) `
            -ErrorAction Stop | Out-Null
        Write-Host "scheduled app tree removal: $treePath"
    }
    catch {
        Write-Warning "could not schedule app tree removal $($treePath): $($_.Exception.Message)"
        $script:failures++
        return
    }

    # Keep the running uninstall script and its two siblings until the
    # deleter confirmed above removes them after this process exits.
    $keepScriptsDir = Split-Path -Parent $runningFull
    $keepFiles = @(
        $runningFull,
        (Join-Path $keepScriptsDir 'wiring_state.ps1'),
        (Join-Path $keepScriptsDir 'hosts_revert.ps1')
    )
    try {
        Remove-TreeExceptFile -TreePath $treePath -KeepFiles $keepFiles
    }
    catch {
        Write-Warning "could not delete app tree contents $($treePath): $($_.Exception.Message)"
        $script:failures++
    }
}

# --- elevation relaunch -------------------------------------------------------
# The registered uninstall entry (Settings) launches this script unelevated,
# but removing the HKLM IFEO debugger values needs admin. When a BlitzNoAds
# IFEO value is present and this process is not an administrator, relaunch
# elevated once - the -ElevatedRelaunch marker prevents loops - and exit with
# the child exit code. Dry-run/what-if never elevates. The roots follow the
# same override rule as the IFEO cleanup below: an explicit -IfeoRootPath is
# the only root checked (hermetic tests), otherwise both HKLM views.
$needsIfeoRoots = if ([string]::IsNullOrWhiteSpace($IfeoRootPath)) {
    @(
        'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options',
        'HKLM:\SOFTWARE\Wow6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options'
    )
}
else {
    @($IfeoRootPath)
}
if (-not $ElevatedRelaunch -and -not $DryRun -and -not $WhatIf -and
    -not (Test-CurrentPrincipalIsAdministrator) -and
    (Test-BlitzNoAdsIfeoPresent -Roots $needsIfeoRoots)) {
    $elevationPowershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $uninstallScriptPath = $PSCommandPath
    if ([string]::IsNullOrWhiteSpace($uninstallScriptPath)) {
        $uninstallScriptPath = $MyInvocation.MyCommand.Path
    }
    $relaunchArguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "' + $uninstallScriptPath.Replace('"', '\"') + '"'
    $relaunchArguments += ' -Base "' + $Base.Replace('"', '\"') + '"'
    $relaunchArguments += ' -StatePath "' + $StatePath.Replace('"', '\"') + '"'
    $relaunchArguments += ' -RunKey "' + $RunKey.Replace('"', '\"') + '"'
    $relaunchArguments += ' -LauncherShortcutName "' + $LauncherShortcutName.Replace('"', '\"') + '"'
    if (-not [string]::IsNullOrWhiteSpace($StartMenuDir)) {
        $relaunchArguments += ' -StartMenuDir "' + $StartMenuDir.Replace('"', '\"') + '"'
    }
    if (-not [string]::IsNullOrWhiteSpace($IfeoRootPath)) {
        $relaunchArguments += ' -IfeoRootPath "' + $IfeoRootPath.Replace('"', '\"') + '"'
    }
    if (-not [string]::IsNullOrWhiteSpace($BlitzInstallDir)) {
        $relaunchArguments += ' -BlitzInstallDir "' + $BlitzInstallDir.Replace('"', '\"') + '"'
    }
    $relaunchArguments += ' -UninstallKeyPath "' + $UninstallKeyPath.Replace('"', '\"') + '"'
    if (-not [string]::IsNullOrWhiteSpace($AppDir)) {
        $relaunchArguments += ' -AppDir "' + $AppDir.Replace('"', '\"') + '"'
    }
    if ($RevertHosts) { $relaunchArguments += ' -RevertHosts' }
    if ($SkipAppTreeRemoval) { $relaunchArguments += ' -SkipAppTreeRemoval' }
    $relaunchArguments += ' -ElevatedRelaunch'
    try {
        $elevatedChild = Start-Process -FilePath $elevationPowershellExe -Verb RunAs `
            -ArgumentList $relaunchArguments -WindowStyle Hidden -Wait -PassThru -ErrorAction Stop
        Write-Host "elevated uninstall exited with code $($elevatedChild.ExitCode)"
        exit $elevatedChild.ExitCode
    }
    catch {
        Write-Warning "elevated uninstall relaunch failed: $($_.Exception.Message)"
        exit 1
    }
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
function Resolve-UninstallBlitzInstallDir {
    param(
        [string]$ExplicitDir,
        [string]$AppRootDir,
        [string]$LocalAppDataDir
    )
    # Order: explicit -BlitzInstallDir, then the wrapper config InstallDir
    # recorded at install time, then registry discovery (HKCU and HKLM
    # Uninstall InstallLocation, both views), then the default. The winning
    # source is logged for every resolution.
    if (-not [string]::IsNullOrWhiteSpace($ExplicitDir)) {
        $resolved = $ExplicitDir.Trim().TrimEnd('\')
        Write-Host "Blitz install dir (parameter): $resolved"
        return $resolved
    }
    try {
        $wrapperConfigPath = Join-Path $AppRootDir 'wrapper\wrapper.config.json'
        if (Test-Path -LiteralPath $wrapperConfigPath) {
            $wrapperConfig = Get-Content -LiteralPath $wrapperConfigPath -Raw -ErrorAction Stop | ConvertFrom-Json
            $configDir = ([string]$wrapperConfig.InstallDir).Trim().TrimEnd('\')
            if (-not [string]::IsNullOrWhiteSpace($configDir)) {
                Write-Host "Blitz install dir (wrapper.config.json): $configDir"
                return $configDir
            }
        }
    }
    catch {
        Write-Warning "could not read wrapper config for Blitz install dir (continuing): $($_.Exception.Message)"
    }
    $candidate = ''
    $uninstallRoots = @(
        'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKCU:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    foreach ($root in $uninstallRoots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        foreach ($subKey in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
            try {
                $props = Get-ItemProperty -LiteralPath $subKey.PSPath -ErrorAction Stop
                $location = ([string]$props.InstallLocation).Trim().Trim('"').TrimEnd('\')
                if ([string]::IsNullOrWhiteSpace($location)) { continue }
                if (Test-Path -LiteralPath (Join-Path $location 'Blitz.exe')) {
                    Write-Host "Blitz install dir (registry): $location"
                    return $location
                }
                if ([string]::IsNullOrEmpty($candidate) -and
                    ([string]$props.DisplayName -like '*Blitz*') -and
                    ($location -like '*\Blitz')) {
                    $candidate = $location
                }
            }
            catch {
                continue
            }
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($candidate)) {
        Write-Host "Blitz install dir (registry): $candidate"
        return $candidate
    }
    $resolvedDefault = Join-Path $LocalAppDataDir 'Programs\Blitz'
    Write-Host "Blitz install dir (default): $resolvedDefault"
    return $resolvedDefault
}

$uninstallAppRoot = Split-Path -Parent $Base
$blitzDir = Resolve-UninstallBlitzInstallDir -ExplicitDir $BlitzInstallDir -AppRootDir $uninstallAppRoot -LocalAppDataDir $env:LOCALAPPDATA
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
    Invoke-UninstallSelfCleanup -UninstallKeyPath $UninstallKeyPath -AppDir $AppDir -Base $Base -DryRun:$DryRun -SkipAppTreeRemoval:$SkipAppTreeRemoval -RunningScript $PSCommandPath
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

Invoke-UninstallSelfCleanup -UninstallKeyPath $UninstallKeyPath -AppDir $AppDir -Base $Base -DryRun:$DryRun -SkipAppTreeRemoval:$SkipAppTreeRemoval -RunningScript $PSCommandPath

Write-Host "done: $restored item(s) restored, $failures failure(s)"
if ($failures -gt 0) { exit 1 }
exit 0
