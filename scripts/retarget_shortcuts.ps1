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
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1 -DryRun
param(
    [string]$Base = $PSScriptRoot,
    [switch]$DryRun,
    [switch]$SkipAutostart,
    [string[]]$ShortcutDirs = @(),
    [string]$StatePath = ''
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
$launcherArgs = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'

$shell = New-Object -ComObject WScript.Shell
$changed = 0
$failures = 0

foreach ($dir in $ShortcutDirs) {
    if (-not (Test-Path $dir)) { continue }
    Get-ChildItem $dir -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        $path = $_.FullName
        try {
            $shortcut = $shell.CreateShortcut($path)
            $target = [string]$shortcut.TargetPath
            if ($target -notlike '*Blitz.exe') { return }
            if ($target -eq $powershell) { return }
            if ($shortcut.Arguments -like '*launch_noads.ps1*') { return }

            if ($DryRun) {
                Write-Host "would retarget: $path"
                return
            }

            # Records the original first; if this fails the shortcut is left
            # untouched so a later run can still capture the true original.
            Save-WiringShortcut -StatePath $StatePath -Path $path `
                -TargetPath $target -Arguments ([string]$shortcut.Arguments) `
                -WorkingDirectory ([string]$shortcut.WorkingDirectory) `
                -IconLocation ([string]$shortcut.IconLocation) `
                -Description ([string]$shortcut.Description)

            $shortcut.TargetPath = $powershell
            $shortcut.Arguments = $launcherArgs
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
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $properties = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
    if ($properties) {
        foreach ($property in $properties.PSObject.Properties) {
            try {
                if ($property.Name -like 'PS*') { continue }
                $value = [string]$property.Value
                if ($value -notlike '*Blitz.exe*') { continue }
                if ($value -like '*launch_noads.ps1*') { continue }

                $extra = ''
                if ($value -match '--autostart') { $extra = ' -BlitzArgs "--autostart"' }
                $newValue = '"' + $powershell + '" ' + $launcherArgs + $extra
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
