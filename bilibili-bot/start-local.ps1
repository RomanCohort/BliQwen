[CmdletBinding()]
param(
    [switch]$Bot,
    [string]$HostAddress = $env:PANEL_HOST,
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
chcp.com 65001 | Out-Null

$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $repo
$python = Join-Path $repo '.venv\Scripts\python.exe'
$runner = Join-Path $repo '_local_runtime.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "未找到本地虚拟环境：$python；请先在仓库目录创建 .venv 并安装 Requirements.txt。"
}

$role = if ($Bot) { 'bot' } else { 'panel' }
if (-not $HostAddress) { $HostAddress = if ($env:PANEL_HOST) { $env:PANEL_HOST } else { '127.0.0.1' } }
if ($Port -le 0) { $Port = if ($env:PANEL_PORT) { [int]$env:PANEL_PORT } else { 5000 } }
if ($Port -lt 1 -or $Port -gt 65535) { throw '端口必须在 1-65535 之间。' }

$env:PANEL_HOST = $HostAddress
$env:PANEL_PORT = "$Port"
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8:replace'
$tempPath = Join-Path $repo '.venv\tmp'
$cachePath = Join-Path $repo '.venv\cache'
New-Item -ItemType Directory -Force -Path $tempPath, $cachePath, (Join-Path $repo 'data\logs'), (Join-Path $repo 'data\run'), (Join-Path $repo 'data\images') | Out-Null
$env:TEMP = $tempPath
$env:TMP = $tempPath
$env:PIP_CACHE_DIR = $cachePath

$state = & $python $runner 'preflight' $(if ($Bot) { '--bot' })
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$command = if ($Bot) { @('ai.py') } else { @('local-chat.py', '--host', $HostAddress, '--port', "$Port") }
# Build the ArgumentList literal OUTSIDE the interpolated string. A -join
# inside @(...) here becomes an extra array element and breaks the child
# PowerShell parser ("unexpected token '--host'").
$argText = ($command | ForEach-Object { "'" + $_.Replace("'","''") + "'" }) -join ', '
$stdout = Join-Path $repo "data\logs\$role.out.log"
$stderr = Join-Path $repo "data\logs\$role.err.log"
$launcher = @(
    "Set-Location -LiteralPath '$($repo.Replace("'","''"))'",
    "`$env:PYTHONUTF8 = '1'",
    "`$env:PYTHONIOENCODING = 'utf-8:replace'",
    # 不加这个，重定向到文件时 print 会整块缓冲，data\logs\*.out.log 长时间是空的，看不到运行状态。
    "`$env:PYTHONUNBUFFERED = '1'",
    "`$env:PANEL_HOST = '$($HostAddress.Replace("'","''"))'",
    "`$env:PANEL_PORT = '$Port'",
    "`$env:TEMP = '$($tempPath.Replace("'","''"))'",
    "`$env:TMP = `$env:TEMP",
    "`$p = Start-Process -FilePath '$($python.Replace("'","''"))' -ArgumentList @($argText) -WorkingDirectory '$($repo.Replace("'","''"))' -WindowStyle Hidden -PassThru -RedirectStandardOutput '$($stdout.Replace("'","''"))' -RedirectStandardError '$($stderr.Replace("'","''"))'",
    "& '$($python.Replace("'","''"))' '$($runner.Replace("'","''"))' 'record' $(if ($Bot) {'--bot'}) `$p.Id '$HostAddress' $Port | Out-Null"
) -join "; "

$encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($launcher))
$spawnOut = Join-Path $repo "data\logs\$role.spawn.out.log"
$spawnErr = Join-Path $repo "data\logs\$role.spawn.err.log"
# Do NOT use -Wait here: the launcher starts a long-lived panel that inherits
# the child's redirected handles, so -Wait would block on the whole process
# tree forever. Fire it detached and poll for the ownership state instead.
$spawn = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-NonInteractive','-WindowStyle','Hidden','-EncodedCommand',$encoded) -WindowStyle Hidden -PassThru -RedirectStandardOutput $spawnOut -RedirectStandardError $spawnErr
$statePath = Join-Path $repo "data\run\$role.json"
$deadline = (Get-Date).AddSeconds(20)
while (-not (Test-Path -LiteralPath $statePath -PathType Leaf) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 250
}
if (-not (Test-Path -LiteralPath $statePath -PathType Leaf)) {
    Write-Error "未写入 $role 所有权状态；启动未确认。详见 data\logs\$role.spawn.err.log"
    exit 1
}

if ($Bot) {
    Write-Output 'Bot 进程已请求启动（仅在显式使用 -Bot 时）。'
} else {
    Write-Output "面板已启动： http://${HostAddress}:${Port}/"
}
Write-Output "日志： data\logs\$role.out.log / data\logs\$role.err.log"
Write-Output "状态： powershell -ExecutionPolicy Bypass -File .\status-local.ps1"
Write-Output "停止： powershell -ExecutionPolicy Bypass -File .\stop-local.ps1"
