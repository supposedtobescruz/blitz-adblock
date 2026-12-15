# Routes every existing Blitz launcher through launch_noads.ps1 so the PAC is
# always applied, no matter which icon is used (desktop, Start Menu, taskbar
# pin, autostart registry value).
#
# Original shortcut targets and the Run value are recorded once in
# build\wiring-state.json before being changed. Running the script twice is
# harmless and keeps the first-seen originals. -DryRun changes nothing, so it
# does not write the state file either.
#
# Each shortcut and Run value is handled independently: a failing item is
# reported and skipped, and the exit code is 1 when any item failed.
#
# Original Blitz arguments are forwarded to the launcher (-BlitzArgs) so a
# retargeted icon behaves like the original one; for Run values every
# argument after the exe token is preserved verbatim. Target detection is
# by exact exe leaf filename, so NotBlitz.exe and a Blitz.exe mentioned
# only in argument text are left untouched.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1 -DryRun
param(
    [string]$Base = $PSScriptRoot,
    [switch]$DryRun,
    [switch]$SkipAutostart,
    [string[]]$ShortcutDirs = @(),
    [string]$StatePath = '',
    [string]$RunKeyPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
)

$ErrorActionPreference = 'Stop'

. (Join-Path $PSScriptRoot 'wiring_state.ps1')
if (-not $ShortcutDirs) {
    $ShortcutDirs = Get-WiringShortcutDirs
}
if ([string]::IsNullOrWhiteSpace($StatePath)) {
    $StatePath = Get-WiringStatePath -Base $Base
}

$buildDir = Join-Path $Base '..\build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$launcher = Join-Path $Base 'launch_noads.ps1'
if (-not (Test-Path $launcher)) {
    Write-Error "launcher missing: $launcher"
    exit 1
}

$blitzExe = Join-Path $env:LOCALAPPDATA 'Programs\Blitz\Blitz.exe'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

$shell = New-Object -ComObject WScript.Shell
$changed = 0
$failures = 0

foreach ($dir in $ShortcutDirs) {
    if (-not (Test-Path $dir)) { continue }
    $enumErrors = $null
    $shortcutItems = @(Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction Continue -ErrorVariable enumErrors)
    if ($enumErrors) {
        foreach ($enumError in @($enumErrors)) {
            $script:failures++
            Write-Host "FAILED: enumerating shortcuts in $dir - $($enumError.Exception.Message)"
        }
    }
    foreach ($shortcutItem in $shortcutItems) {
        $path = $shortcutItem.FullName
        try {
            $shortcut = $shell.CreateShortcut($path)
            $target = [string]$shortcut.TargetPath
            if (-not (Test-BlitzExecutablePath $target)) { continue }
            if ($target -eq $powershell) { continue }
            if (Test-WiringLauncherArguments ([string]$shortcut.Arguments)) { continue }

            if ($DryRun) {
                Write-Host "would retarget: $path"
                continue
            }

            # Records the original first; if this fails the shortcut is left
            # untouched so a later run can still capture the true original.
            Save-WiringShortcut -StatePath $StatePath -Path $path `
                -TargetPath $target -Arguments ([string]$shortcut.Arguments) `
                -WorkingDirectory ([string]$shortcut.WorkingDirectory) `
                -IconLocation ([string]$shortcut.IconLocation) `
                -Description ([string]$shortcut.Description)

            $shortcut.TargetPath = $powershell
            $shortcut.Arguments = Get-WiringLauncherArguments -Launcher $launcher `
                -OriginalArguments ([string]$shortcut.Arguments)
            $shortcut.WorkingDirectory = Split-Path $blitzExe -Parent
            if (Test-Path $blitzExe) { $shortcut.IconLocation = "$blitzExe,0" }
            $shortcut.Description = 'Blitz with ad domains routed to a dead proxy (Blitz process only)'
            $shortcut.Save()
            Write-Host "retargeted: $path"
            $script:changed++
        }
        catch {
            $script:failures++
            Write-Host "FAILED: $path - $($_.Exception.Message)"
        }
    }
}

if (-not $SkipAutostart) {
    $runKey = $RunKeyPath
    $properties = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    if ($properties) {
        foreach ($property in $properties.PSObject.Properties) {
            try {
                if ($property.Name -in @('PSPath', 'PSParentPath', 'PSChildName', 'PSDrive', 'PSProvider', 'PSIsContainer')) { continue }
                $value = [string]$property.Value
                $parts = Get-RunValueBlitzParts $value
                if (-not $parts.IsBlitz) { continue }
                if (Test-WiringLauncherArguments $value) { continue }

                # Preserve every argument after the exe token verbatim.
                $newValue = '"' + $powershell + '" ' + (Get-WiringLauncherArguments `
                    -Launcher $launcher -OriginalArguments $parts.Arguments)
                if ($DryRun) {
                    Write-Host "would update Run value: $($property.Name) = $newValue"
                    continue
                }
                # Records the original first; a failed state save leaves the
                # Run value untouched.
                Save-WiringRunValue -StatePath $StatePath -Name $property.Name -Value $value
                Set-ItemProperty -Path $runKey -Name $property.Name -Value $newValue -ErrorAction Stop
                Write-Host "updated Run value: $($property.Name)"
                $script:changed++
            }
            catch {
                $script:failures++
                Write-Host "FAILED: Run value $($property.Name) - $($_.Exception.Message)"
            }
        }
    }
}

Write-Host "done: $changed change(s), $failures failure(s)"
if ($failures -gt 0) { exit 1 }
exit 0
