# Builds the self-elevating BlitzNoAds-Setup-<version>.exe and the standalone
# BlitzNoAds-Clean-<version>.exe.
#
# The app payload is a zip of the runtime files (scripts, data, docs, domain
# list, manifests). It is embedded as the "PayloadZip" resource of the C#
# bootstrapper compiled with the in-box .NET Framework csc.exe. No network
# access is needed.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1 -NoManifest
param(
    [string]$OutDir = '',
    [switch]$NoManifest,
    [string]$Version = ''
)

$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $repo 'build\installer'
}
if ([string]::IsNullOrWhiteSpace($Version)) {
    $pyprojectPath = Join-Path $repo 'pyproject.toml'
    $versionMatch = [regex]::Match(
        (Get-Content -LiteralPath $pyprojectPath -Raw),
        '(?m)^\s*version\s*=\s*"([^"]+)"')
    if ($versionMatch.Success) {
        $Version = $versionMatch.Groups[1].Value
    }
    else {
        $Version = '0.0.0'
    }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stage = Join-Path $OutDir 'stage-payload'
if (Test-Path -LiteralPath $stage) {
    Remove-Item -LiteralPath $stage -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $stage | Out-Null

# --- stage the runtime payload ----------------------------------------------
foreach ($dir in @('scripts', 'data', 'docs')) {
    Copy-Item -Path (Join-Path $repo $dir) -Destination $stage -Recurse -Force
}
foreach ($file in @(
        'domains.txt',
        'README.md',
        'LICENSE',
        'CHANGELOG.md',
        'CONTRIBUTING.md',
        'pyproject.toml')) {
    Copy-Item -Path (Join-Path $repo $file) -Destination $stage -Force
}

# Bytecode caches are machine-specific noise; never ship them.
Get-ChildItem -Path (Join-Path $stage 'scripts') -Directory -Filter '__pycache__' -Recurse |
    Remove-Item -Recurse -Force

$zip = Join-Path $OutDir 'payload.zip'
if (Test-Path -LiteralPath $zip) {
    Remove-Item -LiteralPath $zip -Force
}
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -Force

# --- locate csc --------------------------------------------------------------
$csc = $null
foreach ($candidate in @(
        'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe',
        'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe')) {
    if (Test-Path -LiteralPath $candidate) {
        $csc = $candidate
        break
    }
}
if (-not $csc) {
    throw 'csc.exe not found under the .NET Framework v4.0.30319 directory.'
}

$source = Join-Path $repo 'installer\BlitzNoAdsSetup.cs'
$cleanSource = Join-Path $repo 'installer\BlitzNoAdsClean.cs'
$manifest = Join-Path $repo 'installer\app.manifest'
$exePath = Join-Path $OutDir ('BlitzNoAds-Setup-' + $Version + '.exe')
$cleanExePath = Join-Path $OutDir ('BlitzNoAds-Clean-' + $Version + '.exe')
foreach ($path in @($exePath, $cleanExePath)) {
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Force
    }
}

function Invoke-Csc([string[]]$CscArguments) {
    & $csc @CscArguments
    if ($LASTEXITCODE -ne 0) {
        throw "csc failed with exit code $LASTEXITCODE"
    }
}

$frameworkDir = Split-Path -Parent $csc
$arguments = @(
    '/nologo',
    '/target:exe',
    '/optimize+',
    "/out:$exePath"
)
foreach ($reference in @(
        'System.Windows.Forms.dll',
        'System.IO.Compression.dll',
        'System.IO.Compression.FileSystem.dll')) {
    $arguments += ('/reference:' + (Join-Path $frameworkDir $reference))
}
$arguments += "/resource:$zip,PayloadZip"
if (-not $NoManifest) {
    $arguments += "/win32manifest:$manifest"
}
$arguments += $source
Invoke-Csc $arguments

$cleanArguments = @(
    '/nologo',
    '/target:exe',
    '/optimize+',
    "/out:$cleanExePath",
    ('/reference:' + (Join-Path $frameworkDir 'System.dll'))
)
if (-not $NoManifest) {
    $cleanArguments += "/win32manifest:$manifest"
}

# A generated icon keeps the cleaner identifiable in Explorer. Nothing binary
# lives in the repo, and the Setup build stays byte-identical in its inputs.
$cleanIcon = Join-Path $OutDir 'clean.ico'
try {
    Add-Type -AssemblyName System.Drawing
    $bitmap = New-Object System.Drawing.Bitmap 256, 256
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.Clear([System.Drawing.Color]::Transparent)
    $background = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 24, 32, 48))
    $graphics.FillEllipse($background, 8, 8, 240, 240)
    $accent = New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(255, 90, 190, 255))
    $graphics.FillRectangle($accent, 86, 70, 84, 40)
    $graphics.FillRectangle($accent, 86, 146, 84, 40)
    $icon = [System.Drawing.Icon]::FromHandle($bitmap.GetHicon())
    $iconStream = [System.IO.File]::Open($cleanIcon, [System.IO.FileMode]::Create)
    try {
        $icon.Save($iconStream)
    }
    finally {
        $iconStream.Close()
        $icon.Dispose()
    }
}
catch {
    Write-Warning "clean.ico generation failed; continuing without an icon: $($_.Exception.Message)"
    $cleanIcon = $null
}
finally {
    if ($graphics) { $graphics.Dispose() }
    if ($bitmap) { $bitmap.Dispose() }
    if ($background) { $background.Dispose() }
    if ($accent) { $accent.Dispose() }
}
if ($cleanIcon) {
    $cleanArguments += "/win32icon:$cleanIcon"
}
$cleanArguments += $cleanSource
Invoke-Csc $cleanArguments

# --- report -----------------------------------------------------------------
$exe = Get-Item -LiteralPath $exePath
$hash = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash
Write-Host "installer: $exePath"
Write-Host "size: $($exe.Length) bytes"
Write-Host "sha256: $hash"
$cleanExe = Get-Item -LiteralPath $cleanExePath
$cleanHash = (Get-FileHash -LiteralPath $cleanExePath -Algorithm SHA256).Hash
Write-Host "cleaner: $cleanExePath"
Write-Host "size: $($cleanExe.Length) bytes"
Write-Host "sha256: $cleanHash"
Write-Host "payload: $zip"
if (-not $NoManifest) {
    Write-Host 'manifest: requireAdministrator (expect a UAC prompt on launch)'
}
