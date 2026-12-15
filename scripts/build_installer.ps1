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
#   powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1 -TestHooks
#     (-TestHooks defines BLITZ_NOADS_TEST_HOOKS for Setup and Clean only, so
#      their test-only env hooks compile in; release builds omit it and the
#      hooks stay compiled out. Wrapper never takes the define.)
param(
    [string]$OutDir = '',
    [switch]$NoManifest,
    [switch]$TestHooks,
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

# Windows assembly and file versions take four numeric fields; pyproject only
# carries MAJOR.MINOR.PATCH[(-|+)suffix], so the revision is 0 and any suffix
# survives only in the informational version (and the exe file name).
$versionParts = [regex]::Match($Version, '^(\d+)\.(\d+)\.(\d+)(?:[-+]([0-9A-Za-z-\.]+))?$')
if (-not $versionParts.Success) {
    throw "Invalid version '$Version': every version component must be numeric."
}
$numericParts = @(
    $versionParts.Groups[1].Value,
    $versionParts.Groups[2].Value,
    $versionParts.Groups[3].Value)
foreach ($numericPart in $numericParts) {
    if ([int]$numericPart -gt 65535) {
        throw "Invalid version '$Version': components must be 0-65535 to fit a Windows file version."
    }
}
$AssemblyVersion = ($numericParts -join '.') + '.0'
$InformationalVersion = $Version

# The Setup GUI footer falls back to the Setup.Version constant when the
# payload is unreadable, and BlitzNoAdsSetup.cs declares its own assembly
# attributes (so it cannot take the generated AssemblyInfo file). The constant
# therefore stays in source and is checked against pyproject here: a stale
# value fails the build instead of shipping silently.
$source = Join-Path $repo 'installer\BlitzNoAdsSetup.cs'
# Shared Fluent 2 GUI primitives and shell helpers, compiled into Setup and
# Clean so both windows draw the same design tokens.
$fluentUi = Join-Path $repo 'installer\FluentUi.cs'
$setupVersionMatch = [regex]::Match(
    (Get-Content -LiteralPath $source -Raw),
    'internal const string Version = "([^"]+)";')
if (-not $setupVersionMatch.Success) {
    throw "installer\BlitzNoAdsSetup.cs: internal const string Version was not found."
}
$setupVersion = $setupVersionMatch.Groups[1].Value
if (-not [string]::Equals($setupVersion, $Version, [System.StringComparison]::Ordinal)) {
    throw ("installer\BlitzNoAdsSetup.cs declares Setup.Version '{0}' but the build version is '{1}'. Keep them in sync." -f $setupVersion, $Version)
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

# --- generated per-exe metadata ---------------------------------------------
# csc.exe has no /assemblyversion switch and /win32res is off-limits, so version
# and identity attributes are emitted as a generated AssemblyInfo source file
# per exe. Manifests come from installer\app.manifest.template, which carries
# the assemblyIdentity name, the 4-part version and the requested execution
# level as placeholders.
$generatedDir = Join-Path $OutDir 'generated'
New-Item -ItemType Directory -Force -Path $generatedDir | Out-Null

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    [System.IO.File]::WriteAllText($Path, $Content, (New-Object System.Text.UTF8Encoding $false))
}

function New-AssemblyInfoSource([string]$Product, [switch]$SkipCompanyAndProduct) {
    $lines = @(
        '// Generated by scripts/build_installer.ps1 from pyproject.toml. Do not edit.',
        'using System.Reflection;',
        '')
    if (-not $SkipCompanyAndProduct) {
        $lines += ('[assembly: AssemblyTitle("{0}")]' -f $Product)
        $lines += '[assembly: AssemblyCompany("BlitzNoAds")]'
        $lines += ('[assembly: AssemblyProduct("{0}")]' -f $Product)
        $lines += ''
    }
    $lines += ('[assembly: AssemblyVersion("{0}")]' -f $AssemblyVersion)
    $lines += ('[assembly: AssemblyFileVersion("{0}")]' -f $AssemblyVersion)
    $lines += ('[assembly: AssemblyInformationalVersion("{0}")]' -f $InformationalVersion)
    return (($lines -join "`r`n") + "`r`n")
}

$manifestTemplate = Join-Path $repo 'installer\app.manifest.template'
if (-not (Test-Path -LiteralPath $manifestTemplate)) {
    throw "Missing manifest template: $manifestTemplate"
}

function New-ExeManifest([string]$IdentityName, [string]$ExecutionLevel) {
    $name = $IdentityName.ToLowerInvariant().Replace('.', '-')
    $target = Join-Path $generatedDir ($name + '.manifest')
    $content = Get-Content -LiteralPath $manifestTemplate -Raw
    $content = $content.Replace('__ASSEMBLY_IDENTITY_NAME__', $IdentityName)
    $content = $content.Replace('__ASSEMBLY_VERSION__', $AssemblyVersion)
    $content = $content.Replace('__EXECUTION_LEVEL__', $ExecutionLevel)
    Write-Utf8NoBom $target $content
    return $target
}

$wrapperInfo = Join-Path $generatedDir 'wrapper.AssemblyInfo.cs'
Write-Utf8NoBom $wrapperInfo (New-AssemblyInfoSource -Product 'Blitz No Ads Wrapper')
$cleanInfo = Join-Path $generatedDir 'clean.AssemblyInfo.cs'
Write-Utf8NoBom $cleanInfo (New-AssemblyInfoSource -Product 'Blitz No Ads Clean')
# BlitzNoAdsSetup.cs already declares AssemblyCompany/AssemblyProduct and a
# duplicate attribute is a compile error (CS0579), so Setup only gets versions.
$setupInfo = Join-Path $generatedDir 'setup.AssemblyInfo.cs'
Write-Utf8NoBom $setupInfo (New-AssemblyInfoSource -Product 'Blitz No Ads Setup' -SkipCompanyAndProduct)

$setupManifest = New-ExeManifest -IdentityName 'BlitzNoAds.Setup' -ExecutionLevel 'requireAdministrator'
$cleanManifest = New-ExeManifest -IdentityName 'BlitzNoAds.Clean' -ExecutionLevel 'requireAdministrator'
$wrapperManifest = New-ExeManifest -IdentityName 'BlitzNoAds.Wrapper' -ExecutionLevel 'asInvoker'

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
# The wrapper is a GUI-subsystem shim built with an asInvoker manifest: it must
# run unelevated for any user, unlike Setup/Clean (requireAdministrator).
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
    ('/reference:' + (Join-Path $frameworkDir 'System.Web.Extensions.dll'))
)
if (-not $NoManifest) {
    $wrapperArguments += "/win32manifest:$wrapperManifest"
}
$wrapperArguments += $wrapperInfo
$wrapperArguments += $wrapperSource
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

