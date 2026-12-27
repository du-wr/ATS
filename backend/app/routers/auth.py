"""认证接口：登录、当前用户、修改密码

安全设计要点：
1. 登录按 IP 限流，防暴力破解；
2. 「用户不存在」与「密码错误」返回同一提示，避免攻击者枚举有效用户名；
3. 停用账号直接拒绝；
4. 密码强度在修改时校验，不在登录时校验（登录只做比对）。
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import JWT_EXPIRE_MINUTES, RATE_LIMIT_LOGIN
from app.database import get_db
from app.deps import get_current_user
from app.rate_limit import limit_by_ip
from app.security import (
    create_access_token,
    hash_password,
    validate_password_strength,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _utc_now_naive() -> datetime:
    """返回不带时区信息的 UTC 时间

    SQLite 与 MySQL 的 DATETIME 都不保存时区，
    统一存 naive UTC 可避免"读出来差 8 小时"的问题。
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


@router.post("/login", response_model=schemas.TokenResponse)
def login(
    req: schemas.LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """用户名密码登录，成功返回 JWT"""
    limit_by_ip(request, "login", RATE_LIMIT_LOGIN)

    user = db.query(models.User).filter(models.User.username == req.username).first()

    # 用户不存在与密码错误共用同一提示，防止用户名探测
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")

    user.last_login_at = _utc_now_naive()
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, user.role)
    return schemas.TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in=JWT_EXPIRE_MINUTES * 60,
        user=schemas.UserResponse.model_validate(user),
    )


@router.get("/me", response_model=schemas.UserResponse)
def read_me(current_user: models.User = Depends(get_current_user)):
    """返回当前登录用户信息

    前端启动时用它校验本地 token 是否仍然有效，
    失效则自动跳转登录页。
    """
    return current_user


@router.post("/change-password")
def change_password(
    req: schemas.ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """修改自己的密码（必须提供旧密码）"""
    if not verify_password(req.old_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="原密码不正确")

    try:
        validate_password_strength(req.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if req.old_password == req.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与原密码相同")

    current_user.password_hash = hash_password(req.new_password)
    db.commit()
    return {"status": "success", "message": "密码已更新，请用新密码重新登录"}