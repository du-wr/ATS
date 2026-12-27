# ============================================================
#  Sprint 2 隐私保护 + AIRunLog + 异常兜底 测试脚本
#
#  覆盖场景：
#    1. 候选人列表脱敏（简历截断 + 手机号/邮箱掩码）
#    2. 正常分析成功（Mock AI，结果可预期）+ AIRunLog SUCCESS
#    3. 重复提交被拒绝（HTTP 400）
#    4. MOCK_AI_FAILURE=true 时降级返回 + AIRunLog FAIL
#    5. 日志中不含明文手机号 / 邮箱
#
#  说明：脚本会自行拉起两个临时后端实例
#        - 8001 端口：USE_MOCK_AI=true（模拟正常分析）
#        - 8002 端口：MOCK_AI_FAILURE=true（模拟 AI 故障）
#        运行前请确保 8001 / 8002 端口未被占用。
#
#  认证：脚本启动临时服务后先登录获取 JWT 令牌。
#        脚本内不保存任何密码，必须在运行前设置：
#          $env:HR_PASS="你的HR密码"
#        账号名可用 $env:HR_USER 覆盖（默认 hr01）；后端需处于 AUTH_MODE=jwt 模式。
#
#  用法：
#    $env:HR_PASS="你的HR密码"
#    powershell -ExecutionPolicy Bypass -File test_privacy_fallback.ps1
# ============================================================

$BackendDir = "d:\35174\Desktop\F2-MVP\backend"
$Python     = Join-Path $BackendDir "venv\Scripts\python.exe"

# 登录凭据：账号名有默认值，密码必须由环境变量提供
$HRUser = if ($env:HR_USER) { $env:HR_USER } else { "hr01" }
$HRPass = $env:HR_PASS

if (-not $HRPass) {
    Write-Host ""
    Write-Host "  [ERROR] 缺少登录密码，请在运行前设置环境变量：" -ForegroundColor Red
    Write-Host '          $env:HR_PASS="你的HR密码"' -ForegroundColor Yellow
    Write-Host ("          当前账号：HR={0}" -f $HRUser) -ForegroundColor Yellow
    Write-Host '          账号名可用 $env:HR_USER 覆盖' -ForegroundColor Yellow
    Write-Host ""
    exit 1
}

$checks = @()

# 令牌缓存：8001 与 8002 是两个独立实例，按 BaseUrl 分别缓存
$script:TokenCache = @{}

function Get-Token {
    param([string]$BaseUrl, [string]$Username, [string]$Password)
    $payload = @{ username = $Username; password = $Password } | ConvertTo-Json -Compress
    try {
        $resp = Invoke-RestMethod -Uri "$BaseUrl/auth/login" -Method POST `
            -ContentType "application/json; charset=utf-8" -Body $payload
        return $resp.access_token
    } catch {
        Write-Host ("  [ERROR] {0} 登录失败：{1}" -f $Username, $_.Exception.Message) -ForegroundColor Red
        Write-Host "          请先创建账号：python scripts\init_admin.py --username hr01 --role HR" -ForegroundColor Yellow
        exit 1
    }
}

function Ensure-Token {
    param([string]$BaseUrl)
    if (-not $script:TokenCache.ContainsKey($BaseUrl)) {
        $script:TokenCache[$BaseUrl] = Get-Token -BaseUrl $BaseUrl -Username $HRUser -Password $HRPass
    }
    return $script:TokenCache[$BaseUrl]
}

function Wait-Server {
    param([string]$Url, [int]$TimeoutSec = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri "$Url/" -TimeoutSec 2 -UseBasicParsing
            if ($r.StatusCode -eq 200) { return $true }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    return $false
}

function Invoke-Api {
    param(
        [string]$BaseUrl,
        [string]$Method,
        [string]$Path,
        $Body = $null
    )
    # JWT 模式：按 BaseUrl 复用登录令牌
    $token = Ensure-Token -BaseUrl $BaseUrl
    $headers = @{ "Authorization" = "Bearer $token" }
    try {
        if ($null -ne $Body) {
            $json = $Body | ConvertTo-Json -Depth 10 -Compress
            $resp = Invoke-RestMethod -Uri "$BaseUrl$Path" -Method $Method `
                -Headers $headers -ContentType "application/json; charset=utf-8" -Body $json
        } else {
            $resp = Invoke-RestMethod -Uri "$BaseUrl$Path" -Method $Method -Headers $headers
        }
        return @{ Status = 200; Data = $resp; Body = ($resp | ConvertTo-Json -Depth 10 -Compress) }
    } catch {
        $status = 0
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        $body = $_.ErrorDetails.Message
        if (-not $body) { $body = $_.Exception.Message }
        return @{ Status = $status; Data = $null; Body = $body }
    }
}

