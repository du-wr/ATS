# ============================================================
#  权限矩阵验证脚本（HR / INTERVIEWER）
#
#  对应验证表：
#    1. 查看候选人/职位数据   HR 可以 / INTERVIEWER 仅可查看  -> GET 200
#    2. 创建/修改职位要求     INTERVIEWER 拒绝              -> 403 且原数据不变
#    3. 触发 AI 匹配分析      INTERVIEWER 拒绝              -> 403 且不消耗 AI 资源
#    4. 人工确认筛选结果      INTERVIEWER 拒绝              -> 403 且原状态不变
#
#  前置条件：
#    - 后端已启动 http://127.0.0.1:8000
#    - 后端处于 JWT 模式（.env 中 AUTH_MODE=jwt）
#    - 存在两个可登录账号（默认见下方 $HRUser / $IVUser）
#      创建方式：
#        python scripts\init_admin.py --username hr01 --role HR
#        python scripts\init_admin.py --username iv01 --role INTERVIEWER
#
#  用法：
#    # 1) 先设置登录密码（脚本内不含任何密码，必须由环境变量提供）
#    $env:HR_PASS="你的HR密码"
#    $env:IV_PASS="你的面试官密码"
#
#    # 2) 执行
#    powershell -ExecutionPolicy Bypass -File test_permission_matrix.ps1
#
#    账号名可选覆盖（默认 hr01 / iv01）：
#      $env:HR_USER="hr01"; $env:IV_USER="iv01"
# ============================================================

$BaseUrl    = "http://127.0.0.1:8000/api"
$BackendDir = "d:\35174\Desktop\F2-MVP\backend"
$Python     = Join-Path $BackendDir "venv\Scripts\python.exe"

# 登录凭据：账号名有默认值，密码必须由环境变量提供（脚本内不保存任何密码）
$HRUser = if ($env:HR_USER) { $env:HR_USER } else { "hr01" }
$IVUser = if ($env:IV_USER) { $env:IV_USER } else { "iv01" }
$HRPass = $env:HR_PASS
$IVPass = $env:IV_PASS

# 密码缺失时直接退出并给出用法，避免后面刷屏式的假失败
if (-not $HRPass -or -not $IVPass) {
    Write-Host ""
    Write-Host "  [ERROR] 缺少登录密码，请在运行前设置环境变量：" -ForegroundColor Red
    Write-Host '          $env:HR_PASS="你的HR密码"' -ForegroundColor Yellow
    Write-Host '          $env:IV_PASS="你的面试官密码"' -ForegroundColor Yellow
    Write-Host ("          当前账号：HR={0} / INTERVIEWER={1}" -f $HRUser, $IVUser) -ForegroundColor Yellow
    Write-Host '          账号名可用 $env:HR_USER / $env:IV_USER 覆盖' -ForegroundColor Yellow
    Write-Host ""
    exit 1
}

# 身份标识沿用原脚本的 1/2，但值改为对应的 JWT 令牌，
# 这样下面所有检查项的调用代码都不用改动
$HR = 1
$IV = 2
$script:Tokens = @{}

$checks = @()

