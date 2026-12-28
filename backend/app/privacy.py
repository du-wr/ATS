"""隐私保护工具

提供手机号 / 邮箱脱敏、文本截断能力，供以下场景复用：
1. 候选人列表预览（脱敏 + 截断）
2. 日志落库（input_summary 脱敏 + 截断）
3. 发送给大模型前的简历文本（去除手机号与邮箱）
"""
import re

# 手机号：13812341234 -> 138****1234
_PHONE_PATTERN = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")

# 邮箱：zhangsan@example.com -> z***@example.com
_EMAIL_PATTERN = re.compile(
    r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
)


def mask_pii(text: str) -> str:
    """对文本中的手机号与邮箱做掩码脱敏

    非字符串输入（None / 数字 / bytes / 列表）统一返回空字符串：
    本函数只用于处理日志与展示文本，调用方不该因为传进了奇怪类型就抛
    TypeError 把整条链路打断——脱敏是安全兜底，宁可控空也不能崩。
    """
    # 先做类型判断：否则 123 这类「非空值」会直接进 re.sub 抛 TypeError
    if not isinstance(text, str):
        return ""
    if not text:
        return ""
    masked = _PHONE_PATTERN.sub(r"\1****\2", text)
    masked = _EMAIL_PATTERN.sub(r"\1***\2", masked)
    return masked


def truncate_text(text: str, limit: int, suffix: str = "...") -> str:
    """按长度截断文本，超长时追加省略号"""
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + suffix


def build_input_summary(resume_text: str, limit: int = 50) -> str:
    """日志用输入摘要：先脱敏再截断，禁止把完整简历写入日志"""
    return truncate_text(mask_pii(resume_text), limit)


def build_resume_preview(resume_text: str, limit: int = 100) -> str:
    """列表用简历预览：先脱敏再截断"""
    return truncate_text(mask_pii(resume_text), limit)


def sanitize_for_llm(resume_text: str) -> str:
    """发送给大模型前的简历文本：去除手机号与邮箱"""
    return mask_pii(resume_text)
