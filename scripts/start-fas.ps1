[CmdletBinding()]
param(
    [ValidateSet('mock', 'live')]
    [string]$Mode,
    [int]$Port = 8000,
    [switch]$NoBrowser,
    [switch]$Reinstall
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root

function Write-Step([string]$Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Fail([string]$Message) {
    Write-Host "错误：$Message" -ForegroundColor Red
    exit 1
}

$venvDir = Join-Path $root '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Step '未找到 .venv，正在创建虚拟环境...'
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        & $pyLauncher.Source -3 -m venv $venvDir
    } elseif ($pythonCommand) {
        & $pythonCommand.Source -m venv $venvDir
    } else {
        Fail '未找到 Python。请先安装 Python 3.11 或更高版本，并在安装时勾选 Add Python to PATH。'
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        Fail '创建 .venv 失败。请确认 Python 安装完整，或手动执行：python -m venv .venv'
    }
}

$depsOk = $false
if (-not $Reinstall) {
    & $venvPython -c "import fastapi, uvicorn, openai" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $depsOk = $true }
}
if (-not $depsOk) {
    Write-Step '正在安装 Python 依赖（首次启动需要联网）...'
    & $venvPython -m pip install -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) {
        Fail '依赖安装失败。请检查网络，或手动执行：.venv\Scripts\python.exe -m pip install -r requirements.txt'
    }
}

$envFile = Join-Path $root '.env'
$envExample = Join-Path $root '.env.example'
if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath $envExample -Destination $envFile
    Write-Host '未找到 .env，已从 .env.example 创建（默认 Mock 模式）。' -ForegroundColor Yellow
    Write-Host '如需真实 AI：请编辑 .env，设置 FAS_AI_MODE=live 与 FAS_AI_API_KEY=<你的 DeepSeek API key>，然后重新运行本脚本。' -ForegroundColor Yellow
}
if ($Mode) {
    $env:FAS_AI_MODE = $Mode
    Write-Step "本次启动使用 FAS_AI_MODE=$Mode（环境变量优先于 .env）。"
}

$configInfo = & $venvPython -c "from backend.ai.config import get_config; c = get_config(); print(c.mode + '|' + (c.fallback_reason or ''))" 2>$null
if ($LASTEXITCODE -ne 0 -or -not $configInfo) {
    Fail '读取 AI 配置失败，请检查 backend/ai/config.py 与 .env。'
}
$parts = (($configInfo | Select-Object -First 1) -split '\|', 2)
$effectiveMode = $parts[0]
$fallbackReason = ''
if ($parts.Length -gt 1) { $fallbackReason = $parts[1] }

$url = "http://127.0.0.1:$Port"
$missionUrl = "$url/mission"
if ($effectiveMode -eq 'live') {
    Write-Host 'AI 模式：live（DeepSeek 真实 Agent）' -ForegroundColor Green
} else {
    Write-Host 'AI 模式：mock（确定性 Mock）' -ForegroundColor Yellow
    if ($fallbackReason) { Write-Host "回退原因：$fallbackReason" -ForegroundColor Yellow }
    Write-Host '可在 AI Mission 控制台点击“启动真实 AI 模式”；前提是后端已配置有效的 FAS_AI_API_KEY。' -ForegroundColor DarkGray
}

$health = $null
$aiStatusOk = $false
try {
    $health = Invoke-WebRequest -Uri "$url/health" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
    if ($health.StatusCode -eq 200) {
        $aiStatus = Invoke-WebRequest -Uri "$url/api/ai/status" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($aiStatus.StatusCode -eq 200 -and $aiStatus.Content -match '"mode"') { $aiStatusOk = $true }
    }
} catch { }
if ($aiStatusOk) {
    Write-Host "已有 FAS 服务运行在 $url，无需重复启动。" -ForegroundColor Green
    if (-not $NoBrowser) { Start-Process $missionUrl }
    exit 0
}
if ($health -and $health.StatusCode -eq 200) {
    Fail "端口 $Port 已被其他服务占用（有 /health 响应，但不是当前版本的 FAS）。请换端口，例如 -Port 8010，或先关闭占用该端口的程序。"
}

Write-Host ''
Write-Host "首页：      $url"
Write-Host "AI Mission：$missionUrl"
Write-Host '按 Ctrl+C 可停止服务。'
Write-Host ''

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($healthUrl, $targetUrl)
        for ($i = 0; $i -lt 40; $i++) {
            try {
                $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 2
                if ($response.StatusCode -eq 200) { Start-Process $targetUrl; return }
            } catch { }
            Start-Sleep -Milliseconds 500
        }
    } -ArgumentList "$url/health", $missionUrl | Out-Null
}

& $venvPython -m uvicorn backend.main:app --host 127.0.0.1 --port $Port
exit $LASTEXITCODE
