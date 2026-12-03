param(
    [string]$Python = 'python',
    [string]$Iscc = "$PSScriptRoot\..\.publish\tools\InnoSetup\ISCC.exe"
)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$signingThumbprint = [Environment]::GetEnvironmentVariable('FETCHDOCK_SIGNING_THUMBPRINT', 'User')
if ($signingThumbprint) {
    if ($signingThumbprint -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'FETCHDOCK_SIGNING_THUMBPRINT must be a 40-digit certificate thumbprint'
    }
    $signingCertificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$signingThumbprint"
}
$projectRoot = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $projectRoot
$version = (Get-Content -LiteralPath 'package.json' -Raw -Encoding UTF8 | ConvertFrom-Json).version
$pythonVersion = & $Python -c 'from fetchdock.app_version import VERSION; print(VERSION)'
$extensionVersion = (Get-Content -LiteralPath 'browser_ext\manifest.json' -Raw -Encoding UTF8 | ConvertFrom-Json).version
$lockVersions = & $Python -c 'import json; d=json.load(open(''package-lock.json'')); print(d[''version'']); print(d[''packages''][''''][''version''])'
if ($LASTEXITCODE -ne 0 -or $lockVersions.Count -ne 2 -or
    $version -ne $pythonVersion -or $version -ne $extensionVersion -or
    $version -ne $lockVersions[0] -or $version -ne $lockVersions[1]) {
    throw 'Desktop, extension and npm versions must match'
}
& $Python -m PyInstaller --noconfirm --clean --distpath .publish\dist --workpath .publish\work release\FetchDock.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
$stage = Join-Path $projectRoot '.publish\dist\FetchDock'
if ($signingThumbprint) {
    $exe = Join-Path $stage 'FetchDock.exe'
    $signature = Set-AuthenticodeSignature -LiteralPath $exe -Certificate $signingCertificate -HashAlgorithm SHA256
    if ($signature.Status -ne 'Valid') { throw "FetchDock.exe signature validation failed: $($signature.StatusMessage)" }
    Write-Output "Signed FetchDock.exe with $($signingCertificate.Subject)"
}
Copy-Item -LiteralPath 'browser_ext' -Destination $stage -Recurse -Force
& $Python release/pack_tls_backend.py (Join-Path $stage 'tls-backend.zip')
if ($LASTEXITCODE -ne 0) { throw 'TLS backend packaging failed' }
New-Item -ItemType Directory -Path "$stage\bin","$stage\licenses" -Force | Out-Null
foreach ($tool in @('ffmpeg.exe','ffprobe.exe','yt-dlp.exe','FFmpeg-LICENSE.txt','yt-dlp-LICENSE.txt','yt-dlp-THIRD_PARTY_LICENSES.txt')) {
    Copy-Item -LiteralPath (Join-Path 'bin' $tool) -Destination "$stage\bin" -Force
}
foreach ($file in @('LICENSE','docs\ATTRIBUTION.md','docs\FORMAT_VERIFICATION.md')) {
    Copy-Item -LiteralPath $file -Destination $stage -Force
}
Copy-Item -LiteralPath 'release\INSTALL.md','release\THIRD_PARTY.md' -Destination $stage -Force
$prefix = & $Python -c 'import sys; print(sys.base_prefix)'
Copy-Item -LiteralPath (Join-Path $prefix 'LICENSE.txt') -Destination "$stage\licenses\Python-LICENSE.txt" -Force
$cryptoLicense = & $Python -c 'import importlib.metadata as m; d=m.distribution(''pycryptodome''); print(d.locate_file(next(f for f in d.files if str(f).endswith(''licenses/LICENSE.rst''))).parent)'
Copy-Item -LiteralPath $cryptoLicense -Destination "$stage\licenses\pycryptodome" -Recurse -Force
$additionalLicenses = & $Python -c 'import importlib.metadata as m, json; print(json.dumps([{''package'': n, ''path'': str(d.locate_file(f))} for n in (''pyinstaller'', ''cffi'', ''pycparser'') for d in [m.distribution(n)] for f in d.files if any(x in str(f).lower() for x in (''license'', ''copying'')) and not str(f).endswith(''.py'')]))' | ConvertFrom-Json
foreach ($license in $additionalLicenses) {
    $licenseDir = Join-Path "$stage\licenses" $license.package
    New-Item -ItemType Directory -Path $licenseDir -Force | Out-Null
    Copy-Item -LiteralPath $license.path -Destination $licenseDir -Force
}
& $Iscc "/DAppVersion=$version" release\FetchDock.iss
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }
Compress-Archive -Path "$stage\*" -DestinationPath ".publish\artifacts\FetchDock-$version-windows-x64-portable.zip" -Force
Write-Output 'Installer and portable archive are in .publish\artifacts.'
