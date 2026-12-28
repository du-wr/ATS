"""密码哈希与 JWT（app/security.py）单元测试

覆盖点：
1. 密码哈希：bcrypt 格式、每次加盐结果不同、正确密码校验通过
2. 错误密码返回 False；哈希为空 / 格式非法时返回 False 而不是抛异常
3. token 签发与解析：sub 为字符串用户 ID、role 原样、有效期等于配置分钟数
4. 篡改 / 换密钥伪造 / 过期 token 全部被拒
5. 非 JWT 格式字符串被拒

隔离策略：
- 不连数据库、不联网；只调用 security 模块的纯函数；
- 用 monkeypatch 把 BCRYPT_COST 降到 4，避免每次哈希约 250ms 拖慢测试
  （只影响测试进程，不改业务代码）；
- 用 monkeypatch 注入测试专用 JWT_SECRET / JWT_EXPIRE_MINUTES，
  不依赖 .env 中的真实密钥，也不读取生产配置；
- 过期用例通过把有效期设为负数构造，不使用 sleep。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_security.py -v
"""
import os
import sys
from datetime import datetime, timezone

import jwt
import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import security  # noqa: E402

# 32 字节以上，避免 PyJWT 的 InsecureKeyLengthWarning
TEST_SECRET = "unit-test-secret-key-0123456789-abcdefghijklmnop"
TEST_PASSWORD = "Abc12345"


@pytest.fixture(autouse=True)
def fast_security_settings(monkeypatch):
    """降低 bcrypt 强度并注入测试密钥 / 有效期，保证用例快速且确定"""
    monkeypatch.setattr(security, "BCRYPT_COST", 4)
    monkeypatch.setattr(security, "JWT_SECRET", TEST_SECRET)
    monkeypatch.setattr(security, "JWT_EXPIRE_MINUTES", 120)


# ---------------------------------------------------------------------------
# 密码哈希
# ---------------------------------------------------------------------------
def test_hash_password_returns_bcrypt_hash():
    """哈希结果是 bcrypt 格式（60 字符、$2b$ 前缀），且不等于明文"""
    hashed = security.hash_password(TEST_PASSWORD)

    assert hashed.startswith("$2b$04$")
    assert len(hashed) == 60
    assert hashed != TEST_PASSWORD
    assert TEST_PASSWORD not in hashed


def test_hash_password_uses_random_salt():
    """同一明文两次哈希结果不同（随机盐），但都能校验通过"""
    first = security.hash_password(TEST_PASSWORD)
    second = security.hash_password(TEST_PASSWORD)

    assert first != second
    assert security.verify_password(TEST_PASSWORD, first) is True
    assert security.verify_password(TEST_PASSWORD, second) is True


def test_verify_password_accepts_correct_password():
    """正确密码校验返回 True"""
    hashed = security.hash_password(TEST_PASSWORD)
    assert security.verify_password(TEST_PASSWORD, hashed) is True


def test_verify_password_rejects_wrong_password():
    """错误密码（含大小写差异、多一位）返回 False"""
    hashed = security.hash_password(TEST_PASSWORD)

    assert security.verify_password("Abc123456", hashed) is False
    assert security.verify_password("abc12345", hashed) is False
    assert security.verify_password("", hashed) is False


def test_verify_password_handles_missing_or_broken_hash():
    """老数据没有密码、或库里哈希非法时返回 False，不抛异常"""
    assert security.verify_password(TEST_PASSWORD, None) is False
    assert security.verify_password(TEST_PASSWORD, "") is False
    # 非 bcrypt 格式的脏数据
    assert security.verify_password(TEST_PASSWORD, "not-a-bcrypt-hash") is False


# ---------------------------------------------------------------------------
# JWT 签发与解析
# ---------------------------------------------------------------------------
def test_create_and_decode_access_token():
    """签发的 token 可被解析，payload 只含 sub/role/iat/exp 且有效期正确"""
    token = security.create_access_token(user_id=42, role="HR")

    # 标准 JWT 三段式结构
    assert token.count(".") == 2

    payload = security.decode_access_token(token)

    assert set(payload) == {"sub", "role", "iat", "exp"}
    # sub 必须是字符串，符合 JWT 规范
    assert payload["sub"] == "42"
    assert payload["role"] == "HR"
    assert payload["exp"] - payload["iat"] == 120 * 60
    # iat 应接近当前时间（允许 10 秒误差，避免时钟抖动导致用例不稳定）
    assert abs(payload["iat"] - datetime.now(timezone.utc).timestamp()) < 10


def test_token_rejects_signature_from_other_secret():
    """用其它密钥伪造的 token 被拒（InvalidSignatureError）"""
    forged = jwt.encode({"sub": "42", "role": "HR"}, "another-secret-key-for-forgery-test", algorithm="HS256")

    with pytest.raises(jwt.InvalidSignatureError):
        security.decode_access_token(forged)


def test_token_rejects_tampered_payload():
    """篡改 payload 但沿用原签名，签名校验失败"""
    token = security.create_access_token(user_id=42, role="HR")
    header, payload, signature = token.split(".")

    # 把 role 从 HR 改成 ADMIN（payload 变了，签名没变）
    tampered_payload = jwt.encode(
        {"sub": "42", "role": "ADMIN"}, TEST_SECRET, algorithm="HS256"
    ).split(".")[1]
    tampered = f"{header}.{tampered_payload}.{signature}"
    assert tampered_payload != payload

    with pytest.raises(jwt.InvalidSignatureError):
        security.decode_access_token(tampered)


def test_expired_token_rejected(monkeypatch):
    """过期 token 被拒（ExpiredSignatureError）"""
    monkeypatch.setattr(security, "JWT_EXPIRE_MINUTES", -1)
    expired = security.create_access_token(user_id=42, role="HR")

    with pytest.raises(jwt.ExpiredSignatureError):
        security.decode_access_token(expired)


def test_garbage_token_rejected():
    """随机字符串 / 空串不是合法 JWT，解析抛 InvalidTokenError"""
    for bad in ("not-a-token", "a.b.c", ""):
        with pytest.raises(jwt.InvalidTokenError):
            security.decode_access_token(bad)