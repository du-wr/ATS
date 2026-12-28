"""上传安全校验（app/upload_guard.py）单元测试

覆盖点：
1. 扩展名提取与大小写归一
2. 文件名清理（去路径、去控制字符、空名兜底）
3. 文件头魔数校验：8 类白名单格式的合法头均通过，伪装文件被拒
4. validate_upload：白名单外扩展名 400、内容与扩展名不一致 400、合法文件返回小写扩展名
5. read_limited：分块读取正常、超限 413、空文件 400

隔离策略：
不读写磁盘、不连数据库、不联网；上传内容用内存 BytesIO 构造，
异步函数用 asyncio.run 直接驱动，不使用真实 sleep。
断言全部比对具体的状态码 / detail 文案 / 返回值。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_upload_guard.py -v
"""
import asyncio
import os
import sys
from io import BytesIO

import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import upload_guard  # noqa: E402


def _upload(content: bytes, filename: str = "resume.pdf") -> UploadFile:
    """构造内存版 UploadFile，等价于一次真实上传但完全不落盘"""
    return UploadFile(file=BytesIO(content), filename=filename)


# ---------------------------------------------------------------------------
# 扩展名
# ---------------------------------------------------------------------------
def test_get_extension_lowercases():
    """扩展名统一转小写"""
    assert upload_guard.get_extension("Resume.PDF") == ".pdf"
    assert upload_guard.get_extension("a.JpEg") == ".jpeg"


def test_get_extension_edge_cases():
    """无扩展名 / 空名 / None 返回空字符串，多段后缀只取最后一段"""
    assert upload_guard.get_extension("noext") == ""
    assert upload_guard.get_extension("") == ""
    assert upload_guard.get_extension(None) == ""
    assert upload_guard.get_extension("a.tar.gz") == ".gz"


# ---------------------------------------------------------------------------
# 文件名清理
# ---------------------------------------------------------------------------
def test_sanitize_filename_strips_windows_fakepath():
    """浏览器的 fakepath（反斜杠）与 Unix 路径都要被去掉"""
    assert upload_guard.sanitize_filename("C:\\fakepath\\简历.pdf") == "简历.pdf"
    assert upload_guard.sanitize_filename("/tmp/ubuntu/a.png") == "a.png"


def test_sanitize_filename_removes_control_chars():
    """控制字符被剔除，避免日志注入换行"""
    assert upload_guard.sanitize_filename("x\nY.pdf") == "xY.pdf"
    assert upload_guard.sanitize_filename("a\tb.pdf") == "ab.pdf"


def test_sanitize_filename_falls_back_to_unknown():
    """None / 空串 / 纯空白统统兜底为 unknown，并去掉首尾空格"""
    assert upload_guard.sanitize_filename(None) == "unknown"
    assert upload_guard.sanitize_filename("") == "unknown"
    assert upload_guard.sanitize_filename("   ") == "unknown"
    assert upload_guard.sanitize_filename("  b.pdf  ") == "b.pdf"


# ---------------------------------------------------------------------------
# 魔数校验
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ext", "content"),
    [
        (".pdf", b"%PDF-1.7 test"),
        (".docx", b"PK\x03\x04rest-of-zip"),
        (".png", b"\x89PNG\r\n\x1a\nxxxx"),
        (".jpg", b"\xff\xd8\xff\xe0xxxx"),
        (".jpeg", b"\xff\xd8\xff\xe0xxxx"),
        (".bmp", b"BMxxxx"),
        (".webp", b"RIFF\x00\x00\x00\x00WEBPVP8 "),
        (".tif", b"II*\x00xxxx"),
        (".tiff", b"MM\x00*xxxx"),
    ],
)
def test_match_magic_accepts_valid_headers(ext, content):
    """白名单内 8 类格式的合法文件头全部通过"""
    assert upload_guard._match_magic(content, ext) is True


def test_match_magic_rejects_mismatched_content():
    """伪装文件：内容与扩展名不一致时一律拒绝"""
    # exe 改名成 pdf
    assert upload_guard._match_magic(b"MZ\x90\x00", ".pdf") is False
    # 文本文件改名成 png
    assert upload_guard._match_magic(b"hello world", ".png") is False
    # webp 需要完整 12 字节头，截断后不通过
    assert upload_guard._match_magic(b"RIFFWEBP", ".webp") is False


