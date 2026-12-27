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
$result = & $python $runner 'stop' $(if ($Bot) { '--bot' })
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Output "$role : $result"
