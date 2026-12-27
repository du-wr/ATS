"""初始化或重置系统账号

用途：
    改造前用户表没有密码字段，无法用密码登录。
    本脚本用于创建初始管理员，或给已有账号重置密码。

用法（交互式，推荐）：
    cd backend
    .\\venv\\Scripts\\python.exe scripts\\init_admin.py

用法（非交互，用于容器/自动化部署）：
    .\\venv\\Scripts\\python.exe scripts\\init_admin.py --username hr01 --password "Abc12345" --role HR

安全提示：
    --password 参数会留在命令历史与进程列表中，
    仅建议在一次性初始化脚本或容器 entrypoint 中使用。
"""
import argparse
import getpass
import os
import sys

# 保证从任意目录执行都能导入 app 包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal, Base, engine
from app import models  # noqa: F401  # 导入以注册 ORM 模型
from app.security import hash_password, validate_password_strength


def _prompt_password() -> str:
    """交互式输入密码，两次确认，输入不回显"""
    while True:
        pwd = getpass.getpass("请输入密码（至少 8 位，含字母和数字）: ")
        try:
            validate_password_strength(pwd)
        except ValueError as exc:
            print(f"  密码不符合要求：{exc}")
            continue

        confirm = getpass.getpass("请再次输入密码: ")
        if pwd != confirm:
            print("  两次输入不一致，请重新输入")
            continue
        return pwd


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化或重置账号")
    parser.add_argument("--username", help="用户名；不传则交互式输入")
    parser.add_argument("--password", help="密码；不传则交互式输入（更安全）")
    parser.add_argument("--role", default="HR", choices=["HR", "INTERVIEWER"], help="角色，默认 HR")
    parser.add_argument("--display-name", default=None, help="显示名称")
    args = parser.parse_args()

    # 确保表结构存在（新库首次运行时很有用）
    Base.metadata.create_all(bind=engine)

    username = args.username or input("用户名: ").strip()
    if not username:
        print("用户名不能为空")
        sys.exit(1)

    if args.password:
        try:
            validate_password_strength(args.password)
        except ValueError as exc:
            print(f"密码不符合要求：{exc}")
            sys.exit(1)
        password = args.password
    else:
        password = _prompt_password()

    db = SessionLocal()
    try:
        user = db.query(models.User).filter(models.User.username == username).first()

        if user:
            # 已存在：重置密码并同步角色
            user.password_hash = hash_password(password)
            user.role = args.role
            user.is_active = True
            if args.display_name:
                user.display_name = args.display_name
            db.commit()
            print(f"已重置账号 {username} 的密码（角色：{args.role}，已启用）")
        else:
            new_user = models.User(
                username=username,
                display_name=args.display_name or username,
                role=args.role,
                password_hash=hash_password(password),
                is_active=True,
            )
            db.add(new_user)
            db.commit()
            db.refresh(new_user)
            print(f"已创建账号 {username}（ID={new_user.id}，角色：{args.role}）")

        print("现在可以用该账号登录：POST /api/auth/login")
    finally:
        db.close()


if __name__ == "__main__":
    main()