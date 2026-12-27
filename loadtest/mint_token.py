"""生成压测用 JWT（E3）

从 backend/.env 读取 JWT_SECRET，用 HR 用户身份签发一枚 2 小时有效的令牌。
令牌只在压测脚本内部通过环境变量传递，不打印、不落盘。

用法：python mint_token.py [userId]
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt

backend_dir = Path(__file__).resolve().parent.parent / "backend"
secret = ""
for line in (backend_dir / ".env").read_text(encoding="utf-8").splitlines():
    if line.startswith("JWT_SECRET="):
        secret = line.split("=", 1)[1].strip()
        break

if not secret:
    sys.exit("backend/.env 中缺少 JWT_SECRET，无法签发压测令牌")

user_id = sys.argv[1] if len(sys.argv) > 1 else "1"
now = datetime.now(timezone.utc)
token = jwt.encode(
    {"sub": str(user_id), "role": "HR", "iat": now, "exp": now + timedelta(hours=2)},
    secret,
    algorithm="HS256",
)
print(token)