def test_match_magic_unknown_extension_returns_false():
    """不在白名单分支里的扩展名直接返回 False"""
    assert upload_guard._match_magic(b"%PDF-1.7", ".txt") is False


# ---------------------------------------------------------------------------
# validate_upload
# ---------------------------------------------------------------------------
def test_validate_upload_returns_lowercase_extension():
    """合法文件通过校验，并返回小写扩展名（大小写不敏感）"""
    assert upload_guard.validate_upload("resume.pdf", b"%PDF-1.4 content") == ".pdf"
    assert upload_guard.validate_upload("RESUME.PDF", b"%PDF-1.4 content") == ".pdf"
    assert upload_guard.validate_upload("photo.PNG", b"\x89PNG\r\n\x1a\nxx") == ".png"


def test_validate_upload_rejects_disallowed_extension():
    """白名单外扩展名返回 400，提示里列出支持的格式"""
    with pytest.raises(HTTPException) as excinfo:
        upload_guard.validate_upload("virus.exe", b"MZ\x90\x00")

    err = excinfo.value
    assert err.status_code == 400
    assert err.detail.startswith("不支持的文件格式：.exe")
    assert ".pdf" in err.detail


def test_validate_upload_rejects_missing_filename():
    """文件名为 None 时按未知格式拒绝，而不是崩溃"""
    with pytest.raises(HTTPException) as excinfo:
        upload_guard.validate_upload(None, b"%PDF-1.4")

    err = excinfo.value
    assert err.status_code == 400
    assert "不支持的文件格式：未知" in err.detail


def test_validate_upload_rejects_fake_pdf():
    """把 exe 改名成 .pdf 必须被魔数校验拦下（400）"""
    with pytest.raises(HTTPException) as excinfo:
        upload_guard.validate_upload("resume.pdf", b"MZ\x90\x00fake")

    err = excinfo.value
    assert err.status_code == 400
    assert err.detail == "文件内容与扩展名不一致（.pdf），请确认文件是否损坏或扩展名是否被修改"


# ---------------------------------------------------------------------------
# read_limited
# ---------------------------------------------------------------------------
def test_read_limited_returns_full_content():
    """未超限时完整读取，内容与原始字节一致"""
    payload = b"%PDF-1.4" + b"a" * 1000

    content = asyncio.run(upload_guard.read_limited(_upload(payload)))

    assert content == payload


def test_read_limited_raises_413_when_over_limit():
    """累计超过 limit 立即中止，返回 413 并提示具体上限"""
    over = b"a" * (1024 * 1024 + 1)  # 1MB + 1 字节

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(upload_guard.read_limited(_upload(over), limit=1024 * 1024))

    err = excinfo.value
    assert err.status_code == 413
    assert err.detail == "文件超过 1MB 限制"


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (10 * 1024 * 1024, "10MB"),
        (1024 * 1024, "1MB"),
        (3 * 1024 * 1024, "3MB"),
        (512 * 1024, "512KB"),
        (1536, "2KB"),  # 1.5KB 向上取整，避免提示成 1KB 让人以为还有余量
        (1024, "1KB"),
        (100, "100 字节"),
    ],
)
def test_format_limit_makes_human_readable_text(limit, expected):
    """限额文案：≥1MB 用 MB，<1MB 用 KB / 字节

    修复前固定整除成 MB，512KB 会显示成「文件超过 0MB 限制」。
    """
    assert upload_guard._format_limit(limit) == expected


def test_read_limited_413_detail_never_says_zero_mb():
    """小于 1MB 的限额不能提示成「0MB」，必须给出真实上限"""
    over = b"a" * (1024 + 1)  # 1KB + 1 字节

    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(upload_guard.read_limited(_upload(over), limit=1024))

    assert excinfo.value.status_code == 413
    assert excinfo.value.detail == "文件超过 1KB 限制"
    assert "0MB" not in excinfo.value.detail


def test_read_limited_raises_400_when_empty():
    """空文件返回 400，避免后续解析拿到空内容"""
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(upload_guard.read_limited(_upload(b"")))

    err = excinfo.value
    assert err.status_code == 400
    assert err.detail == "上传文件为空"