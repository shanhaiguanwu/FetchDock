$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
$source = Join-Path $project 'browser_ext'
$manifest = Get-Content -LiteralPath (Join-Path $source 'manifest.json') -Encoding UTF8 -Raw | ConvertFrom-Json
$manifest.name = 'FetchDock 浏览器版'
$manifest.description = '右键下载链接、图片和媒体，或扫描网页后批量下载选中的文件。'
$manifest.permissions = @('contextMenus', 'downloads', 'storage', 'notifications', 'webRequest')
$manifest.host_permissions = @('http://*/*', 'https://*/*')
$manifest.content_scripts = @([pscustomobject]@{
    matches = $manifest.host_permissions
    js = @('shared.js', 'content.js')
    run_at = 'document_idle'
})
$manifest.action.default_title = 'FetchDock 浏览器版 · 抓取本页可下载资源'
$manifest.PSObject.Properties.Remove('optional_permissions')
$manifest.PSObject.Properties.Remove('options_ui')

$publish = Join-Path $project '.publish'
$stage = Join-Path $publish "FetchDock-$($manifest.version)-browser-only"
$artifacts = Join-Path $publish 'artifacts'
New-Item -ItemType Directory -Path $stage, $artifacts -Force | Out-Null
$files = @('background.js', 'content.js', 'shared.js', 'resources.html', 'resources.js',
    'resources.css', 'theme.css', 'theme.js', 'icons')
Copy-Item -LiteralPath ($files | ForEach-Object { Join-Path $source $_ }) -Destination $stage -Recurse -Force
Copy-Item -LiteralPath (Join-Path $project 'LICENSE') -Destination $stage -Force
$json = $manifest | ConvertTo-Json -Depth 10
[IO.File]::WriteAllText((Join-Path $stage 'manifest.json'), $json, [Text.UTF8Encoding]::new($false))
$archive = Join-Path $artifacts "FetchDock-$($manifest.version)-browser-only.zip"
$entries = ($files + @('manifest.json', 'LICENSE')) | ForEach-Object { Join-Path $stage $_ }
Compress-Archive -LiteralPath $entries -DestinationPath $archive -Force
Write-Output $archive
