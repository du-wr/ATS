"""上传文件安全校验

解决三个问题：
1. 前端 accept 与大小提示都只是"建议"，服务端必须自己强制限制，
   否则超大文件会把内存撑爆（UploadFile.read() 会整体读入内存）；
2. 只校验扩展名不够，把 .exe 改名成 .pdf 就能绕过，
   必须同时校验文件头魔数（magic number）；
3. 文件名可能带路径分隔符或控制字符，写日志前需要清理。

设计取舍：
- 只做白名单校验，不做内容深度扫描（不在本阶段范围）；
- 魔数不匹配即拒绝，给出明确提示，便于用户换文件重试。
"""
import os

from fastapi import HTTPException, UploadFile

from app.config import MAX_UPLOAD_MB

# 单文件大小上限（字节）
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# 允许的扩展名
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}

# 分块读取大小（256KB），兼顾内存与系统调用次数
_CHUNK_SIZE = 1024 * 256


def sanitize_filename(filename: str | None) -> str:
    """清理文件名，仅用于日志与提示

    去掉路径部分与控制字符，避免日志被注入换行。
    注意：浏览器的 fakepath 是 Windows 反斜杠形式，
    os.path.basename 在非 Windows 平台不识别，所以先统一替换。
    """
    name = os.path.basename((filename or "unknown").replace("\\", "/"))
    return "".join(ch for ch in name if ch.isprintable()).strip() or "unknown"


def get_extension(filename: str | None) -> str:
    """取小写扩展名"""
    _, ext = os.path.splitext(filename or "")
    return ext.lower()


def _format_limit(limit: int) -> str:
    """把字节上限格式化成给人看的文案

    修复背景：原先固定用 `limit // 1024 // 1024` 取 MB，
    限额小于 1MB 时会被整除成 0，提示变成「文件超过 0MB 限制」，
    用户完全不知道真实上限（生产默认 10MB，只有调小限额做测试时才会踩到）。
    """
    if limit >= 1024 * 1024:
        return f"{limit // (1024 * 1024)}MB"
    if limit >= 1024:
        # 向上取整：1.5KB 说成 2KB 比说成 1KB 更安全，不会让人误以为还有余量
        return f"{(limit + 1023) // 1024}KB"
    return f"{limit} 字节"


async def read_limited(file: UploadFile, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    """分块读取上传内容，累计超限立即中止

    相比 file.read()，这样不会在超限时先把整个文件读进内存。
    """
    chunks: list[bytes] = []
    total = 0

    while True:
        chunk = await file.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=413,
                detail=f"文件超过 {_format_limit(limit)} 限制",
            )
        chunks.append(chunk)

    if total == 0:
        raise HTTPException(status_code=400, detail="上传文件为空")

    return b"".join(chunks)


def _match_magic(content: bytes, ext: str) -> bool:
    """校验文件头与扩展名是否一致"""
    head = content[:16]

    if ext == ".pdf":
        return head.startswith(b"%PDF")
    if ext == ".docx":
        # docx 本质是 zip 包
        return head.startswith(b"PK\x03\x04")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".bmp":
        return head.startswith(b"BM")
    if ext == ".webp":
        # RIFF....WEBP
        return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    if ext in (".tif", ".tiff"):
        return head[:4] in (b"II*\x00", b"MM\x00*")

    return False


def validate_upload(filename: str | None, content: bytes) -> str:
    """校验扩展名与文件头，通过则返回小写扩展名

    校验失败抛 400/413，由 FastAPI 统一转成 JSON 错误响应。
    """
    ext = get_extension(filename)

    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"不支持的文件格式：{ext or '未知'}，"
                f"仅支持 {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            ),
        )

    if not _match_magic(content, ext):
        raise HTTPException(
            status_code=400,
            detail=(
                f"文件内容与扩展名不一致（{ext}），"
                f"请确认文件是否损坏或扩展名是否被修改"
            ),
        )

    return ext