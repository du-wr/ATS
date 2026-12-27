"""筛选分析API（核心AI嵌入点 + 知识库RAG增强 + 权限与操作日志）"""
import json
import os
import time
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import RATE_LIMIT_ANALYZE
from app.database import get_db
from app.deps import get_current_user, require_role
from app.privacy import build_input_summary
from app.rate_limit import limit_by_user
from app.services.ai_service import analyze_candidate

router = APIRouter(prefix="/api/screening", tags=["screening"])

# 人工复核允许的决策值
ALLOWED_DECISIONS = {"passed", "pending", "rejected"}

# AI 运行记录版本（便于后续按版本回溯效果）
PROMPT_VERSION = "v1.0"
# 模型版本：动态读取 .env 中的 MODEL_NAME，缺省回退 qwen-plus
# 注意：此处位于 app.services.ai_service 导入之后，load_dotenv() 已执行，能拿到 .env 的值
MODEL_VERSION = os.getenv("MODEL_NAME", "qwen-plus")
AI_TASK_NAME = "resume_screening"

# 知识库文件路径（锚定到 backend 目录，与 recruitment.db 同级）
_KB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "knowledge_base.json")


def _load_knowledge_base() -> dict:
    """加载本地企业岗位知识库"""
    try:
        with open(_KB_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _build_knowledge_context(job_requirements: List[dict], resume_text: str) -> str:
    """RAG 检索：根据职位要求和候选人简历，从知识库中提取命中的企业标准

    返回一段 knowledge_context 文本（可能为空字符串），供 AI Prompt 使用。
    knowledge_used 的判定逻辑：候选人简历中命中知识库关键词，才算真正用到知识库。
    如果只有职位要求命中（候选人简历完全没提），知识库标准对判定没贡献。
    """
    kb = _load_knowledge_base()
    if not kb:
        return ""

    # 职位要求 + 简历 都用来做匹配（AI Prompt 里需要企业标准来判定）
    all_texts = []
    for req in job_requirements:
        if req.get("keyword"):
            all_texts.append(req["keyword"])
        if req.get("text"):
            all_texts.append(req["text"])
    all_texts.append(resume_text or "")
    haystack = " ".join(all_texts).lower()

    # 简历单独做匹配（用于 knowledge_used 判定）
    resume_haystack = (resume_text or "").lower()

    # 遍历知识库，命中关键词就纳入上下文
    hit_items = []
    for term, standard in kb.items():
        if term.lower() in haystack:
            hit_items.append(f"【{term}】{standard}")

    if not hit_items:
        return ""

    # 关键修复：knowledge_used 由 ai_service 根据 knowledge_context 是否为空来判断，
    # 但我们需要区分"职位要求命中"和"简历命中"。
    # 这里用标记：只有简历也命中知识库关键词时，才认为知识库真正被用到了。
    # 做法：把简历是否命中的信息编码进 knowledge_context 的头部。
    resume_hit = any(term.lower() in resume_haystack for term in kb)
    if resume_hit:
        return "\n".join(hit_items)
    else:
        # 职位要求命中但简历没命中 → 标记为"仅职位命中"，AI Prompt 里告知候选人简历未提及
        return "（候选人简历未提及以下技能，以下标准仅供参考）\n" + "\n".join(hit_items)


def _is_resume_hit_knowledge_base(resume_text: str) -> bool:
    """判断候选人简历是否命中知识库关键词（用于 knowledge_used 判定）"""
    kb = _load_knowledge_base()
    if not kb:
        return False
    haystack = (resume_text or "").lower()
    return any(term.lower() in haystack for term in kb)


def _write_ai_run_log(
    db: Session,
    candidate_id: int,
    input_summary: str,
    output_result: Optional[dict],
    run_status: str,
    execution_time: Optional[float],
) -> None:
    """写入 AI 运行记录

    日志写入失败不影响主流程；input_summary 已由调用方脱敏并截断，
    严禁在此传入完整简历明文。
    """
    try:
        log = models.AIRunLog(
            candidate_id=candidate_id,
            task_name=AI_TASK_NAME,
            input_summary=input_summary,
            output_result=output_result,
            run_status=run_status,
            prompt_version=PROMPT_VERSION,
            model_version=MODEL_VERSION,
            need_human_review=True,
            execution_time=execution_time,
        )
        db.add(log)
        db.commit()
    except Exception:
        db.rollback()


@router.post("/analyze")
async def analyze_candidate_endpoint(
    request: schemas.ScreeningRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_role(["HR"])),
):
    """触发AI分析，生成匹配结果（仅 HR）

    - 幂等：同一职位 + 同一候选人已有分析结果时返回 400
    - 兜底：AI 调用失败不返回 500，而是写入 FAIL 日志并返回降级结构
    - 限流：该接口消耗大模型额度，按用户限制每分钟调用次数
    """
    # 0. 限流校验（放在最前面，避免无效请求消耗后续资源）
    limit_by_user(current_user.id, "analyze", RATE_LIMIT_ANALYZE)

    # 1. 验证职位存在
    job = db.query(models.Job).filter(models.Job.id == request.job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="职位不存在")

    # 2. 验证候选人存在
    candidate = db.query(models.Candidate).filter(models.Candidate.id == request.candidate_id).first()
    if not candidate:
        raise HTTPException(status_code=404, detail="候选人不存在")

    # 3. 幂等校验：同一职位 + 同一候选人已有分析结果，拒绝重复提交
    existing = db.query(models.ScreeningResult).filter(
        models.ScreeningResult.job_id == request.job_id,
        models.ScreeningResult.candidate_id == request.candidate_id,
    ).first()
    if existing:
        raise HTTPException(
            status_code=400,
            detail="该候选人已存在分析结果，请勿重复提交",
        )

    candidate_id = candidate.id
    # 隐私保护：日志只保留脱敏且截断后的摘要（最多50字符）
    input_summary = build_input_summary(candidate.resume_text, 50)

    # 4. 更新状态为"分析中"
    candidate.status = "分析中"
    db.commit()

    started = time.perf_counter()
    try:
        # 5. 知识库检索（RAG增强）：构建企业岗位标准上下文
        knowledge_context = _build_knowledge_context(job.requirements, candidate.resume_text)
        # knowledge_used 判定：简历中命中知识库关键词才算真正用到
        knowledge_used = _is_resume_hit_knowledge_base(candidate.resume_text)

        # 6. 调用AI分析（内部会对简历做手机号/邮箱脱敏）
        ai_result = await analyze_candidate(
            job_requirements=job.requirements,
            resume_text=candidate.resume_text,
            knowledge_context=knowledge_context
        )
        execution_time = round(time.perf_counter() - started, 3)

        # 7. 保存结果到数据库
        result = models.ScreeningResult(
            job_id=request.job_id,
            candidate_id=request.candidate_id,
            matched=ai_result.get("matched", []),
            unmatched=ai_result.get("unmatched", []),
            insufficient=ai_result.get("insufficient", []),
            advantages=ai_result.get("advantages", ""),
            risks=ai_result.get("risks", ""),
            suggested_questions=ai_result.get("suggested_questions", []),
            suggest_next_step=ai_result.get("suggest_next_step", "建议人工复核"),
            need_human_review=True,
            ai_raw_response=str(ai_result),
            ai_mode=ai_result.get("ai_mode", "mock"),
            ai_error=ai_result.get("ai_error"),
            ai_model=ai_result.get("ai_model"),
            knowledge_used=knowledge_used
        )
        db.add(result)

        # 8. 同步 ai_result 里的 knowledge_used（影响 analyze 接口直接返回）
        ai_result["knowledge_used"] = knowledge_used

        # 9. 更新候选人状态为"已完成"
        candidate.status = "已完成"
        db.commit()
        db.refresh(result)

        # 10. 写入成功运行记录
        _write_ai_run_log(
            db, candidate_id, input_summary, ai_result, "SUCCESS", execution_time
        )

        # 11. 显式序列化返回（该接口无 response_model，需兼容降级结构）
        return schemas.ScreeningResultResponse.model_validate(result).model_dump(mode="json")

    except Exception as e:
        # 异常兜底：不返回 500，写 FAIL 日志并返回降级结构
        execution_time = round(time.perf_counter() - started, 3)
        err_msg = f"{type(e).__name__}: {e}"

        db.rollback()
        # 恢复候选人状态，避免卡在"分析中"
        try:
            db.query(models.Candidate).filter(models.Candidate.id == candidate_id).update(
                {"status": "待分析"}
            )
            db.commit()
        except Exception:
            db.rollback()

        # 隐私保护：失败日志同样只存脱敏摘要，不存简历明文
        _write_ai_run_log(
            db,
            candidate_id,
            input_summary,
            {"error": err_msg},
            "FAIL",
            execution_time,
        )
        print(f"[WARN] AI 分析失败，返回降级结构 -> {err_msg}")

        return {
            "status": "degraded",
            "message": "AI分析暂时不可用，请人工评估",
            "error": err_msg,
        }


