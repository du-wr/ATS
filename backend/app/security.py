"""安全工具：密码哈希与 JWT 签发校验

说明：
1. 密码用 bcrypt 哈希存储，自带随机盐，数据库泄露也无法反推明文；
2. JWT 用 HS256 对称签名，密钥从环境变量读取（见 config.py）；
3. 校验函数统一「返回 False / 抛异常」而不是让底层库异常穿透，
   由上层统一转成 401，避免把内部细节暴露给前端。
"""
import re
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.config import BCRYPT_COST, JWT_ALGORITHM, JWT_EXPIRE_MINUTES, JWT_SECRET


def hash_password(plain: str) -> str:
    """生成密码哈希（bcrypt 自动生成随机盐）"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(BCRYPT_COST)).decode("utf-8")


def verify_password(plain: str, hashed: str | None) -> bool:
    """校验密码

    hashed 为 None 或格式非法时返回 False，不抛异常。
    这样老数据（没有密码的用户）登录会得到"用户名或密码错误"，
    而不是 500。
    """
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def validate_password_strength(plain: str) -> None:
    """校验密码强度，不符合时抛 ValueError

    规则：至少 8 位，且必须同时包含字母和数字。
    只做必要约束，不强制大小写与特殊符号（避免影响用户体验）。
    """
    if not plain or len(plain) < 8:
        raise ValueError("密码长度至少 8 位")
    if not re.search(r"[A-Za-z]", plain):
        raise ValueError("密码必须包含字母")
    if not re.search(r"\d", plain):
        raise ValueError("密码必须包含数字")


def create_access_token(user_id: int, role: str) -> str:
    """签发访问令牌

    payload 只放最小必要信息：用户ID、角色、签发/过期时间。
    不放用户名等可变更信息，避免 token 与数据库不一致。
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """解析访问令牌

    过期、签名错误、格式非法都会抛 jwt 异常，
    由 deps.get_current_user 统一转成 401。
    """
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])