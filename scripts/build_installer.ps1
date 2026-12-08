# Builds the self-elevating BlitzNoAds-Setup-<version>.exe.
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
$manifest = Join-Path $repo 'installer\app.manifest'
$exePath = Join-Path $OutDir ('BlitzNoAds-Setup-' + $Version + '.exe')
if (Test-Path -LiteralPath $exePath) {
    Remove-Item -LiteralPath $exePath -Force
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

& $csc @arguments
if ($LASTEXITCODE -ne 0) {
    throw "csc failed with exit code $LASTEXITCODE"
}

# --- report -----------------------------------------------------------------
$exe = Get-Item -LiteralPath $exePath
$hash = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash
Write-Host "installer: $exePath"
Write-Host "size: $($exe.Length) bytes"
Write-Host "sha256: $hash"
Write-Host "payload: $zip"
if (-not $NoManifest) {
    Write-Host 'manifest: requireAdministrator (expect a UAC prompt on launch)'
}