function Add-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = "")
    $script:checks += [pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail }
    if ($Ok) {
        Write-Host ("  [PASS] {0} {1}" -f $Name, $Detail) -ForegroundColor Green
    } else {
        Write-Host ("  [FAIL] {0} {1}" -f $Name, $Detail) -ForegroundColor Red
    }
}

# 含手机号与邮箱的测试简历（长度 > 100，用于验证截断）
$ResumeText = "张隐私，手机 13812341234，邮箱 zhangsan@example.com。本科计算机专业，五年后端开发经验，写过大量Python脚本，做过一个RAG Demo，调用了LangChain和大模型API。熟悉Spring Boot、MySQL、Redis，参与过高并发系统设计与实现，日均请求量百万级，具备完整的工程化落地经验与线上问题排查能力。"

$procA = $null
$procB = $null

try {
    Write-Host "=================================================" -ForegroundColor Green
    Write-Host "  隐私保护 / AIRunLog / 异常兜底 测试" -ForegroundColor Green
    Write-Host "=================================================" -ForegroundColor Green

    # ---------- 启动临时后端 A：模拟正常 AI（Mock） ----------
    Write-Host ""
    Write-Host "[准备] 启动 8001 端口服务（USE_MOCK_AI=true）..." -ForegroundColor Cyan
    $env:USE_MOCK_AI = "true"
    $env:MOCK_AI_FAILURE = "false"
    $procA = Start-Process -FilePath $Python `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001" `
        -WorkingDirectory $BackendDir -WindowStyle Hidden -PassThru
    $okA = Wait-Server -Url "http://127.0.0.1:8001"
    Add-Check -Name "8001 服务启动" -Ok $okA

    $apiA = "http://127.0.0.1:8001/api"
    # 先登录拿令牌：下面场景2 的内联 Python 脚本需要直接用它请求
    $tokenA = Ensure-Token -BaseUrl $apiA

    # ---------- 场景 1：创建职位 + 候选人 ----------
    Write-Host ""
    Write-Host "[场景1] 创建职位与候选人" -ForegroundColor Cyan
    $jobBody = @{
        job_title    = "隐私测试岗位"
        requirements = @(@{ id = "p1"; text = "具备完整 RAG 系统落地经验"; type = "必须"; keyword = "RAG" })
    }
    $job = Invoke-Api -BaseUrl $apiA -Method POST -Path "/jobs/" -Body $jobBody
    Add-Check -Name "创建职位" -Ok ($job.Status -eq 200) -Detail "HTTP $($job.Status)"

    $candBody = @{ name = "隐私测试候选人"; resume_text = $ResumeText }
    $cand = Invoke-Api -BaseUrl $apiA -Method POST -Path "/candidates/" -Body $candBody
    Add-Check -Name "创建候选人" -Ok ($cand.Status -eq 200) -Detail "HTTP $($cand.Status)"
    $jobId = $job.Data.id
    $candId = $cand.Data.id

    # ---------- 场景 2：列表脱敏 ----------
    Write-Host ""
    Write-Host "[场景2] 候选人列表脱敏" -ForegroundColor Cyan
    # 用 Python 直接请求，避免 PowerShell 5 的 UTF-8 解码干扰长度/内容判断
    $privacyScript = @"
import json, urllib.request
req = urllib.request.Request('http://127.0.0.1:8001/api/candidates/', headers={'Authorization': 'Bearer $tokenA'})
rows = json.loads(urllib.request.urlopen(req, timeout=10).read())
row = [r for r in rows if r['id'] == $candId][0]
text = row['resume_text']
print('LEN=' + str(len(text)))
print('PHONE_MASKED=' + str(('13812341234' not in text) and ('138****1234' in text)))
print('EMAIL_MASKED=' + str(('zhangsan@example.com' not in text) and ('z***@example.com' in text)))
print('TRUNCATED=' + str(text.endswith('...')))
print('TEXT=' + text)
"@
    $privacyScript | Out-File -FilePath (Join-Path $env:TEMP "verify_privacy.py") -Encoding UTF8
    $privacyOut = & $Python (Join-Path $env:TEMP "verify_privacy.py") 2>&1
    $privacyOut | ForEach-Object { Write-Host "    $_" }
    $privacyJoined = ($privacyOut -join "`n")

    $previewLen = 0
    if ($privacyJoined -match "LEN=(\d+)") { $previewLen = [int]$Matches[1] }
    Add-Check -Name "简历已截断（<=103字符）" -Ok ($previewLen -le 103) -Detail "长度=$previewLen"
    Add-Check -Name "手机号已脱敏" -Ok ($privacyJoined -match "PHONE_MASKED=True")
    Add-Check -Name "邮箱已脱敏" -Ok ($privacyJoined -match "EMAIL_MASKED=True")
    Add-Check -Name "超长内容带省略号" -Ok ($privacyJoined -match "TRUNCATED=True")

    # ---------- 场景 3：正常分析成功 + AIRunLog SUCCESS ----------
    Write-Host ""
    Write-Host "[场景3] 正常分析（Mock AI）" -ForegroundColor Cyan
    $analyzeBody = @{ job_id = $jobId; candidate_id = $candId }
    $r1 = Invoke-Api -BaseUrl $apiA -Method POST -Path "/screening/analyze" -Body $analyzeBody
    Add-Check -Name "分析成功" -Ok ($r1.Status -eq 200) -Detail "HTTP $($r1.Status)"
    $isNormal = ($r1.Data -and $null -ne $r1.Data.id -and $r1.Data.ai_mode -eq "mock")
    Add-Check -Name "返回正常结果结构" -Ok $isNormal -Detail "ai_mode=$($r1.Data.ai_mode)"

    # ---------- 场景 4：重复提交被拒绝 ----------
    Write-Host ""
    Write-Host "[场景4] 重复提交（幂等校验）" -ForegroundColor Cyan
    $r2 = Invoke-Api -BaseUrl $apiA -Method POST -Path "/screening/analyze" -Body $analyzeBody
    Add-Check -Name "重复提交返回 400" -Ok ($r2.Status -eq 400) -Detail "HTTP $($r2.Status)"
    Add-Check -Name "提示文案正确" -Ok ($r2.Body -match "已存在分析结果") -Detail ""

    # ---------- 启动临时后端 B：模拟 AI 故障 ----------
    Write-Host ""
    Write-Host "[准备] 启动 8002 端口服务（MOCK_AI_FAILURE=true）..." -ForegroundColor Cyan
    $env:MOCK_AI_FAILURE = "true"
    $procB = Start-Process -FilePath $Python `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8002" `
        -WorkingDirectory $BackendDir -WindowStyle Hidden -PassThru
    $okB = Wait-Server -Url "http://127.0.0.1:8002"
    Add-Check -Name "8002 服务启动" -Ok $okB

    $apiB = "http://127.0.0.1:8002/api"

    # ---------- 场景 5：AI 故障降级 ----------
    Write-Host ""
    Write-Host "[场景5] AI 故障（MOCK_AI_FAILURE）" -ForegroundColor Cyan
    $job2 = Invoke-Api -BaseUrl $apiB -Method POST -Path "/jobs/" -Body @{
        job_title    = "隐私测试岗位-故障"
        requirements = @(@{ id = "p1"; text = "具备完整 RAG 系统落地经验"; type = "必须"; keyword = "RAG" })
    }
    $cand2 = Invoke-Api -BaseUrl $apiB -Method POST -Path "/candidates/" -Body @{
        name = "隐私测试候选人-故障"; resume_text = $ResumeText
    }
    Add-Check -Name "故障场景数据准备" -Ok ($job2.Status -eq 200 -and $cand2.Status -eq 200)

    $r3 = Invoke-Api -BaseUrl $apiB -Method POST -Path "/screening/analyze" -Body @{
        job_id = $job2.Data.id; candidate_id = $cand2.Data.id
    }
    Add-Check -Name "AI 故障不返回 500" -Ok ($r3.Status -eq 200) -Detail "HTTP $($r3.Status)"
    Add-Check -Name "返回降级结构" -Ok ($r3.Data.status -eq "degraded") -Detail "status=$($r3.Data.status)"
    Add-Check -Name "降级原因含故障注入标记" -Ok ($r3.Body -match "MOCK_AI_FAILURE")

    # ---------- 场景 6：AIRunLog 落库校验 ----------
    Write-Host ""
    Write-Host "[场景6] AIRunLog 落库校验" -ForegroundColor Cyan
    $verifyScript = @"
import sys
sys.path.insert(0, r'$BackendDir')
from app.database import SessionLocal
from app import models
db = SessionLocal()
rows = db.query(models.AIRunLog).order_by(models.AIRunLog.id.desc()).limit(5).all()
for r in rows:
    print('|'.join([
        str(r.id), str(r.candidate_id), r.task_name, r.run_status,
        r.prompt_version or '', r.model_version or '',
        str(r.execution_time), str(len(r.input_summary or '')), (r.input_summary or '')
    ]))
db.close()
"@
    $verifyScript | Out-File -FilePath (Join-Path $env:TEMP "verify_airun.py") -Encoding UTF8
    $logOut = & $Python (Join-Path $env:TEMP "verify_airun.py") 2>&1
    Write-Host "  最近 AIRunLog："
    $logOut | ForEach-Object { Write-Host "    $_" }

    $joined = ($logOut -join "`n")
    Add-Check -Name "存在 SUCCESS 记录" -Ok ($joined -match "SUCCESS")
    Add-Check -Name "存在 FAIL 记录" -Ok ($joined -match "FAIL")
    Add-Check -Name "prompt_version=v1.0" -Ok ($joined -match "v1\.0")

    # model_version 动态取自 .env 的 MODEL_NAME
    $envFile = Join-Path $BackendDir ".env"
    $expectedModel = "qwen-plus"
    if (Test-Path $envFile) {
        $line = Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -match "^\s*MODEL_NAME\s*=" } | Select-Object -First 1
        if ($line) { $expectedModel = ($line -replace "^\s*MODEL_NAME\s*=", "").Trim() }
    }
    Add-Check -Name "model_version=$expectedModel" -Ok ($joined -match [regex]::Escape($expectedModel)) -Detail "期望=$expectedModel"

    Add-Check -Name "日志不含明文手机号" -Ok ($joined -notmatch "13812341234")
    Add-Check -Name "日志不含明文邮箱" -Ok ($joined -notmatch "zhangsan@example\.com")

    # 摘要长度校验：50 + "..."
    $summaryLens = @()
    foreach ($line in $logOut) {
        $parts = "$line".Split("|")
        if ($parts.Length -ge 8) { $summaryLens += [int]$parts[7] }
    }
    $maxLen = ($summaryLens | Measure-Object -Maximum).Maximum
    Add-Check -Name "input_summary 已截断（<=53）" -Ok ($maxLen -le 53) -Detail "最长=$maxLen"

    # ---------- 清理测试数据 ----------
    Write-Host ""
    Write-Host "[清理] 删除本次测试数据..." -ForegroundColor Cyan
    $cleanupScript = @"
