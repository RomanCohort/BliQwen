[CmdletBinding()]
param([switch]$Bot)

$ErrorActionPreference = 'Stop'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
chcp.com 65001 | Out-Null

$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $repo '.venv\Scripts\python.exe'
$runner = Join-Path $repo '_local_runtime.py'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8:replace'
$env:TEMP = Join-Path $repo '.venv\tmp'
$env:TMP = $env:TEMP
$role = if ($Bot) { 'bot' } else { 'panel' }
$state = & $python $runner 'status' $(if ($Bot) { '--bot' }) | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($state.running -eq $false -or -not $state.pid) {
    Write-Output "$role 未运行"
} else {
    $url = if ($state.host -and $state.port) { " http://$($state.host):$($state.port)/" } else { '' }
    Write-Output "$role 正在运行 (PID $($state.pid))$url"
    Write-Output "日志： data\logs\$role.out.log / data\logs\$role.err.log"
}
