<#
.SYNOPSIS
    MySQL 全量备份脚本
.DESCRIPTION
    特点：
    - 使用 --single-transaction，对 InnoDB 生成一致性快照且不锁表，业务可继续读写
    - 使用 --result-file 由 mysqldump 自己写文件，保证输出为 UTF-8
      （若用 PowerShell 的 > 重定向，会写成 UTF-16，恢复时报错）
    - 密码通过 MYSQL_PWD 环境变量传递，不出现在命令行与进程列表
    - 自动清理超过保留天数的旧备份
    - 备份后校验文件内是否包含全部业务表，避免"空备份"被当成成功
.PARAMETER KeepDays
    保留天数，默认 7
.PARAMETER LoginPath
    使用 mysql_config_editor 保存的加密凭证名，默认读环境变量 MYSQL_LOGIN_PATH；
    两者都没有时按 f2app → f2root 顺序自动探测（适合定时任务，无需存明文密码）
.EXAMPLE
    # 推荐：先建加密凭证，之后免密运行（定时任务用这种方式）
    #   mysql_config_editor set --login-path=f2app --host=127.0.0.1 --user=recruit_app --password
    .\scripts\backup_mysql.ps1
.EXAMPLE
    $env:MYSQL_APP_PASSWORD = "你的应用账号密码"
    .\scripts\backup_mysql.ps1 -KeepDays 30
#>
param(
    [int]$KeepDays = 7,
    [string]$LoginPath = $env:MYSQL_LOGIN_PATH
)

$ErrorActionPreference = "Stop"

# ---------- 1. 环境检查 ----------
$dumpCmd = Get-Command mysqldump -ErrorAction SilentlyContinue
if (-not $dumpCmd) {
    throw "未找到 mysqldump，请确认 MySQL 的 bin 目录已加入 PATH"
}
$dumpExe = $dumpCmd.Source

$dbName = if ($env:MYSQL_DATABASE) { $env:MYSQL_DATABASE } else { "recruitment" }
$dbUser = if ($env:MYSQL_APP_USER) { $env:MYSQL_APP_USER } else { "recruit_app" }
$dbHost = if ($env:MYSQL_HOST) { $env:MYSQL_HOST } else { "127.0.0.1" }

# ---------- 凭证选择：优先加密 login-path，其次环境变量密码 ----------
# 定时任务场景没有交互式终端，用 login-path 可以避免把密码写进任何文件

function Test-LoginPath {
    <#
        判断某个 login-path 是否真的存在
        注意：mysql_config_editor print 一个不存在的 login-path 时退出码仍为 0、
              只是输出为空，所以不能只看 $LASTEXITCODE，必须校验输出里有 [名称]
    #>
    param([string]$Name)

    if (-not $Name) { return $false }
    if (-not (Get-Command mysql_config_editor -ErrorAction SilentlyContinue)) { return $false }

    $output = & mysql_config_editor print "--login-path=$Name" 2>&1 | Out-String
    return (($LASTEXITCODE -eq 0) -and ($output -match ("\[" + [regex]::Escape($Name) + "\]")))
}

# 收集候选 login-path
# 显式指定（参数或 MYSQL_LOGIN_PATH）时只用它；自动探测时按「最小权限优先」排序：
#   f2app  —— 应用账号 recruit_app（推荐，只备份业务库）
#   f2root —— 管理员账号（已加密保存），作为兜底：某个凭证密码失效时不至于让备份中断
$loginPathCandidates = @()
if ($LoginPath) {
    $loginPathCandidates = @($LoginPath)
} elseif (-not $env:MYSQL_APP_PASSWORD) {
    foreach ($candidate in @("f2app", "f2root")) {
        if (Test-LoginPath $candidate) { $loginPathCandidates += $candidate }
    }
}

# 组装待尝试的凭证方案：每个方案 = 一组 mysqldump 连接参数 + 展示名 + 是否用环境变量密码
$credPlans = @()
foreach ($candidate in $loginPathCandidates) {
    $credPlans += [pscustomobject]@{
        Args   = @("--login-path=$candidate")
        Label  = "login-path ($candidate)"
        UsePwd = $false
    }
}
if ($env:MYSQL_APP_PASSWORD) {
    $credPlans += [pscustomobject]@{
        Args   = @("--host=$dbHost", "--user=$dbUser")
        Label  = "密码 ($dbUser@$dbHost)"
        UsePwd = $true
    }
}