import sys
sys.path.insert(0, r'$BackendDir')
from app.database import SessionLocal
from app import models
db = SessionLocal()
cands = db.query(models.Candidate).filter(models.Candidate.name.like('隐私测试%')).all()
ids = [c.id for c in cands]
if ids:
    db.query(models.AIRunLog).filter(models.AIRunLog.candidate_id.in_(ids)).delete(synchronize_session=False)
    db.query(models.ScreeningResult).filter(models.ScreeningResult.candidate_id.in_(ids)).delete(synchronize_session=False)
    db.query(models.Candidate).filter(models.Candidate.id.in_(ids)).delete(synchronize_session=False)
dead_jobs = db.query(models.Job).filter(models.Job.job_title.like('隐私测试%')).delete(synchronize_session=False)
db.commit()
print('CLEANED_CANDIDATES=' + str(len(ids)))
print('CLEANED_JOBS=' + str(dead_jobs))
db.close()
"@
    $cleanupScript | Out-File -FilePath (Join-Path $env:TEMP "cleanup_privacy_test.py") -Encoding UTF8
    & $Python (Join-Path $env:TEMP "cleanup_privacy_test.py") 2>&1 | ForEach-Object { Write-Host "    $_" }

} finally {
    Write-Host ""
    Write-Host "[清理] 关闭临时服务..." -ForegroundColor Cyan
    if ($procA -and -not $procA.HasExited) { Stop-Process -Id $procA.Id -Force -ErrorAction SilentlyContinue }
    if ($procB -and -not $procB.HasExited) { Stop-Process -Id $procB.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item Env:\USE_MOCK_AI -ErrorAction SilentlyContinue
    Remove-Item Env:\MOCK_AI_FAILURE -ErrorAction SilentlyContinue
}

# ---------- 汇总 ----------
Write-Host ""
Write-Host "=================================================" -ForegroundColor Green
Write-Host "  结果汇总" -ForegroundColor Green
Write-Host "=================================================" -ForegroundColor Green
$passed = ($checks | Where-Object { $_.Ok }).Count
$total = $checks.Count
foreach ($c in $checks) {
    $mark = if ($c.Ok) { "[PASS]" } else { "[FAIL]" }
    $color = if ($c.Ok) { "Green" } else { "Red" }
    Write-Host ("  {0} {1} {2}" -f $mark, $c.Name, $c.Detail) -ForegroundColor $color
}
Write-Host ""
Write-Host ("  通过 {0}/{1}" -f $passed, $total) -ForegroundColor Yellow
