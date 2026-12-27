"""候选人管理API"""
import asyncio

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session
from typing import List

from app import models, schemas
from app.config import RATE_LIMIT_EXTRACT, RATE_LIMIT_PARSE
from app.database import get_db
from app.deps import get_current_user, require_role
from app.privacy import build_resume_preview
from app.rate_limit import limit_by_user
from app.services.extractor import extract_basic_fields, extract_profile
from app.services.resume_parser import parse_resume_file
from app.upload_guard import read_limited, sanitize_filename, validate_upload

router = APIRouter(prefix="/api/candidates", tags=["candidates"])

# 文件解析超时（秒）。OCR 首次需加载模型，正常 10 秒内完成，
# 这里给足余量；超时直接返回 failed，避免请求长时间挂起。
FILE_PARSE_TIMEOUT = 60


@router.post("/", response_model=schemas.CandidateResponse)
def create_candidate(
    candidate: schemas.CandidateCreate,
    db: Session = Depends(get_db),
    _: models.User = Depends(require_role(["HR"])),
):
    """提交候选人材料（仅 HR）"""
    db_candidate = models.Candidate(
        name=candidate.name,
        current_company=candidate.current_company,
        resume_text=candidate.resume_text,
        status="待分析"
    )
    db.add(db_candidate)
    db.commit()
    db.refresh(db_candidate)
    return db_candidate


@router.get("/", response_model=List[schemas.CandidateResponse])
def get_candidates(
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """获取所有候选人（需登录；列表脱敏：手机号/邮箱掩码 + 简历仅返回前100字符）"""
    candidates = db.query(models.Candidate).order_by(models.Candidate.id.desc()).all()
    return [
        schemas.CandidateResponse(
            id=c.id,
            name=c.name,
            current_company=c.current_company,
            resume_text=build_resume_preview(c.resume_text, 100),
            status=c.status,
        )
        for c in candidates
    ]


@router.get("/{candidate_id}", response_model=schemas.CandidateResponse)
def get_candidate(
    candidate_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """获取单个候选人（需登录）"""
    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="候选人不存在")
    return candidate


@router.post("/parse-resume")
async def parse_resume_upload(
    file: UploadFile = File(..., description="简历文件：PDF / DOCX / 图片"),
    current_user: models.User = Depends(require_role(["HR"])),
):
    """上传简历文件并解析为纯文本（仅 HR）

    说明：
    - 支持 PDF（文本层）、Word(.docx)、常见图片（本地 OCR）；
    - 不保存原始文件，解析完只返回文本，由前端回填到简历输入框；
    - 同时用本地规则抽取姓名/当前公司（auto_fill），供前端自动填充表单，
      该步骤不调用大模型，额度耗尽或断网时依然可用；
    - 解析失败返回 status=failed + error，不抛 500，便于前端友好提示。

    生产化加固：
    - 服务端强制大小上限（流式累计，超限立即中止，不会整体读入内存）；
    - 扩展名白名单 + 文件头魔数双重校验，防止改扩展名绕过；
    - 解析放入线程池并加超时，OCR 不会阻塞事件循环。
    """
    limit_by_user(current_user.id, "parse-resume", RATE_LIMIT_PARSE)

    # 1) 大小 + 格式校验（失败直接 413 / 400）
    content = await read_limited(file)
    safe_name = sanitize_filename(file.filename)
    validate_upload(file.filename, content)

    # 2) 解析：CPU 密集操作放线程池，并限制最长耗时
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(parse_resume_file, safe_name, content),
            timeout=FILE_PARSE_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return {
            "status": "failed",
            "error": "文件解析超时（可能是图片过大或 OCR 负载过高），请压缩后重试或手动粘贴文本",
            "filename": safe_name,
        }

    if result.get("error"):
        return {"status": "failed", **result}

    # 3. 自动填充字段：本地正则抽取，抽不到返回空字符串由用户补充
    result["auto_fill"] = extract_basic_fields(result.get("text", ""))

    return {"status": "success", **result}


@router.post("/{candidate_id}/extract")
async def extract_candidate_profile(
    candidate_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_role(["HR"])),
):
    """从简历中抽取结构化字段（仅 HR；内部调用大模型并做校验重试）

    抽取失败不返回 500，返回 degraded 结构，便于前端降级展示。
    该接口会消耗大模型额度，因此加按用户限流。
    """
    limit_by_user(current_user.id, "extract", RATE_LIMIT_EXTRACT)

    candidate = db.query(models.Candidate).filter(models.Candidate.id == candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="候选人不存在")

    profile = await extract_profile(candidate.resume_text or "")

    if profile.get("error"):
        return {
            "candidate_id": candidate_id,
            "status": "degraded",
            "message": "简历结构化抽取暂时不可用，请稍后重试",
            "profile": profile,
        }

    return {
        "candidate_id": candidate_id,
        "status": "success",
        "profile": profile,
    }
