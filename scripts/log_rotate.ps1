# Dot-sourceable log rotation helper for the PowerShell launcher.
#
# Rotating before the append keeps build\sync.log bounded. Every failure
# (missing file, locked file, permissions) is swallowed and reported as
# $false: logging must never abort a launch.
#
# Usage:
#   . (Join-Path $PSScriptRoot 'log_rotate.ps1')
#   [void](Rotate-LogFile -Path $log)
param()

function Rotate-LogFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [int]$MaxBytes = 1000000,
        [int]$Backups = 3
    )
    try {
        if ($Backups -lt 1 -or $MaxBytes -lt 0) {
            return $false
        }
        if (-not (Test-Path -LiteralPath $Path)) {
            return $false
        }
        $item = Get-Item -LiteralPath $Path -ErrorAction Stop
        if ($item.Length -le $MaxBytes) {
            return $false
        }

        $oldest = "$Path.$Backups"
        if (Test-Path -LiteralPath $oldest) {
            Remove-Item -LiteralPath $oldest -Force -ErrorAction Stop
        }
        for ($i = $Backups; $i -gt 1; $i--) {
            $source = "$Path.$($i - 1)"
            if (Test-Path -LiteralPath $source) {
                Move-Item -LiteralPath $source -Destination "$Path.$i" -Force -ErrorAction Stop
            }
        }
        Move-Item -LiteralPath $Path -Destination "$Path.1" -Force -ErrorAction Stop
        return $true
    }
    catch {
        return $false
    }
}
