<#
.SYNOPSIS
    MySQL 备份恢复脚本（含恢复演练）
.DESCRIPTION
    用途：
    1. 真实灾难恢复：把备份导入目标库；
    2. 恢复演练：导入到临时库（如 recruitment_verify），与源库对比行数，
       确认备份真的可用 —— 不演练的备份等于没有备份。

    为什么需要 root：
    mysqldump 生成的脚本含 DROP TABLE IF EXISTS，
    应用账号没有 DROP 权限（最小权限原则），因此恢复必须用高权限账号。
    凭证通过环境变量传递，不出现在命令行。

.PARAMETER BackupFile
    备份文件路径（backups/xxx.sql）
.PARAMETER TargetDatabase
    恢复到哪个库；给临时库名即为演练，不给则恢复到默认的 recruitment（危险）
.PARAMETER SourceDatabase
    对比行数时的源库名，默认 recruitment
.EXAMPLE
    # 演练：恢复到临时库并对比行数（推荐先做这一步）
    $env:MYSQL_ROOT_PASSWORD = "你的root密码"
    .\scripts\restore_mysql.ps1 -BackupFile .\backups\recruitment_20261227_190000.sql -TargetDatabase recruitment_verify
.EXAMPLE
    # 真实恢复：覆盖现有库（务必先确认）
    .\scripts\restore_mysql.ps1 -BackupFile .\backups\xxx.sql -TargetDatabase recruitment -Confirm
#>
param(
    [Parameter(Mandatory = $true)][string]$BackupFile,
    [string]$TargetDatabase = "recruitment_verify",
    [string]$SourceDatabase = "recruitment",
    [switch]$Confirm
)

$ErrorActionPreference = "Stop"

# ---------- 1. 前置检查 ----------
$mysqlCmd = Get-Command mysql -ErrorAction SilentlyContinue
if (-not $mysqlCmd) { throw "未找到 mysql 客户端，请确认 MySQL bin 目录已加入 PATH" }
$mysqlExe = $mysqlCmd.Source

if (-not (Test-Path $BackupFile)) { throw "备份文件不存在：$BackupFile" }
$backupFull = (Resolve-Path $BackupFile).Path
$fileSize = [math]::Round((Get-Item $backupFull).Length / 1KB, 1)
if ((Get-Item $backupFull).Length -lt 1024) { throw "备份文件异常偏小，拒绝恢复" }

$restoreUser = if ($env:MYSQL_RESTORE_USER) { $env:MYSQL_RESTORE_USER } else { "root" }
$restorePwd = if ($env:MYSQL_RESTORE_PASSWORD) { $env:MYSQL_RESTORE_PASSWORD } else { $env:MYSQL_ROOT_PASSWORD }
$dbHost = if ($env:MYSQL_HOST) { $env:MYSQL_HOST } else { "127.0.0.1" }

# 两种凭证方式，优先用加密 login-path（密码不经过命令行与环境变量）：
#   方式一：mysql_config_editor set --login-path=f2root --host=127.0.0.1 --user=root --password
#           $env:MYSQL_LOGIN_PATH = "f2root"
#   方式二：$env:MYSQL_ROOT_PASSWORD = "密码"
$loginPath = $env:MYSQL_LOGIN_PATH
if ($loginPath) {
    $connArgs = @("--login-path=$loginPath")
    Write-Output ("凭证方式 : login-path (" + $loginPath + ")")
} else {
    if (-not $restorePwd) {
        throw "请设置 MYSQL_LOGIN_PATH（推荐）或 MYSQL_RESTORE_PASSWORD / MYSQL_ROOT_PASSWORD"
    }
    $connArgs = @("--host=$dbHost", "--user=$restoreUser")
    Write-Output ("凭证方式 : 密码（" + $restoreUser + "@" + $dbHost + "）")
}

# 真实恢复（目标库 = 源库）必须显式确认，防止误操作清空生产数据
if ($TargetDatabase -eq $SourceDatabase -and -not $Confirm) {
    throw "目标库与源库相同（$TargetDatabase），这会覆盖现有数据。确认无误请加 -Confirm 参数"
}

Write-Output "恢复配置"
Write-Output ("  备份文件 : " + $backupFull + " (" + $fileSize + " KB)")
Write-Output ("  源库     : " + $SourceDatabase)
Write-Output ("  目标库   : " + $TargetDatabase)
Write-Output ""

# source 命令要求正斜杠路径
$sourcePath = $backupFull.Replace("\", "/")
if (-not $loginPath) { $env:MYSQL_PWD = $restorePwd }

try {
    # ---------- 2. 建目标库（utf8mb4）----------
    & $mysqlExe @connArgs --default-character-set=utf8mb4 `
        --execute="CREATE DATABASE IF NOT EXISTS ``$TargetDatabase`` DEFAULT CHARACTER SET utf8mb4 DEFAULT COLLATE utf8mb4_unicode_ci;"
    if ($LASTEXITCODE -ne 0) { throw "创建目标库失败" }
    Write-Output "[1/3] 目标库已就绪"

    # ---------- 3. 导入 ----------
    $startedAt = Get-Date
    # 用 mysql 的 source 命令读取文件：保持 UTF-8 字节流，
    # 若用 Get-Content 管道会破坏编码
    & $mysqlExe @connArgs --default-character-set=utf8mb4 `
        --database=$TargetDatabase `
        --execute="source $sourcePath"
    if ($LASTEXITCODE -ne 0) { throw "导入失败，退出码 $LASTEXITCODE" }
    $elapsed = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 2)
    Write-Output ("[2/3] 导入完成，耗时 " + $elapsed + " 秒")

    # ---------- 4. 逐表对比行数 ----------
    Write-Output "[3/3] 行数对比"
    $tables = @("users", "jobs", "candidates", "screening_results", "operation_logs", "ai_run_logs")
    $mismatch = 0

    function Get-RowCount($database, $table) {
        $out = & $mysqlExe @connArgs --batch --skip-column-names `
            --execute="SELECT COUNT(*) FROM ``$database``.``$table``;" 2>$null
        if ($LASTEXITCODE -ne 0) { return -1 }
        return [int]$out
    }

    foreach ($t in $tables) {
        $srcCount = Get-RowCount $SourceDatabase $t
        $dstCount = Get-RowCount $TargetDatabase $t
        $flag = if ($srcCount -eq $dstCount) { "OK" } else { $mismatch++; "DIFF" }
        Write-Output ("      {0,-20} 源={1,-6} 恢复后={2,-6} {3}" -f $t, $srcCount, $dstCount, $flag)
    }
} finally {
    Remove-Item Env:\MYSQL_PWD -ErrorAction SilentlyContinue
}

Write-Output ""
if ($mismatch -eq 0) {
    Write-Output "恢复演练通过：所有表行数与源库一致，备份可用"
    Write-Output ("提示：确认无误后可删除临时库 " + $TargetDatabase)
} else {
    Write-Output ("恢复演练存在差异：" + $mismatch + " 张表行数不一致，请检查备份完整性")
    exit 1
}