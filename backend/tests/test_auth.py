"""JWT 认证与安全加固的自动化测试

覆盖：
1. 正确账号密码 → 拿到 token，且 token 可访问受保护接口
2. 不带 token → 401
3. 密码错误 → 401（提示不泄露用户是否存在）
4. 伪造/篡改 token → 401
5. 停用账号 → 拒绝登录
6. 登录接口限流 → 超过阈值返回 429

隔离策略与 test_api.py 一致：临时 SQLite 文件库 + dependency_overrides，
不触碰业务库 recruitment.db。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_auth.py -v
"""
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import models, security  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.rate_limit import reset_all as reset_rate_limit  # noqa: E402

TEST_SECRET = "unit-test-secret-key-do-not-use-in-production"
TEST_PASSWORD = "Abc12345"


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    """构造隔离环境：临时库 + JWT 模式 + 预置带密码用户"""
    db_path = tmp_path / "test_auth.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # 切换到 JWT 模式，并注入测试密钥（security 模块内运行时读取该变量）
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setattr(security, "JWT_SECRET", TEST_SECRET)
    # 限流是进程内单例，测试间必须清零，否则会互相影响
    reset_rate_limit()

    pwd_hash = security.hash_password(TEST_PASSWORD)

    db = TestingSessionLocal()
    hr = models.User(
        username="hr_jwt", display_name="JWT测试HR", role="HR",
        password_hash=pwd_hash, is_active=True,
    )
    interviewer = models.User(
        username="iv_jwt", display_name="JWT测试面试官", role="INTERVIEWER",
        password_hash=pwd_hash, is_active=True,
    )
    disabled = models.User(
        username="disabled_user", display_name="停用账号", role="HR",
        password_hash=pwd_hash, is_active=False,
    )
    db.add_all([hr, interviewer, disabled])
    db.commit()
    db.refresh(hr)
    db.refresh(interviewer)
    db.refresh(disabled)
    ids = SimpleNamespace(hr=hr.id, interviewer=interviewer.id, disabled=disabled.id)
    db.close()

    client = TestClient(app)

    yield SimpleNamespace(client=client, ids=ids, Session=TestingSessionLocal)

    app.dependency_overrides.clear()
    engine.dispose()


def _login(client: TestClient, username: str, password: str = TEST_PASSWORD):
    return client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )


def test_login_success_and_token_can_access(ctx):
    """正确密码登录成功，且 token 能访问受保护接口"""
    resp = _login(ctx.client, "hr_jwt")
    assert resp.status_code == 200, resp.text

    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["expires_in"] > 0
    assert body["user"]["username"] == "hr_jwt"
    assert body["user"]["role"] == "HR"
    # 响应里绝对不能出现密码哈希
    assert "password" not in resp.text.lower()

    token = body["access_token"]
    jobs_resp = ctx.client.get("/api/jobs/", headers={"Authorization": f"Bearer {token}"})
    assert jobs_resp.status_code == 200, jobs_resp.text

    me_resp = ctx.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200, me_resp.text
    assert me_resp.json()["username"] == "hr_jwt"


def test_access_without_token_returns_401(ctx):
    """不带 token 访问受保护接口应 401"""
    resp = ctx.client.get("/api/jobs/")
    assert resp.status_code == 401, resp.text
    assert "登录" in resp.json()["detail"]


def test_wrong_password_returns_401(ctx):
    """密码错误返回 401，且提示与"用户不存在"一致，避免枚举用户名"""
    wrong_pwd = _login(ctx.client, "hr_jwt", "WrongPass123")
    assert wrong_pwd.status_code == 401

    no_user = _login(ctx.client, "not_exist_user")
    assert no_user.status_code == 401

    # 两种情况的提示必须完全相同
    assert wrong_pwd.json()["detail"] == no_user.json()["detail"] == "用户名或密码错误"


def test_tampered_token_returns_401(ctx):
    """篡改 token 签名应 401"""
    token = _login(ctx.client, "hr_jwt").json()["access_token"]
    tampered = token[:-4] + ("aaaa" if not token.endswith("aaaa") else "bbbb")

    resp = ctx.client.get("/api/jobs/", headers={"Authorization": f"Bearer {tampered}"})
    assert resp.status_code == 401, resp.text


def test_disabled_account_cannot_login(ctx):
    """停用账号即使密码正确也拒绝登录"""
    resp = _login(ctx.client, "disabled_user")
    assert resp.status_code == 403, resp.text
    assert "禁用" in resp.json()["detail"]


def test_interviewer_token_cannot_write(ctx):
    """INTERVIEWER 用合法 token 调写接口仍应 403（认证通过但授权失败）"""
    token = _login(ctx.client, "iv_jwt").json()["access_token"]
    resp = ctx.client.post(
        "/api/jobs/",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "job_title": "越权职位",
            "requirements": [{"id": "r1", "text": "任意", "type": "必须", "keyword": "x"}],
        },
    )
    assert resp.status_code == 403, resp.text
    assert "权限不足" in resp.json()["detail"]


def test_login_rate_limited(ctx):
    """登录接口按 IP 限流，超过阈值返回 429

    限额取自 config，自适应环境变量配置，避免硬编码导致测试脆弱。
    """
    from app.config import RATE_LIMIT_LOGIN

    # 前 N 次允许（密码错误也计入次数）
    for i in range(RATE_LIMIT_LOGIN):
        resp = _login(ctx.client, "hr_jwt", f"bad{i}")
        assert resp.status_code == 401, resp.text

    # 第 N+1 次被限流
    blocked = _login(ctx.client, "hr_jwt", "bad_over")
    assert blocked.status_code == 429, blocked.text
    assert "Retry-After" in blocked.headers