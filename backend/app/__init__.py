# app 包初始化文件

# 关键：在任何子模块读取 os.getenv 之前，先把 .env 加载进进程环境。
#
# 为什么放在这里：
# config / database 等模块都在导入时读取环境变量（模块级常量），
# 而 Python 会先执行包的 __init__.py 再执行子模块，
# 因此在这里调用 load_dotenv 能保证所有模块都拿到 .env 的值。
#
# 改造前 load_dotenv 只在 ai_service 里调用，导致 config 在它之前导入时
# 读不到 JWT_SECRET（表现为登录 500：HMAC key must not be empty）。
from dotenv import load_dotenv

load_dotenv()