"""数据库体积快照（E5）

往 logs/db_health_snapshots.csv 追加一行/表，用于观察表增长趋势。
单独用 Python 实现的原因：PowerShell 5 在子进程里处理 mysql 客户端输出
（编码、换行、制表符拆分）很容易出错，Python 侧用 pymysql 更稳。

数据源：backend/.env 的 DATABASE_URL（应用账号即可，只读 information_schema）

用法：
    python db_health_snapshot.py [数据库名]
"""
import csv
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymysql

BACKEND_DIR = Path(__file__).resolve().parent.parent
CSV_PATH = BACKEND_DIR / "logs" / "db_health_snapshots.csv"
HEADER = ["snapshot_time", "db", "table", "est_rows", "total_mb"]


def load_database_url() -> str:
    """从 backend/.env 读取 DATABASE_URL（不读其他变量，避免误用生产密钥）"""
    env_file = BACKEND_DIR / ".env"
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip()
    sys.exit("backend/.env 中没有 DATABASE_URL，无法连接数据库")


def main() -> None:
    db_name = sys.argv[1] if len(sys.argv) > 1 else "recruitment"
    url = load_database_url()
    if not url.startswith("mysql"):
        print("当前 DATABASE_URL 不是 MySQL（可能是本地 SQLite），跳过体积快照")
        return

    parsed = urlparse(url)
    conn = pymysql.connect(
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=db_name,
        charset="utf8mb4",
        connect_timeout=5,
    )

    rows = []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT TABLE_NAME, TABLE_ROWS,
                   ROUND((DATA_LENGTH + INDEX_LENGTH) / 1024 / 1024, 3)
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME
            """,
            (db_name,),
        )
        rows = cur.fetchall()
    conn.close()

    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    is_new = not CSV_PATH.exists()

    with CSV_PATH.open("a", newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp)
        if is_new:
            writer.writerow(HEADER)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for table, est_rows, total_mb in rows:
            writer.writerow([stamp, db_name, table, est_rows or 0, total_mb or 0])

    print(f"已追加 {len(rows)} 行体积快照 → {CSV_PATH}")


if __name__ == "__main__":
    main()