"""认证与权限依赖

两种认证模式（由 config.AUTH_MODE 控制）：

1. jwt（生产推荐）
   前端登录后拿到 token，每次请求带 Authorization: Bearer <token>。
   后端验签 → 取出用户ID → 查库校验。

2. header（开发/演示，保持向后兼容）
   前端通过请求头 X-User-Id 传递当前用户ID。
   注意：该头可被任意伪造，生产环境已被 config.validate_required_env 强制禁用。

角色约定：
    HR          全部权限（查看 + 修改 + 触发AI + 人工复核）
    INTERVIEWER 只读权限（仅 GET）
"""
import jwt as pyjwt
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app import models
from app.config import get_auth_mode
from app.database import get_db
from app.security import decode_access_token

ROLE_HR = "HR"
ROLE_INTERVIEWER = "INTERVIEWER"
VALID_ROLES = (ROLE_HR, ROLE_INTERVIEWER)


def _resolve_user_id_from_token(authorization: str | None) -> int:
    """从 Authorization 头解析出用户ID

    任何异常都转成 401，并区分「未登录」「已过期」「令牌无效」三种提示，
    便于前端做出不同反应（跳登录页 / 静默刷新 / 提示重新登录）。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="未提供认证令牌，请先登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = decode_access_token(token)
        return int(payload["sub"])
    except pyjwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=401,
            detail="登录已过期，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (pyjwt.InvalidTokenError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=401,
            detail="认证令牌无效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def get_current_user(
    request: Request,
    authorization: str | None = Header(None, alias="Authorization", description="Bearer 令牌"),
    x_user_id: int | None = Header(None, alias="X-User-Id", description="当前操作用户ID（仅开发模式）"),
    db: Session = Depends(get_db),
) -> models.User:
    """获取当前用户

    jwt 模式：解析 Bearer 令牌；header 模式：沿用 X-User-Id。
    用户不存在、角色非法、账号被禁用时拒绝访问。
    """
    if get_auth_mode() == "jwt":
        user_id = _resolve_user_id_from_token(authorization)
    else:
        # 开发模式：保持改造前的行为与提示文案，避免影响已有调试脚本
        if x_user_id is None:
            raise HTTPException(
                status_code=403,
                detail="未提供 X-User-Id 请求头，无法识别当前用户",
            )
        user_id = x_user_id

    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        if get_auth_mode() == "jwt":
            # 令牌有效但用户已被删除，提示重新登录（而不是让人误以为密码错了）
            raise HTTPException(status_code=401, detail="用户不存在或已失效，请重新登录")
        raise HTTPException(
            status_code=403,
            detail=f"当前用户不存在或已失效（X-User-Id={user_id}），请检查用户配置",
        )

    # 账号停用校验：新增字段，老数据默认 True 不受影响
    if getattr(user, "is_active", True) is False:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")

    if (user.role or "").upper() not in VALID_ROLES:
        raise HTTPException(
            status_code=403,
            detail=f"当前用户角色非法：{user.role}，仅支持 {'/'.join(VALID_ROLES)}",
        )

    # 写入请求状态，供访问日志记录「哪个用户调用了哪个接口」
    # 未通过鉴权的请求不会有这一步，日志里 user_id 为空
    request.state.user_id = user.id
    return user


def require_role(allowed_roles: list[str]):
    """生成角色校验依赖

    用法：
        @router.post("/xxx", dependencies=[Depends(require_role(["HR"]))])

    角色不在 allowed_roles 中时返回 403。
    """
    normalized = {str(r).upper() for r in allowed_roles}

    def _checker(current_user: models.User = Depends(get_current_user)) -> models.User:
        role = (current_user.role or "").upper()
        if role not in normalized:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"权限不足：当前角色 {current_user.role} 无权执行此操作，"
                    f"仅允许 {'/'.join(sorted(normalized))}"
                ),
            )
        return current_user

    return _checker