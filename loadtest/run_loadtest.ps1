# ============================================================
#  压测入口（E3）
#
#  前置：压测实例已启动
#    docker compose -f docker-compose.yml -f loadtest/docker-compose.loadtest.yml up -d api-lt
#
#  用法：
#    .\loadtest\run_loadtest.ps1 -Users 20 -SpawnRate 5 -Duration 45s
#    .\loadtest\run_loadtest.ps1 -Users 50 -SpawnRate 10 -Duration 60s
#    .\loadtest\run_loadtest.ps1 -Users 100 -SpawnRate 20 -Duration 60s
# ============================================================
param(
    [int]$Users = 50,
    [int]$SpawnRate = 10,
    [string]$Duration = "60s",
    [string]$Target = "http://127.0.0.1:18000",
    [long]$UserId = 1
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot "backend\venv\Scripts\python.exe"
$locust = Join-Path $projectRoot "backend\venv\Scripts\locust.exe"

# 令牌只放在当前进程环境变量里，不出现在命令行与日志中
$env:LOADTEST_TOKEN = (& $python (Join-Path $PSScriptRoot "mint_token.py") $UserId).Trim()
if (-not $env:LOADTEST_TOKEN) { throw "压测令牌生成失败" }

Write-Output ("开始压测：{0} 并发，每秒起 {1} 个，持续 {2} → {3}" -f $Users, $SpawnRate, $Duration, $Target)

# locust 会往 stderr 打 DeprecationWarning，在 $ErrorActionPreference="Stop" 下
# PowerShell 会把 stderr 当成终止性错误直接中断脚本，因此调用期间改为 Continue，
# 自行用退出码判断结果。
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & $locust -f (Join-Path $PSScriptRoot "locustfile.py") `
        --headless --host $Target -u $Users -r $SpawnRate -t $Duration --only-summary 2>&1 |
        ForEach-Object { Write-Output "$_" }
    $exitCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap
}

Write-Output ("locust 退出码：{0}" -f $exitCode)