# Normalize staged file timestamps (in deterministic sorted order) before
# archiving so the payload zip entry times do not depend on copy times.
# Entry naming is unchanged. Note: the PE binaries stay nondeterministic
# regardless (Framework csc embeds a fresh MVID per build).
$zipTimestamp = [System.DateTime]::new(1980, 1, 1, 0, 0, 0, [System.DateTimeKind]::Utc)
foreach ($stagedFile in @(Get-ChildItem -LiteralPath $stage -File -Recurse | Sort-Object FullName)) {
    $stagedFile.LastWriteTimeUtc = $zipTimestamp
}

$zip = Join-Path $OutDir 'payload.zip'
if (Test-Path -LiteralPath $zip) {
    Remove-Item -LiteralPath $zip -Force
}
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -Force

$cleanSource = Join-Path $repo 'installer\BlitzNoAdsClean.cs'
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
if ($TestHooks) {
    $arguments += '/define:BLITZ_NOADS_TEST_HOOKS'
}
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
    $arguments += "/win32manifest:$setupManifest"
}
$arguments += $setupInfo
$arguments += $source
$arguments += $fluentUi
Invoke-Csc $arguments

$cleanArguments = @(
    '/nologo',
    '/target:exe',
    '/optimize+',
    "/out:$cleanExePath"
)
if ($TestHooks) {
    $cleanArguments += '/define:BLITZ_NOADS_TEST_HOOKS'
}
foreach ($reference in @(
        'System.dll',
        'System.Drawing.dll',
        'System.Windows.Forms.dll')) {
    $cleanArguments += ('/reference:' + (Join-Path $frameworkDir $reference))
}
# Same shield asset as Setup, so the Clean GUI brand rail matches.
$cleanArguments += ('/resource:' + (Join-Path $repo 'assets\candidates\logo-4-shield-only.png') + ',BlitzLogoPng')
if (-not $NoManifest) {
    $cleanArguments += "/win32manifest:$cleanManifest"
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
$cleanArguments += $cleanInfo
$cleanArguments += $cleanSource
$cleanArguments += $fluentUi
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
