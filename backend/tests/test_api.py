"""核心 API 自动化测试（必做项5）

覆盖：
1. 权限拦截：INTERVIEWER 调用写接口返回 403
2. 核心业务流程：USE_MOCK_AI=true 时 AI 分析正常返回
3. 异常兜底降级：MOCK_AI_FAILURE=true 时接口不崩、返回 degraded，并落 FAIL 日志

隔离策略：
- 每个测试使用独立的临时 SQLite 文件库（tmp_path），通过 FastAPI
  依赖覆盖（dependency_overrides）替换 get_db，不触碰业务库 recruitment.db。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests -v
"""
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# 保证可直接从 backend 目录运行 pytest
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import models  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services import ai_service  # noqa: E402


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    """构造隔离的测试环境：临时库 + 依赖覆盖 + 预置两个角色用户

    这几个用例验证的是「权限拦截与降级兜底」，沿用 X-User-Id 身份传递方式，
    所以显式把认证模式固定为 header，避免受 .env 中 AUTH_MODE=jwt 影响。
    """
    monkeypatch.setenv("AUTH_MODE", "header")

    # 限流是进程内单例，测试间清零，避免互相影响
    from app.rate_limit import reset_all as reset_rate_limit

    reset_rate_limit()
    db_path = tmp_path / "test_recruitment.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, bind=engine
    )
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # 预置用户：HR / INTERVIEWER
    db = TestingSessionLocal()
    hr = models.User(username="hr_test", display_name="测试HR", role="HR")
    interviewer = models.User(
        username="interviewer_test", display_name="测试面试官", role="INTERVIEWER"
    )
    db.add_all([hr, interviewer])
    db.commit()
    db.refresh(hr)
    db.refresh(interviewer)
    hr_id, interviewer_id = hr.id, interviewer.id
    db.close()

    client = TestClient(app)

    yield SimpleNamespace(
        client=client,
        hr_id=hr_id,
        interviewer_id=interviewer_id,
        Session=TestingSessionLocal,
    )

    app.dependency_overrides.clear()
    engine.dispose()


def _create_job(client: TestClient, hr_id: int):
    return client.post(
        "/api/jobs/",
        headers={"X-User-Id": str(hr_id)},
        json={
            "job_title": "AI应用开发工程师",
            "requirements": [
                {
                    "id": "r1",
                    "text": "具备完整 RAG 系统落地经验",
                    "type": "必须",
                    "keyword": "RAG",
                },
                {
                    "id": "r2",
                    "text": "熟悉 Python 工程化开发",
                    "type": "必须",
                    "keyword": "Python",
                },
            ],
        },
    )


def _create_candidate(client: TestClient, hr_id: int):
    return client.post(
        "/api/candidates/",
        headers={"X-User-Id": str(hr_id)},
        json={
            "name": "张三",
            "resume_text": "写过Python脚本，做过一个RAG Demo，调用了LangChain和大模型API。手机 13812341234，邮箱 zhangsan@example.com。",
        },
    )


# ---------------------------------------------------------------------------
# 用例 1：权限拦截
# ---------------------------------------------------------------------------
def test_interviewer_cannot_create_job(ctx):
    resp = ctx.client.post(
        "/api/jobs/",
        headers={"X-User-Id": str(ctx.interviewer_id)},
        json={
            "job_title": "越权创建的职位",
            "requirements": [
                {"id": "r1", "text": "任意要求", "type": "必须", "keyword": "任意"}
            ],
        },
    )

    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert "权限不足" in detail
    assert "INTERVIEWER" in detail


# ---------------------------------------------------------------------------
# 用例 2：核心业务流程（AI 正常）
# ---------------------------------------------------------------------------
def test_ai_analysis_success_with_mock(ctx, monkeypatch):
    # 强制开启 Mock 模式：环境变量 + 模块常量（常量在导入时已求值）
    monkeypatch.setenv("USE_MOCK_AI", "true")
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)
    monkeypatch.delenv("MOCK_AI_FAILURE", raising=False)

    job_resp = _create_job(ctx.client, ctx.hr_id)
    assert job_resp.status_code == 200, job_resp.text
    job_id = job_resp.json()["id"]

    cand_resp = _create_candidate(ctx.client, ctx.hr_id)
    assert cand_resp.status_code == 200, cand_resp.text
    candidate_id = cand_resp.json()["id"]

    analyze_resp = ctx.client.post(
        "/api/screening/analyze",
        headers={"X-User-Id": str(ctx.hr_id)},
        json={"job_id": job_id, "candidate_id": candidate_id},
    )

    assert analyze_resp.status_code == 200, analyze_resp.text
    body = analyze_resp.json()

    # 正常分析结果结构
    assert "matched" in body
    assert "unmatched" in body
    assert "insufficient" in body
    assert body["need_human_review"] is True
    assert body["ai_mode"] == "mock"
    assert body["candidate_id"] == candidate_id
    assert body["job_id"] == job_id


# ---------------------------------------------------------------------------
# 用例 3：异常兜底降级
# ---------------------------------------------------------------------------
def test_ai_failure_returns_degraded_and_logs_fail(ctx, monkeypatch):
    # 开启故障注入（ai_service 在调用时读取该环境变量）
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")

    job_resp = _create_job(ctx.client, ctx.hr_id)
    assert job_resp.status_code == 200, job_resp.text
    job_id = job_resp.json()["id"]

    cand_resp = _create_candidate(ctx.client, ctx.hr_id)
    assert cand_resp.status_code == 200, cand_resp.text
    candidate_id = cand_resp.json()["id"]

    analyze_resp = ctx.client.post(
        "/api/screening/analyze",
        headers={"X-User-Id": str(ctx.hr_id)},
        json={"job_id": job_id, "candidate_id": candidate_id},
    )

    # 关键：异常兜底后接口仍返回 200，不是 500
    assert analyze_resp.status_code == 200, analyze_resp.text
    body = analyze_resp.json()
    assert body["status"] == "degraded"
    assert "message" in body

    # 数据库应新增一条 FAIL 状态的 AIRunLog
    db = ctx.Session()
    try:
        log = (
            db.query(models.AIRunLog)
            .filter(models.AIRunLog.candidate_id == candidate_id)
            .order_by(models.AIRunLog.id.desc())
            .first()
        )
        assert log is not None, "未找到 AIRunLog 记录"
        assert log.run_status == "FAIL"
        assert log.task_name == "resume_screening"
        assert log.need_human_review is True
        assert log.prompt_version == "v1.0"
        assert log.model_version  # 动态取自 MODEL_NAME
        assert log.execution_time is not None
        # 隐私保护：日志摘要不含明文手机号/邮箱
        assert "13812341234" not in (log.input_summary or "")
        assert "zhangsan@example.com" not in (log.input_summary or "")
    finally:
        db.close()