@router.get("/results", response_model=List[schemas.ScreeningResultResponse])
def get_results(
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """获取所有筛选结果（需登录）"""
    return db.query(models.ScreeningResult).order_by(models.ScreeningResult.id.desc()).all()


@router.get("/results/{candidate_id}")
def get_result_by_candidate(
    candidate_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(get_current_user),
):
    """根据候选人ID获取最新筛选结果（需登录）"""
    result = db.query(models.ScreeningResult).filter(
        models.ScreeningResult.candidate_id == candidate_id
    ).order_by(models.ScreeningResult.id.desc()).first()
    if not result:
        raise HTTPException(status_code=404, detail="未找到该候选人的筛选结果")
    return result


def _write_review_log(
    db: Session,
    current_user: models.User,
    target_id: Optional[int],
    before_decision: Optional[str],
    after_decision: Optional[str],
    result: str,
    target_type: str = "candidate",
) -> None:
    """写入人工复核操作日志

    日志写入失败不能影响主流程，因此内部吞掉异常并回滚。
    """
    try:
        log = models.OperationLog(
            operator_id=current_user.id,
            operator_role=current_user.role,
            target_type=target_type,
            target_id=target_id,
            action="REVIEW_DECISION",
            before_value={"human_decision": before_decision},
            after_value={"human_decision": after_decision},
            result=result,
        )
        db.add(log)
        db.commit()
    except Exception:
        db.rollback()


@router.post("/review")
def submit_review(
    review: schemas.HumanReviewRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_role(["HR"])),
):
    """人工复核确认（仅 HR）

    成功与失败都会向 operation_logs 写入一条操作日志。
    """
    before_decision: Optional[str] = None
    candidate_id: Optional[int] = None

    try:
        # 1. 参数校验：decision 必须是 passed / pending / rejected
        if review.decision not in ALLOWED_DECISIONS:
            raise HTTPException(
                status_code=400,
                detail=f"decision 非法：{review.decision}，仅支持 {'/'.join(sorted(ALLOWED_DECISIONS))}",
            )

        # 2. 查询筛选结果
        result = db.query(models.ScreeningResult).filter(
            models.ScreeningResult.id == review.result_id
        ).first()
        if not result:
            raise HTTPException(status_code=404, detail="筛选结果不存在")

        candidate_id = result.candidate_id
        before_decision = result.human_decision

        # 3. 更新复核状态
        result.human_decision = review.decision
        result.human_comment = review.comment
        result.need_human_review = False
        db.commit()

        # 4. 记录成功日志
        _write_review_log(
            db, current_user, candidate_id, before_decision, review.decision, "SUCCESS"
        )

        return {"status": "success", "message": f"已确认：{review.decision}"}

    except HTTPException:
        # 参数校验失败 / 结果不存在：记录 FAIL 日志后原样抛出
        db.rollback()
        _write_review_log(
            db,
            current_user,
            candidate_id if candidate_id is not None else review.result_id,
            before_decision,
            review.decision,
            "FAIL",
            target_type="candidate" if candidate_id is not None else "screening_result",
        )
        raise

    except Exception as e:
        # 其他异常：记录 FAIL 日志并转为 500
        db.rollback()
        _write_review_log(
            db,
            current_user,
            candidate_id if candidate_id is not None else review.result_id,
            before_decision,
            review.decision,
            "FAIL",
            target_type="candidate" if candidate_id is not None else "screening_result",
        )
        raise HTTPException(status_code=500, detail=f"人工复核失败: {str(e)}") from e