if ($credPlans.Count -eq 0) {
    throw @"
未找到可用的 MySQL 凭证。任选一种方式：
  1)（推荐）建加密凭证，之后免密运行：
       mysql_config_editor set --login-path=f2app --host=127.0.0.1 --user=recruit_app --password
  2) 设置环境变量：`$env:MYSQL_APP_PASSWORD = "应用账号密码"
"@
}

# ---------- 2. 准备输出路径 ----------
$backupDir = Join-Path (Split-Path -Parent $PSScriptRoot) "backups"
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupFile = Join-Path $backupDir "${dbName}_${stamp}.sql"

# ---------- 3. 执行备份 ----------
Write-Output "开始备份：$dbName @ $dbHost -> $backupFile"
$startedAt = Get-Date

$exitCode = 1
$credMode = ""
$lastError = ""

# 依次尝试各凭证方案：前一个认证/连接失败时自动换下一个，
# 保证定时任务不会因为某个凭证密码过期就彻底不备份
foreach ($plan in $credPlans) {
    Write-Output ("凭证方式：" + $plan.Label)

    # 清掉上一次尝试可能留下的半截文件，避免用旧文件冒充本次结果
    if (Test-Path $backupFile) { Remove-Item $backupFile -Force }

    # 密码模式通过 MYSQL_PWD 环境变量传递，不出现在命令行与进程列表
    if ($plan.UsePwd) { $env:MYSQL_PWD = $env:MYSQL_APP_PASSWORD }

    $planArgs = $plan.Args
    # mysqldump 失败时会往 stderr 写内容，而脚本设置了 $ErrorActionPreference="Stop"，
    # PowerShell 会把 stderr 当成终止性错误直接退出（定时任务里没有控制台更明显），
    # 导致「自动换下一个凭证」根本走不到。所以调用期间临时改为 Continue，
    # 自己用退出码判断成功与否，并把 stderr 收进变量用于打印原因。
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $dumpOutput = @()
    try {
        # 注意一：@planArgs 必须放在最前面。
        # mysqldump 只在参数序列开头预扫描 --login-path，若写在其他选项之后，
        # 会报 "unknown variable 'login-path=xxx'"（退出码 7），看起来像选项不支持。
        # 注意二：--result-file 让 mysqldump 直接写文件，保持 UTF-8 编码
        # 注意三：--no-tablespaces 否则 dump 表空间需要 PROCESS 权限，
        #         应用账号没有（最小权限），会输出 Access denied 报错，容易被误判成备份失败
        $dumpOutput = & $dumpExe `
            @planArgs `
            --single-transaction `
            --quick `
            --routines `
            --triggers `
            --no-tablespaces `
            --default-character-set=utf8mb4 `
            --result-file=$backupFile `
            $dbName 2>&1 | ForEach-Object { "$_" }

        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
        if ($plan.UsePwd) {
            Remove-Item Env:\MYSQL_PWD -ErrorAction SilentlyContinue
        }
    }

    if ($exitCode -eq 0) {
        $credMode = $plan.Label
        break
    }

    $reason = ($dumpOutput | Select-Object -Last 1)
    $lastError = "mysqldump 退出码 $exitCode（凭证：" + $plan.Label + "）" + $reason
    Write-Output ("  该凭证不可用，尝试下一个 —— " + $lastError)
}

if ($exitCode -ne 0) {
    # 失败可能留下 0 字节的残缺文件，删除，避免被误当成有效备份
    if (Test-Path $backupFile) { Remove-Item $backupFile -Force -ErrorAction SilentlyContinue }
    throw "所有凭证均不可用：$lastError"
}

Write-Output ("实际使用凭证：" + $credMode)

# ---------- 4. 校验备份完整性 ----------
if (-not (Test-Path $backupFile)) {
    throw "备份文件未生成：$backupFile"
}

$fileInfo = Get-Item $backupFile
if ($fileInfo.Length -lt 1024) {
    throw "备份文件异常偏小（$($fileInfo.Length) 字节），可能备份失败"
}

# 业务表清单：缺任何一张都说明备份不完整
$expectedTables = @(
    "alembic_version", "users", "jobs", "candidates",
    "screening_results", "operation_logs", "ai_run_logs"
)
$content = Get-Content $backupFile -Raw -Encoding UTF8
$missing = @()
foreach ($t in $expectedTables) {
    if ($content -notmatch "CREATE TABLE ``$t``") {
        $missing += $t
    }
}
if ($missing.Count -gt 0) {
    throw "备份缺少表：$($missing -join ', ')"
}

$insertCount = ([regex]::Matches($content, "INSERT INTO")).Count
$elapsed = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 2)

Write-Output ""
Write-Output "备份成功"
Write-Output ("  文件      : " + $fileInfo.FullName)
Write-Output ("  大小      : " + [math]::Round($fileInfo.Length / 1KB, 1) + " KB")
Write-Output ("  耗时      : " + $elapsed + " 秒")
Write-Output ("  表数量    : " + $expectedTables.Count + " 张（已校验）")
Write-Output ("  INSERT 数 : " + $insertCount)

# ---------- 5. 清理过期备份 ----------
$expireBefore = (Get-Date).AddDays(-$KeepDays)
$oldFiles = @(Get-ChildItem -Path $backupDir -Filter "*.sql" |
    Where-Object { $_.LastWriteTime -lt $expireBefore })

if ($oldFiles.Count -gt 0) {
    $oldFiles | Remove-Item -Force
    Write-Output ("  已清理    : " + $oldFiles.Count + " 个超过 " + $KeepDays + " 天的备份")
} else {
    Write-Output ("  已清理    : 无（保留 " + $KeepDays + " 天）")
}