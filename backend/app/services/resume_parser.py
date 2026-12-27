"""简历文件解析服务：PDF / Word / 图片 统一转为纯文本

设计要点：
1. 按扩展名分发到不同解析器，未支持的格式直接拒绝并给出明确提示；
2. OCR 引擎懒加载，避免服务启动时就加载 ONNX 模型拖慢启动速度；
3. 依赖缺失或解析失败都不抛异常，统一返回 warnings/error 由调用方展示；
4. 只提取文本，不落盘原始文件（符合现有隐私保护基调）。
"""
import io
import os
from typing import Any, Dict, List, Optional, Tuple

# 允许上传的最大文件大小（10MB）
MAX_FILE_SIZE = 10 * 1024 * 1024

# 扩展名白名单
PDF_EXTS = {".pdf"}
DOCX_EXTS = {".docx"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
# 旧版 Word 格式（二进制 .doc）无法用 python-docx 解析，单独识别后提示用户转换
LEGACY_DOC_EXTS = {".doc"}

SUPPORTED_EXTS = PDF_EXTS | DOCX_EXTS | IMAGE_EXTS

# 文本过短时视为解析异常（正常简历远大于该长度）
MIN_MEANINGFUL_LENGTH = 20

# OCR 引擎单例与初始化失败原因缓存
_ocr_engine: Optional[Any] = None
_ocr_error: Optional[str] = None


def _get_ocr_engine() -> Optional[Any]:
    """懒加载本地 OCR 引擎（首次调用才初始化 ONNX 模型）"""
    global _ocr_engine, _ocr_error
    if _ocr_engine is not None:
        return _ocr_engine
    if _ocr_error is not None:
        return None
    try:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_engine = RapidOCR()
        return _ocr_engine
    except Exception as e:  # 依赖缺失、模型文件损坏等
        _ocr_error = f"{type(e).__name__}: {e}"
        return None


def _ocr_pdf_pages(content: bytes, max_pages: int = 2) -> Tuple[str, List[str]]:
    """扫描版 PDF 兜底：把前几页渲染成图片后走本地 OCR

    真实简历中有大量"扫描/拍照后转成的 PDF"，它们没有文本层，
    直接用 pypdf 提取会得到空字符串，因此需要渲染成图片再识别。
    """
    warnings: List[str] = []
    try:
        import fitz  # PyMuPDF
    except Exception as e:
        return "", [f"扫描件识别不可用（缺少 PyMuPDF）：{type(e).__name__}: {e}"]

    try:
        document = fitz.open(stream=content, filetype="pdf")
    except Exception as e:
        return "", [f"扫描件渲染失败：{type(e).__name__}: {e}"]

    texts: List[str] = []
    try:
        for index, page in enumerate(document):
            if index >= max_pages:
                warnings.append(f"仅识别前 {max_pages} 页，其余页面请人工补充")
                break
            pixmap = page.get_pixmap(dpi=170)
            page_text, page_warnings = _parse_image(pixmap.tobytes("png"))
            if page_text:
                texts.append(page_text)
            warnings.extend(page_warnings)
    finally:
        document.close()

    return "\n".join(texts).strip(), warnings


def _parse_pdf(content: bytes) -> Tuple[str, List[str], str]:
    """提取 PDF 文本层内容；无文本层时自动按扫描件走本地 OCR

    返回 (文本, 提示列表, 解析方式)。
    """
    warnings: List[str] = []
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
    except Exception as e:
        return "", [f"PDF 解析失败：{type(e).__name__}: {e}"], "pdf_text_layer"

    page_texts: List[str] = []
    for page in reader.pages:
        try:
            page_texts.append(page.extract_text() or "")
        except Exception:
            # 单页解析失败不影响其余页面
            continue

    text = "\n".join(page_texts).strip()
    if len(text) >= MIN_MEANINGFUL_LENGTH:
        return text, warnings, "pdf_text_layer"

    # 兜底：没有文本层，按扫描件渲染成图片后 OCR
    ocr_text, ocr_warnings = _ocr_pdf_pages(content)
    warnings.extend(ocr_warnings)
    if ocr_text:
        warnings.append("该 PDF 未检测到文本层，已按扫描件使用本地 OCR 识别，建议人工校对")
        return ocr_text, warnings, "pdf_ocr"

    warnings.append(
        "该 PDF 疑似扫描件（未检测到文本层），建议将页面截图后以图片方式上传，或直接粘贴简历文本"
    )
    return "", warnings, "pdf_text_layer"


def _parse_docx(content: bytes) -> Tuple[str, List[str]]:
    """提取 Word 正文段落与表格内容（简历常用表格排版）"""
    warnings: List[str] = []
    try:
        from docx import Document

        document = Document(io.BytesIO(content))
    except Exception as e:
        return "", [f"Word 解析失败：{type(e).__name__}: {e}"]

    # 页眉：部分简历把姓名、联系方式放在页眉，正文里反而没有
    header_parts: List[str] = []
    try:
        for section in document.sections:
            for paragraph in section.header.paragraphs:
                value = (paragraph.text or "").strip()
                if value and value not in header_parts:
                    header_parts.append(value)
    except Exception:
        # 页眉读取失败不影响正文解析
        pass

    parts: List[str] = list(header_parts)
    for paragraph in document.paragraphs:
        if paragraph.text and paragraph.text.strip():
            parts.append(paragraph.text.strip())

    # 表格：按行拼接单元格，保留"字段 | 值"的可读结构
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))

    text = "\n".join(parts).strip()
    if len(text) < MIN_MEANINGFUL_LENGTH:
        warnings.append("未从 Word 文档中提取到有效文字，请确认文件内容或改用其他格式")
    return text, warnings


