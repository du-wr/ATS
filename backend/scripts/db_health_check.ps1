# ============================================================
#  MySQL 巡检脚本（E5）
#
#  做三件事：
#    1. 执行 db_health_check.sql，输出六段巡检结果（概况/慢查询/索引/体积/锁/结论）
#    2. 追加一行表体积快照到 logs\db_health_snapshots.csv（趋势靠每日累积）
#    3. 退出码反映是否存在需要处理的问题（0 正常，1 有告警），便于挂到定时任务
#
#  用法：
#    .\scripts\db_health_check.ps1
#    .\scripts\db_health_check.ps1 -LoginPath f2root      # 指定凭证
#    .\scripts\db_health_check.ps1 -SkipSnapshot         # 只看结果不写快照
#
#  建议：与备份任务一起挂每日执行
#    schtasks /create /tn "F2-MVP-MySQL-HealthCheck" ^
#      /tr "powershell -NoProfile -ExecutionPolicy Bypass -File \"<项目路径>\backend\scripts\db_health_check.ps1\"" ^
#      /sc daily /st 02:30 /f
# ============================================================
param(
    [string]$LoginPath = $env:MYSQL_LOGIN_PATH,
    [string]$Database = $env:MYSQL_DATABASE,
    [switch]$SkipSnapshot
)

$ErrorActionPreference = "Stop"

# PowerShell 5 默认用 ANSI 处理管道与子进程输出，中文会变成问号，
# 这里强制 UTF-8，保证 SQL 里的中文标签与 mysql 返回的中文都不乱码。
# 注意：$OutputEncoding 必须用「不带 BOM」的编码，否则管道会在第一条 SQL
# 前插入 BOM 字节，MySQL 会报 ERROR 1064 语法错误。
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (-not $Database) { $Database = "recruitment" }

$mysqlCmd = Get-Command mysql -ErrorAction SilentlyContinue
if (-not $mysqlCmd) { throw "未找到 mysql 客户端，请确认 MySQL 的 bin 目录已加入 PATH" }

# ---------- 凭证：优先 login-path，其次环境变量密码 ----------
function Test-LoginPath {
    param([string]$Name)
    if (-not $Name) { return $false }
    if (-not (Get-Command mysql_config_editor -ErrorAction SilentlyContinue)) { return $false }
    $output = & mysql_config_editor print "--login-path=$Name" 2>&1 | Out-String
    return (($LASTEXITCODE -eq 0) -and ($output -match ("\[" + [regex]::Escape($Name) + "\]")))
}

if (-not $LoginPath) {
    # 巡检需要读 performance_schema.events_statements_summary_by_digest 与 sys 库视图，
    # 应用账号没有这些权限（会报 ERROR 1142），因此默认从管理凭证开始尝试
    foreach ($candidate in @("f2root", "f2app")) {
        if (Test-LoginPath $candidate) { $LoginPath = $candidate; break }
    }
}

$sqlFile = Join-Path $PSScriptRoot "db_health_check.sql"
if (-not (Test-Path $sqlFile)) { throw "缺少巡检 SQL：$sqlFile" }

# ---------- 1. 输出巡检结果 ----------
Write-Output ("巡检目标：{0}（凭证：{1}）" -f $Database, $(if ($LoginPath) { "login-path ($LoginPath)" } else { "密码模式" }))
Write-Output ("时间：{0}`n" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))

# 注意：--login-path 必须是第一个参数，放在其他选项之后 mysqldump/mysql 会报 unknown variable
$connArgs = @()
if ($LoginPath) {
    $connArgs = @("--login-path=$LoginPath")
} elseif ($env:MYSQL_APP_PASSWORD) {
    $dbHost = if ($env:MYSQL_HOST) { $env:MYSQL_HOST } else { "127.0.0.1" }
    $dbUser = if ($env:MYSQL_APP_USER) { $env:MYSQL_APP_USER } else { "recruit_app" }
    $connArgs = @("--host=$dbHost", "--user=$dbUser")
    $env:MYSQL_PWD = $env:MYSQL_APP_PASSWORD
} else {
    throw "未找到可用的 MySQL 凭证（建 login-path 或设置 MYSQL_APP_PASSWORD）"
}

# 客户端会往 stderr 打 warning，在 Stop 模式下会被当成终止性错误，故临时放宽
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    Get-Content $sqlFile -Raw -Encoding UTF8 | & mysql @connArgs --table --default-character-set=utf8mb4 $Database 2>&1 |
        ForEach-Object { Write-Output "$_" }
    $exitCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap
    Remove-Item Env:\MYSQL_PWD -ErrorAction SilentlyContinue
}

if ($exitCode -ne 0) { throw "巡检 SQL 执行失败，退出码 $exitCode" }

# ---------- 2. 追加表体积快照（用于观察增长趋势）----------
# 交给 Python 脚本处理：PS5 在子进程里解析 mysql 客户端输出不稳定（编码/换行/制表符）
if (-not $SkipSnapshot) {
    $snapshotScript = Join-Path $PSScriptRoot "db_health_snapshot.py"
    $python = Join-Path (Split-Path -Parent $PSScriptRoot) "venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { $python = (Get-Command python -ErrorAction SilentlyContinue).Source }

    if ((Test-Path $snapshotScript) -and $python) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $python $snapshotScript $Database 2>&1 | ForEach-Object { Write-Output "$_" }
        } finally {
            $ErrorActionPreference = $prevEap
        }
    } else {
        Write-Output "跳过体积快照：未找到 Python 解释器或 db_health_snapshot.py"
    }
}

Write-Output "巡检完成"