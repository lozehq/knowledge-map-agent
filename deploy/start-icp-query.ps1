# 启动本地 HG-ha/ICP_Query 服务 (源码部署, 不依赖 Docker)
#
# 用途: 给 ENScan_GO miit plugin 提供 ICP 备案查询能力, 解决死循环问题.
# 监听: 0.0.0.0:16181
# 配置: tools/enscan/config.yaml 的 app.miit_api 应指向 http://127.0.0.1:16181
#
# 用法:
#   .\deploy\start-icp-query.ps1                # 前台运行 (开发用)
#   Start-Process -NoNewWindow -FilePath powershell -ArgumentList '-File', '.\deploy\start-icp-query.ps1'  # 后台

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$icpDir = Join-Path $repo 'tools\icp_query'
$venvPython = Join-Path $icpDir '.venv\Scripts\python.exe'

# 检查 venv 是否存在
if (-not (Test-Path $venvPython)) {
    Write-Host "❌ venv 不存在: $venvPython" -ForegroundColor Red
    Write-Host "请先运行:" -ForegroundColor Yellow
    Write-Host "  cd $icpDir" -ForegroundColor Yellow
    Write-Host "  uv venv --python 3.11 .venv" -ForegroundColor Yellow
    Write-Host "  uv pip install -r requirements.txt" -ForegroundColor Yellow
    exit 1
}

# 检查端口是否被占用
$existing = Get-NetTCPConnection -LocalPort 16181 -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "⚠️ 16181 端口已被 PID $($existing[0].OwningProcess) 占用, 退出" -ForegroundColor Yellow
    Write-Host "如需重启: Stop-Process -Id $($existing[0].OwningProcess) -Force" -ForegroundColor Yellow
    exit 0
}

Write-Host "🚀 启动 ICP_Query 服务..." -ForegroundColor Cyan
Write-Host "   工作目录: $icpDir"
Write-Host "   Python:   $venvPython"
Write-Host "   监听:     http://127.0.0.1:16181"
Write-Host ""

Push-Location $icpDir
try {
    & $venvPython icpApi.py
} finally {
    Pop-Location
}