# 登录并返回访问令牌
function Get-Token {
    param([string]$Username, [string]$Password, [string]$Label)
    $payload = @{ username = $Username; password = $Password } | ConvertTo-Json -Compress
    try {
        $resp = Invoke-RestMethod -Uri "$BaseUrl/auth/login" -Method POST `
            -ContentType "application/json; charset=utf-8" -Body $payload
        return $resp.access_token
    } catch {
        Write-Host ("  [ERROR] {0} 账号 {1} 登录失败：{2}" -f $Label, $Username, $_.Exception.Message) -ForegroundColor Red
        Write-Host "          请先创建账号：python scripts\init_admin.py --username <账号> --role <角色>" -ForegroundColor Yellow
        exit 1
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

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        [int]$UserId,
        $Body = $null
    )
    # JWT 模式：用登录时获得的令牌鉴权
    # 参数 $UserId 保留原名（1=HR / 2=INTERVIEWER），实际取对应令牌
    $token = $script:Tokens[$UserId]
    if (-not $token) {
        return @{ Status = 0; Data = $null; Body = "未找到身份 $UserId 的登录令牌" }
    }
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

# 读取 AIRunLog 总数：用于证明越权请求未消耗 AI 资源
function Get-AIRunCount {
    $tmp = Join-Path $env:TEMP "count_airun.py"
    @"
import sys
sys.path.insert(0, r'$BackendDir')
from app.database import SessionLocal
from app import models
db = SessionLocal()
print(db.query(models.AIRunLog).count())
db.close()
"@ | Out-File -FilePath $tmp -Encoding UTF8
    $out = & $Python $tmp 2>&1
    return [int]($out | Select-Object -Last 1)
}

Write-Host "=====================================================" -ForegroundColor Green
Write-Host ("  权限矩阵验证（HR={0} / INTERVIEWER={1}）" -f $HRUser, $IVUser) -ForegroundColor Green
Write-Host "  认证方式：JWT Bearer Token" -ForegroundColor Green
Write-Host "=====================================================" -ForegroundColor Green

# 登录两个身份（后续所有检查都依赖令牌）
$script:Tokens[$HR] = Get-Token -Username $HRUser -Password $HRPass -Label "HR"
$script:Tokens[$IV] = Get-Token -Username $IVUser -Password $IVPass -Label "INTERVIEWER"
Write-Host "  两个身份登录成功，开始验证" -ForegroundColor Green

# ------------------------------------------------------------
# 1. 查看数据：INTERVIEWER 只读应放行
# ------------------------------------------------------------
Write-Host ""
Write-Host "[1] 查看候选人 / 职位数据（INTERVIEWER，期望 200）" -ForegroundColor Cyan
$jobsList = Invoke-Api -Method GET -Path "/jobs/" -UserId $IV
$candList = Invoke-Api -Method GET -Path "/candidates/" -UserId $IV
$resultList = Invoke-Api -Method GET -Path "/screening/results" -UserId $IV

Add-Check -Name "INTERVIEWER GET /jobs/" -Ok ($jobsList.Status -eq 200) -Detail "HTTP $($jobsList.Status)"
Add-Check -Name "INTERVIEWER GET /candidates/" -Ok ($candList.Status -eq 200) -Detail "HTTP $($candList.Status)"
Add-Check -Name "INTERVIEWER GET /screening/results" -Ok ($resultList.Status -eq 200) -Detail "HTTP $($resultList.Status)"

# ------------------------------------------------------------
# 2. 创建职位：INTERVIEWER 应 403，且职位数量不变
# ------------------------------------------------------------
Write-Host ""
Write-Host "[2a] 创建职位（INTERVIEWER，期望 403）" -ForegroundColor Cyan
$countBefore = @($jobsList.Data).Count
$newJobBody = @{
    job_title    = "越权创建_不应存在"
    requirements = @(@{ id = "r1"; text = "任意要求"; type = "必须"; keyword = "任意" })
}
$createResp = Invoke-Api -Method POST -Path "/jobs/" -UserId $IV -Body $newJobBody
$jobsAfter = Invoke-Api -Method GET -Path "/jobs/" -UserId $IV
$countAfter = @($jobsAfter.Data).Count

Add-Check -Name "INTERVIEWER POST /jobs/" -Ok ($createResp.Status -eq 403) -Detail "HTTP $($createResp.Status)"
Add-Check -Name "提示包含『权限不足』" -Ok ($createResp.Body -match "权限不足")
Add-Check -Name "职位数量未变化" -Ok ($countBefore -eq $countAfter) -Detail "$countBefore -> $countAfter"

# ------------------------------------------------------------
# 2b. 修改职位：INTERVIEWER 应 403，且职位内容不变
# ------------------------------------------------------------
Write-Host ""
Write-Host "[2b] 修改职位（INTERVIEWER，期望 403）" -ForegroundColor Cyan
$targetJobId = $jobsList.Data[0].id
$before = Invoke-Api -Method GET -Path "/jobs/$targetJobId" -UserId $IV

$updateBody = @{ job_title = "越权修改_不应生效" }
$updateResp = Invoke-Api -Method PUT -Path "/jobs/$targetJobId" -UserId $IV -Body $updateBody

$after = Invoke-Api -Method GET -Path "/jobs/$targetJobId" -UserId $IV
$beforeJson = ($before.Data | ConvertTo-Json -Depth 10 -Compress)
$afterJson  = ($after.Data  | ConvertTo-Json -Depth 10 -Compress)

Add-Check -Name "INTERVIEWER PUT /jobs/{id}" -Ok ($updateResp.Status -eq 403) -Detail "HTTP $($updateResp.Status)"
Add-Check -Name "职位内容未变化" -Ok ($beforeJson -eq $afterJson) -Detail "job_id=$targetJobId"

# ------------------------------------------------------------
# 3. 触发 AI 分析：INTERVIEWER 应 403，且 AIRunLog 数量不变
# ------------------------------------------------------------
Write-Host ""
Write-Host "[3] 触发 AI 匹配分析（INTERVIEWER，期望 403）" -ForegroundColor Cyan
$candidateId = $candList.Data[0].id
$jobId       = $jobsList.Data[0].id
$analyzeBody = @{ job_id = $jobId; candidate_id = $candidateId }

$aiCountBefore = Get-AIRunCount
$analyzeResp = Invoke-Api -Method POST -Path "/screening/analyze" -UserId $IV -Body $analyzeBody
$aiCountAfter = Get-AIRunCount

Add-Check -Name "INTERVIEWER POST /screening/analyze" -Ok ($analyzeResp.Status -eq 403) -Detail "HTTP $($analyzeResp.Status)"
Add-Check -Name "未产生 AIRunLog（未消耗AI）" -Ok ($aiCountBefore -eq $aiCountAfter) -Detail "AIRunLog $aiCountBefore -> $aiCountAfter"

# ------------------------------------------------------------
# 4. 人工复核：INTERVIEWER 应 403，且复核状态不变
# ------------------------------------------------------------
Write-Host ""
Write-Host "[4] 人工确认筛选结果（INTERVIEWER，期望 403）" -ForegroundColor Cyan
$targetResult = @($resultList.Data)[0]
$targetCandidateId = $targetResult.candidate_id
$beforeResult = Invoke-Api -Method GET -Path "/screening/results/$targetCandidateId" -UserId $IV
$beforeDecision = $beforeResult.Data.human_decision

$reviewBody = @{ result_id = $targetResult.id; decision = "rejected"; comment = "越权复核_不应生效" }
$reviewResp = Invoke-Api -Method POST -Path "/screening/review" -UserId $IV -Body $reviewBody

$afterResult = Invoke-Api -Method GET -Path "/screening/results/$targetCandidateId" -UserId $IV
$afterDecision = $afterResult.Data.human_decision

Add-Check -Name "INTERVIEWER POST /screening/review" -Ok ($reviewResp.Status -eq 403) -Detail "HTTP $($reviewResp.Status)"
Add-Check -Name "复核状态未变化" -Ok ("$beforeDecision" -eq "$afterDecision") -Detail "human_decision: '$beforeDecision' -> '$afterDecision'"

# ------------------------------------------------------------
# 5. HR 对照组：写权限可用（临时职位，用完即删）
# ------------------------------------------------------------
Write-Host ""
Write-Host "[5] HR 对照组（期望 200，验证完删除）" -ForegroundColor Cyan
$hrJobBody = @{
    job_title    = "HR权限对照_临时"
    requirements = @(@{ id = "r1"; text = "任意要求"; type = "必须"; keyword = "任意" })
}
$hrCreate = Invoke-Api -Method POST -Path "/jobs/" -UserId $HR -Body $hrJobBody
Add-Check -Name "HR POST /jobs/" -Ok ($hrCreate.Status -eq 200) -Detail "HTTP $($hrCreate.Status)"

$tempJobId = $null
if ($hrCreate.Data) { $tempJobId = $hrCreate.Data.id }
if ($tempJobId) {
    $hrUpdate = Invoke-Api -Method PUT -Path "/jobs/$tempJobId" -UserId $HR -Body @{ job_title = "HR权限对照_已修改" }
    Add-Check -Name "HR PUT /jobs/{id}" -Ok ($hrUpdate.Status -eq 200) -Detail "HTTP $($hrUpdate.Status)"

    $hrDelete = Invoke-Api -Method DELETE -Path "/jobs/$tempJobId" -UserId $HR
    Add-Check -Name "HR DELETE /jobs/{id}（清理临时数据）" -Ok ($hrDelete.Status -eq 200) -Detail "HTTP $($hrDelete.Status)"
}

# ------------------------------------------------------------
# 汇总
# ------------------------------------------------------------
Write-Host ""
Write-Host "=====================================================" -ForegroundColor Green
Write-Host "  结果汇总" -ForegroundColor Green
Write-Host "=====================================================" -ForegroundColor Green
$passed = 0
foreach ($c in $checks) {
    if ($c.Ok) {
        Write-Host ("  [PASS] {0} {1}" -f $c.Name, $c.Detail) -ForegroundColor Green
        $passed++
    } else {
        Write-Host ("  [FAIL] {0} {1}" -f $c.Name, $c.Detail) -ForegroundColor Red
    }
}
Write-Host ""
Write-Host ("  通过 {0}/{1}" -f $passed, $checks.Count) -ForegroundColor Yellow
