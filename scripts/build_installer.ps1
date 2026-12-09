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

if ($Version -notmatch '^\d+\.\d+\.\d+([-+][0-9A-Za-z-\.]+)?$') {
    throw "Invalid version '$Version': expected MAJOR.MINOR.PATCH with optional -/+ suffix."
}

function Get-NormalizedPathForCompare([string]$PathValue) {
    $fullPath = [System.IO.Path]::GetFullPath($PathValue)
    $pathRoot = [System.IO.Path]::GetPathRoot($fullPath)
    if ($fullPath.Length -gt $pathRoot.Length) {
        $fullPath = $fullPath.TrimEnd('\', '/')
    }
    return $fullPath
}

$resolvedOutDir = Get-NormalizedPathForCompare $OutDir
$resolvedRepo = Get-NormalizedPathForCompare $repo
$filesystemRoot = Get-NormalizedPathForCompare ([System.IO.Path]::GetPathRoot($resolvedOutDir))
if ([string]::Equals($resolvedOutDir, $resolvedRepo, [System.StringComparison]::OrdinalIgnoreCase) -or
    [string]::Equals($resolvedOutDir, $filesystemRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Invalid OutDir '$OutDir': refusing to use the repo root or filesystem root as the build output directory."
}
$OutDir = $resolvedOutDir

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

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

function Invoke-Csc([string[]]$CscArguments) {
    & $csc @CscArguments
    if ($LASTEXITCODE -ne 0) {
        throw "csc failed with exit code $LASTEXITCODE"
    }
}

function Get-Sha256Hex([string]$Path) {
    # Get-FileHash lives in Microsoft.PowerShell.Utility, which some hosts
    # (notably CI images) fail to autoload; fall back to .NET SHA256 there.
    if (Get-Command Get-FileHash -ErrorAction SilentlyContinue) {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    }
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $sha256 = [System.Security.Cryptography.SHA256]::Create()
        try {
            return ([System.BitConverter]::ToString($sha256.ComputeHash($stream)) -replace '-', '')
        }
        finally {
            $sha256.Dispose()
        }
    }
    finally {
        $stream.Dispose()
    }
}

$frameworkDir = Split-Path -Parent $csc

# --- build the IFEO wrapper first -------------------------------------------
# The wrapper is a GUI-subsystem shim with no requestedExecutionLevel manifest:
# it must run unelevated for any user, unlike Setup/Clean (requireAdministrator).
# It goes into its own subdirectory so a release glob of <OutDir>\*.exe keeps
# matching only Setup and Clean.
$wrapperSource = Join-Path $repo 'installer\BlitzNoAdsWrapper.cs'
$wrapperDir = Join-Path $OutDir 'wrapper'
New-Item -ItemType Directory -Force -Path $wrapperDir | Out-Null
$wrapperExe = Join-Path $wrapperDir 'BlitzNoAdsWrapper.exe'
if (Test-Path -LiteralPath $wrapperExe) {
    Remove-Item -LiteralPath $wrapperExe -Force
}
$wrapperArguments = @(
    '/nologo',
    '/target:winexe',
    '/optimize+',
    "/out:$wrapperExe",
    ('/reference:' + (Join-Path $frameworkDir 'System.dll')),
    ('/reference:' + (Join-Path $frameworkDir 'System.Windows.Forms.dll')),
    ('/reference:' + (Join-Path $frameworkDir 'System.Web.Extensions.dll')),
    $wrapperSource
)
Invoke-Csc $wrapperArguments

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

# Version stamp shipped in the payload; installer and bootstrapper read it.
[System.IO.File]::WriteAllText(
    (Join-Path $stage 'version.txt'), $Version + "`r`n",
    (New-Object System.Text.UTF8Encoding $false))

# Bytecode caches are machine-specific noise; never ship them.
Get-ChildItem -Path (Join-Path $stage 'scripts') -Directory -Filter '__pycache__' -Recurse |
    Remove-Item -Recurse -Force

# The wrapper ships at the payload root as wrapper\BlitzNoAdsWrapper.exe, so
# install.ps1 finds it at <appRoot>\wrapper after extraction (outside the Blitz
# install directory the NSIS updater replaces).
$stageWrapperDir = Join-Path $stage 'wrapper'
New-Item -ItemType Directory -Force -Path $stageWrapperDir | Out-Null
Copy-Item -LiteralPath $wrapperExe -Destination $stageWrapperDir -Force

# Payload integrity manifest: every staged file except the manifest itself.
$stageFullPath = [System.IO.Path]::GetFullPath($stage)
$manifestPath = Join-Path $stage 'SHA256SUMS.txt'
$manifestEntries = @()
foreach ($stagedFile in @(Get-ChildItem -LiteralPath $stage -File -Recurse)) {
    if ([string]::Equals($stagedFile.FullName, $manifestPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        continue
    }
    $relativePath = $stagedFile.FullName.Substring($stageFullPath.Length).TrimStart('\', '/') -replace '\\', '/'
    $manifestEntries += [PSCustomObject]@{
        Hash         = (Get-Sha256Hex $stagedFile.FullName).ToLowerInvariant()
        RelativePath = $relativePath
    }
}
$manifestEntries = @($manifestEntries | Sort-Object -Property RelativePath)
$manifestLines = @($manifestEntries | ForEach-Object { "$($_.Hash)  $($_.RelativePath)" })
$manifestContent = ''
if ($manifestLines.Count -gt 0) {
    $manifestContent = ($manifestLines -join "`r`n") + "`r`n"
}
[System.IO.File]::WriteAllText(
    $manifestPath, $manifestContent,
    (New-Object System.Text.UTF8Encoding $false))
Write-Host "SHA256SUMS.txt: $($manifestEntries.Count) files"

$zip = Join-Path $OutDir 'payload.zip'
if (Test-Path -LiteralPath $zip) {
    Remove-Item -LiteralPath $zip -Force
}
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -Force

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
# Shield icon for the Setup exe (Explorer, UAC prompt, taskbar), generated
# from the final logo so nothing binary has to live in the repo.
$setupIcon = Join-Path $OutDir 'setup.ico'
try {
    Add-Type -AssemblyName System.Drawing
    $logoPath = Join-Path $repo 'assets\candidates\logo-4-shield-only.png'
    $srcBitmap = New-Object System.Drawing.Bitmap $logoPath
    $iconBitmap = New-Object System.Drawing.Bitmap 256, 256
    $iconGraphics = [System.Drawing.Graphics]::FromImage($iconBitmap)
    $iconGraphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $iconGraphics.DrawImage($srcBitmap, 0, 0, 256, 256)
    $setupIconObj = [System.Drawing.Icon]::FromHandle($iconBitmap.GetHicon())
    $iconStream = [System.IO.File]::Open($setupIcon, [System.IO.FileMode]::Create)
    try {
        $setupIconObj.Save($iconStream)
    }
    finally {
        $iconStream.Close()
        $setupIconObj.Dispose()
        $iconGraphics.Dispose()
        $iconBitmap.Dispose()
        $srcBitmap.Dispose()
    }
}
catch {
    Write-Warning "setup.ico generation failed; continuing without an icon: $($_.Exception.Message)"
    $setupIcon = $null
}

$arguments = @(
    '/nologo',
    '/target:exe',
    '/optimize+',
    "/out:$exePath"
)
foreach ($reference in @(
        'System.dll',
        'System.Drawing.dll',
        'System.Windows.Forms.dll',
        'System.IO.Compression.dll',
        'System.IO.Compression.FileSystem.dll')) {
    $arguments += ('/reference:' + (Join-Path $frameworkDir $reference))
}
$arguments += "/resource:$zip,PayloadZip"
$arguments += ('/resource:' + (Join-Path $repo 'assets\candidates\logo-4-shield-only.png') + ',BlitzLogoPng')
if ($setupIcon) {
    $arguments += "/win32icon:$setupIcon"
}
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
# Embedded copies let Clean restore wiring even when the installed app folder
# was already deleted. uninstall.ps1 dot-sources wiring_state.ps1 and invokes
# hosts_revert.ps1, so those three are the whole dependency closure.
$cleanArguments += ('/resource:' + (Join-Path $repo 'scripts\uninstall.ps1') + ',UninstallPs1')
$cleanArguments += ('/resource:' + (Join-Path $repo 'scripts\wiring_state.ps1') + ',WiringStatePs1')
$cleanArguments += ('/resource:' + (Join-Path $repo 'scripts\hosts_revert.ps1') + ',HostsRevertPs1')
$cleanArguments += $cleanSource
Invoke-Csc $cleanArguments

# --- report -----------------------------------------------------------------
$exe = Get-Item -LiteralPath $exePath
$hash = Get-Sha256Hex $exePath
Write-Host "installer: $exePath"
Write-Host "size: $($exe.Length) bytes"
Write-Host "sha256: $hash"
$cleanExe = Get-Item -LiteralPath $cleanExePath
$cleanHash = Get-Sha256Hex $cleanExePath
Write-Host "cleaner: $cleanExePath"
Write-Host "size: $($cleanExe.Length) bytes"
Write-Host "sha256: $cleanHash"
$wrapper = Get-Item -LiteralPath $wrapperExe
$wrapperHash = Get-Sha256Hex $wrapperExe
Write-Host "wrapper: $wrapperExe"
Write-Host "size: $($wrapper.Length) bytes"
Write-Host "sha256: $wrapperHash"
Write-Host "payload: $zip"
if (-not $NoManifest) {
    Write-Host 'manifest: requireAdministrator (expect a UAC prompt on launch)'
}
