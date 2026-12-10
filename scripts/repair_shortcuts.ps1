# Silently checks the Blitz launchers and restores the launcher wiring when a
# Blitz update rewrote them. Scans the same directories as retarget_shortcuts.ps1
# and records first-seen originals in build\wiring-state.json.
#
# Each shortcut and Run value is handled independently: state-save and Save()
# failures leave that item untouched and are printed as FAILED lines. Repair is
# a best-effort background safety, so the exit code stays 0.
param(
    [string]$Base = $PSScriptRoot,
    [switch]$SkipAutostart,
    [string[]]$ShortcutDirs = @(),
    [string]$StatePath = '',
    [string]$RunKeyPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
)

$ErrorActionPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot 'wiring_state.ps1')
if (-not $ShortcutDirs) {
    $ShortcutDirs = Get-WiringShortcutDirs
}
if ([string]::IsNullOrWhiteSpace($StatePath)) {
    $StatePath = Get-WiringStatePath -Base $Base
}

$launcher = Join-Path $Base 'launch_noads.ps1'
if (-not (Test-Path $launcher)) { exit 0 }

$script:RepairDebug = ($env:BLITZ_NOADS_REPAIR_DEBUG -eq '1')
if ($script:RepairDebug) {
    Write-Host "DBG dirs=[$($ShortcutDirs -join '|')] state=$StatePath base=$Base"
}

$blitzExe = Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

$repaired = 0
$failures = 0

function Repair-Shortcut([string]$Path, [string]$StateFile) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    # Local strict mode for the critical section: a swallowed state-save or
    # Save() error must not be mistaken for a successful repair.
    $ErrorActionPreference = 'Stop'
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($Path)
        $targetPath = [string]$shortcut.TargetPath
        $arguments = [string]$shortcut.Arguments
        if ($script:RepairDebug) {
            $dbgEntry = Get-WiringShortcutEntry -StatePath $StateFile -Path $Path
            Write-Host "DBG file=$Path leaf=$([IO.Path]::GetFileName($targetPath)) launcherArgs=$(Test-WiringLauncherArguments $arguments) entryFound=$($null -ne $dbgEntry)"
        }
        if ((Test-BlitzExecutablePath $targetPath) -and
            -not (Test-WiringLauncherArguments $arguments)) {
            # Records the original first; if this fails the shortcut is left
            # untouched so a later run can still capture the true original.
            # Original arguments are forwarded to the launcher (-BlitzArgs).
            Save-WiringShortcut -StatePath $StateFile -Path $Path `
                -TargetPath $targetPath `
                -Arguments $arguments `
                -WorkingDirectory ([string]$shortcut.WorkingDirectory) `
                -IconLocation ([string]$shortcut.IconLocation) `
                -Description ([string]$shortcut.Description)
            $shortcut.TargetPath = $powershell
            $shortcut.Arguments = Get-WiringLauncherArguments -Launcher $launcher `
                -OriginalArguments $arguments
            $shortcut.WorkingDirectory = Split-Path $blitzExe -Parent
            if (Test-Path $blitzExe) { $shortcut.IconLocation = "$blitzExe,0" }
            $shortcut.Description = 'Blitz with ad domains routed to a dead proxy (Blitz process only)'
            $shortcut.Save()
            Write-Host "repaired: $Path"
            $script:repaired++
        }
        elseif (([IO.Path]::GetFileName($targetPath) -ieq 'powershell.exe' -or
                [IO.Path]::GetFileName($targetPath) -ieq 'pwsh.exe') -and
            (Test-WiringLauncherArguments $arguments) -and
            ($arguments -notmatch '(?i)-BlitzArgs\s')) {
            # Backfill: shortcuts retargeted before argument forwarding
            # existed point at the launcher without -BlitzArgs. Recover the
            # original arguments from the wiring state (first-seen originals)
            # and forward them now.
            $entry = Get-WiringShortcutEntry -StatePath $StateFile -Path $Path
            if ($null -ne $entry -and
                -not [string]::IsNullOrWhiteSpace([string]$entry.arguments)) {
                $shortcut.Arguments = Get-WiringLauncherArguments -Launcher $launcher `
                    -OriginalArguments ([string]$entry.arguments)
                $shortcut.Save()
                Write-Host "repaired shortcut arguments: $Path"
                $script:repaired++
            }
        }
    }
    catch {
        $script:failures++
        Write-Host "FAILED: $Path - $($_.Exception.Message)"
    }
}

foreach ($dir in $ShortcutDirs) {
    if ($script:RepairDebug) {
        $dbgFiles = @(Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction SilentlyContinue)
        Write-Host "DBG dir=$dir exists=$(Test-Path $dir) lnkCount=$($dbgFiles.Count)"
    }
    if (-not (Test-Path $dir)) { continue }
    Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        Repair-Shortcut -Path $_.FullName -StateFile $StatePath
    }
}

if (-not $SkipAutostart) {
    $runKey = $RunKeyPath
    $properties = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    if ($properties) {
        foreach ($property in $properties.PSObject.Properties) {
            try {
                if ($property.Name -like 'PS*') { continue }
                $value = [string]$property.Value
                $parts = Get-RunValueBlitzParts $value
                if ($parts.IsBlitz -and -not (Test-WiringLauncherArguments $value)) {
                    # Preserve every argument after the exe token verbatim.
                    Save-WiringRunValue -StatePath $StatePath -Name $property.Name -Value $value
                    $newValue = '"' + $powershell + '" ' + (Get-WiringLauncherArguments `
                        -Launcher $launcher -OriginalArguments $parts.Arguments)
                    Set-ItemProperty -Path $runKey -Name $property.Name -Value $newValue -ErrorAction Stop
                    Write-Host "repaired Run value: $($property.Name)"
                    $script:repaired++
                }
                elseif ((Test-WiringLauncherArguments $value) -and
                    ($value -notmatch '(?i)-BlitzArgs\s')) {
                    # Backfill Run values retargeted before argument
                    # forwarding existed, from the saved original value.
                    $entry = Get-WiringRunValueEntry -StatePath $StatePath -Name $property.Name
                    if ($null -ne $entry) {
                        $savedParts = Get-RunValueBlitzParts ([string]$entry.value)
                        if ($savedParts.IsBlitz -and
                            -not [string]::IsNullOrWhiteSpace($savedParts.Arguments)) {
                            $newValue = '"' + $powershell + '" ' + (Get-WiringLauncherArguments `
                                -Launcher $launcher -OriginalArguments $savedParts.Arguments)
                            Set-ItemProperty -Path $runKey -Name $property.Name -Value $newValue -ErrorAction Stop
                            Write-Host "repaired Run value arguments: $($property.Name)"
                            $script:repaired++
                        }
                    }
                }
            }
            catch {
                $script:failures++
                Write-Host "FAILED: Run value $($property.Name) - $($_.Exception.Message)"
            }
        }
    }
}

Write-Host "done: $repaired repair(s), $failures failure(s)"
exit 0
