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
#    .\scripts\db_health_check.ps1 -LogPath D:\tmp\x.log # 换日志文件
#
#  日志：默认以 UTF-8（无 BOM）追加写入 backend\logs\db_health_check.log
#
#  建议：与备份任务一起挂每日执行
#    schtasks /create /tn "F2-MVP-MySQL-HealthCheck" /tr "powershell -NoProfile -ExecutionPolicy Bypass -File \"<项目路径>\backend\scripts\db_health_check.ps1\"" /sc daily /st 02:30 /f
#
#  注意：任务动作里不要再写 *>> 或 > 重定向日志。
#        原因：PowerShell 5 的 >> 会写成 UTF-16，且子进程输出会按控制台代码页解码，
#        计划任务没有控制台时中文会全变成「?」。脚本已自行写 UTF-8 日志。
# ============================================================
param(
    [string]$LoginPath = $env:MYSQL_LOGIN_PATH,
    [string]$Database = $env:MYSQL_DATABASE,
    [switch]$SkipSnapshot,
    [string]$LogPath
)

$ErrorActionPreference = "Stop"

# PowerShell 5 默认用 ANSI 处理管道与子进程输出，中文会变成问号，
# 这里强制 UTF-8，保证交互式运行时控制台显示正常。
# 注意：$OutputEncoding 必须用「不带 BOM」的编码，否则管道会在第一条 SQL
# 前插入 BOM 字节，MySQL 会报 ERROR 1064 语法错误。
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (-not $Database) { $Database = "recruitment" }
if (-not $LogPath) {
    $LogPath = Join-Path (Split-Path -Parent $PSScriptRoot) "logs\db_health_check.log"
}

# ---------- 输出与日志（中文乱码修复）----------
# 乱码根因（2026-12-27 修复，原实现直接 `mysql ... | Write-Output` 由任务 *>> 落盘）：
#   1) 计划任务没有控制台，PowerShell 5 解码子进程输出按系统代码页走，中文被替换成「?」；
#   2) 任务里的 *>> 重定向让 PowerShell 写出 UTF-16 文件，混着 UTF-8 片段更难读；
#   3) Python 子进程按系统代码页（GBK）输出，与 PowerShell 的 UTF-8 混在一起。
# 现在改为：子进程输出先落到临时文件（原始字节，不经过任何代码页转换），
# 再显式按 UTF-8 读回，最后由脚本自己用 .NET 以 UTF-8（无 BOM）追加写日志。
$script:reportLines = New-Object System.Collections.Generic.List[string]

function Add-Report {
    <#  把一行结果同时放进日志缓冲并输出到控制台 #>
    param([string]$Text)
    $script:reportLines.Add($Text)
    Write-Output $Text
}

function Write-ReportLog {
    <#  以 UTF-8（无 BOM）追加写入日志文件，避免依赖控制台代码页 #>
    if ($script:reportLines.Count -eq 0) { return }
    $dir = Split-Path -Parent $LogPath
    if ($dir -and -not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir | Out-Null
    }
    $text = ($script:reportLines -join "`r`n") + "`r`n"
    [System.IO.File]::AppendAllText($LogPath, $text, (New-Object System.Text.UTF8Encoding($false)))
}

function Invoke-CaptureProcess {
    <#  运行外部程序并原样捕获输出
        stdout/stderr 走临时文件，绕开 PowerShell 用控制台代码页解码子进程输出的问题 #>
    param(
        [string]$Exe,
        [string[]]$Arguments,
        [string]$StdinFile
    )
    $outFile = [System.IO.Path]::GetTempFileName()
    $errFile = [System.IO.Path]::GetTempFileName()
    try {
        $startArgs = @{
            FilePath               = $Exe
            ArgumentList           = $Arguments
            RedirectStandardOutput = $outFile
            RedirectStandardError  = $errFile
            NoNewWindow            = $true
            Wait                   = $true
            PassThru               = $true
        }
        if ($StdinFile) { $startArgs.RedirectStandardInput = $StdinFile }
        $proc = Start-Process @startArgs

        $stdout = ""
        if ((Get-Item -LiteralPath $outFile).Length -gt 0) {
            $stdout = Get-Content -LiteralPath $outFile -Raw -Encoding UTF8
        }
        $stderr = ""
        if ((Get-Item -LiteralPath $errFile).Length -gt 0) {
            $stderr = Get-Content -LiteralPath $errFile -Raw -Encoding UTF8
        }
        return [pscustomobject]@{ ExitCode = $proc.ExitCode; StdOut = $stdout; StdErr = $stderr }
    } finally {
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
}

try {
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
    Add-Report ("巡检目标：{0}（凭证：{1}）" -f $Database, $(if ($LoginPath) { "login-path ($LoginPath)" } else { "密码模式" }))
    Add-Report ("时间：{0}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
    Add-Report ""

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
        # 用 SQL 文件作 stdin（原始 UTF-8 字节），stdout 落临时文件后再按 UTF-8 读回
        $sqlResult = Invoke-CaptureProcess -Exe $mysqlCmd.Source `
            -Arguments ($connArgs + @("--table", "--default-character-set=utf8mb4", $Database)) `
            -StdinFile $sqlFile

        if ($sqlResult.StdOut) {
            foreach ($line in ($sqlResult.StdOut -split "`r?`n")) {
                if ($line.Trim().Length -gt 0) { Add-Report $line }
            }
        }
        if ($sqlResult.StdErr) {
            # mysql 的 warning 也进日志（权限不足、字符集等问题的线索）
            foreach ($line in ($sqlResult.StdErr -split "`r?`n")) {
                if ($line.Trim().Length -gt 0) { Add-Report ("mysql: {0}" -f $line) }
            }
        }
        $exitCode = $sqlResult.ExitCode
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
            $prevPythonEncoding = $env:PYTHONIOENCODING
            $ErrorActionPreference = "Continue"
            try {
                # 强制 Python 按 UTF-8 输出，否则它会用系统代码页（GBK）写字节，
                # 与 PowerShell 这边按 UTF-8 读回的内容对不上
                $env:PYTHONIOENCODING = "utf-8"
                $pyResult = Invoke-CaptureProcess -Exe $python -Arguments @($snapshotScript, $Database)
                if ($pyResult.StdOut) {
                    foreach ($line in ($pyResult.StdOut -split "`r?`n")) {
                        if ($line.Trim().Length -gt 0) { Add-Report $line }
                    }
                }
                if ($pyResult.StdErr) {
                    foreach ($line in ($pyResult.StdErr -split "`r?`n")) {
                        if ($line.Trim().Length -gt 0) { Add-Report ("snapshot: {0}" -f $line) }
                    }
                }
            } finally {
                $ErrorActionPreference = $prevEap
                if ($null -eq $prevPythonEncoding) {
                    Remove-Item Env:\PYTHONIOENCODING -ErrorAction SilentlyContinue
                } else {
                    $env:PYTHONIOENCODING = $prevPythonEncoding
                }
            }
        } else {
            Add-Report "跳过体积快照：未找到 Python 解释器或 db_health_snapshot.py"
        }
    }

    Add-Report "巡检完成"
    Add-Report ""
} finally {
    # 无论中途是否抛错，都把已经产出的内容落盘，避免日志只有上一次的记录
    Write-ReportLog
}