def _parse_image(content: bytes) -> Tuple[str, List[str]]:
    """本地 OCR 识别图片中的文字"""
    warnings: List[str] = []
    engine = _get_ocr_engine()
    if engine is None:
        return "", [
            f"本地 OCR 引擎不可用（{_ocr_error}），请安装 rapidocr-onnxruntime，"
            "或先将简历另存为 PDF/Word 上传，也可直接粘贴简历文本"
        ]

    try:
        import numpy as np
        from PIL import Image

        # RGBA/P 等模式统一转 RGB，避免 OCR 输入通道数不一致
        image = Image.open(io.BytesIO(content)).convert("RGB")
        result, _ = engine(np.array(image))
    except Exception as e:
        return "", [f"图片识别失败：{type(e).__name__}: {e}"]

    if not result:
        return "", ["未在图片中识别到文字，请确认图片清晰度后重试"]

    # RapidOCR 返回结构：[bbox, text, score]，取 text 字段逐行拼接
    lines = [str(item[1]).strip() for item in result if len(item) > 1 and str(item[1]).strip()]
    text = "\n".join(lines)
    if len(text) < MIN_MEANINGFUL_LENGTH:
        warnings.append("识别到的文字较少，可能图片分辨率偏低或排版复杂，请人工校对后再提交")
    return text, warnings


def parse_resume_file(file_name: str, content: bytes) -> Dict[str, Any]:
    """解析简历文件，返回统一结构

    Args:
        file_name: 原始文件名（用于判断格式）
        content: 文件二进制内容

    Returns:
        {
            "file_name": 原文件名,
            "file_type": pdf / docx / image / unsupported,
            "text": 解析出的纯文本,
            "char_count": 字符数,
            "parse_mode": pdf_text_layer / docx / local_ocr,
            "warnings": [提示信息],
            "error": 失败原因（成功时为 None）,
        }
    """
    ext = os.path.splitext(file_name or "")[1].lower()

    base: Dict[str, Any] = {
        "file_name": file_name,
        "file_type": "unsupported",
        "text": "",
        "char_count": 0,
        "parse_mode": None,
        "warnings": [],
        "error": None,
    }

    if not content:
        base["error"] = "上传文件为空"
        return base

    if len(content) > MAX_FILE_SIZE:
        base["error"] = f"文件大小超过 {MAX_FILE_SIZE // (1024 * 1024)}MB 限制"
        return base

    if ext in LEGACY_DOC_EXTS:
        base["error"] = "不支持旧版 .doc 格式，请在 Word 中另存为 .docx 后重新上传"
        return base

    if ext not in SUPPORTED_EXTS:
        base["error"] = f"不支持的文件格式 {ext or '（无扩展名）'}，仅支持 PDF / DOCX / 常见图片格式"
        return base

    if ext in PDF_EXTS:
        text, warnings, mode = _parse_pdf(content)
        base.update(file_type="pdf", parse_mode=mode, warnings=warnings)
    elif ext in DOCX_EXTS:
        text, warnings = _parse_docx(content)
        base.update(file_type="docx", parse_mode="docx", warnings=warnings)
    else:
        text, warnings = _parse_image(content)
        base.update(file_type="image", parse_mode="local_ocr", warnings=warnings)

    base["text"] = text
    base["char_count"] = len(text)

    # 完全没解析出文字时，把首条提示升级为错误，便于前端直接报错
    if not text:
        base["error"] = warnings[0] if warnings else "未能从文件中解析出任何文字"

    return base