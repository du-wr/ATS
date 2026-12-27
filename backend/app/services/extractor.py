"""简历结构化抽取服务：JSON 约束 + Pydantic 校验 + 失败自动重试

设计要点：
1. 用 Prompt 约束大模型只输出 JSON，避免自由文本；
2. 用 Pydantic 做 schema 校验，字段类型不符合时自动容错转换；
3. 校验失败或调用异常时自动重试，最终失败返回 error 结构而不是抛 500。
"""
import json
import re
from typing import Any, Dict, List

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.services import ai_service

# 抽取失败后的最大重试次数（不含首次调用）
MAX_RETRY = 2

EXTRACT_PROMPT_TEMPLATE = """你是简历信息抽取助手。请从下面的简历文本中抽取结构化字段，只输出 JSON，不要输出任何解释。

【输出 JSON 结构】
{{
  "name": "候选人姓名，未提及则填空字符串",
  "current_company": "当前或最近一家任职公司名称，未提及则填空字符串",
  "years_of_experience": 工作年限（数字，无法判断填 0）,
  "skills": ["技能1", "技能2"],
  "project_count": 项目经历数量（整数，无法判断填 0）
}}

【抽取规则】
1. 只依据简历原文，严禁编造。
2. 公司只填当前或最近一家，不要拼接多家公司。
3. 技能只抽取简历中明确写出的技术名词。
4. 多个技能用 JSON 数组返回。

【简历原文】
{resume_text}
"""


class ResumeProfile(BaseModel):
    """简历结构化字段模型（用于校验大模型输出）"""

    name: str = ""
    current_company: str = ""
    years_of_experience: float = 0
    skills: List[str] = Field(default_factory=list)
    project_count: int = 0

    @field_validator("name", mode="before")
    @classmethod
    def _coerce_name(cls, v: Any) -> str:
        """姓名非字符串时兜底为空字符串"""
        return v.strip() if isinstance(v, str) else ""

    @field_validator("current_company", mode="before")
    @classmethod
    def _coerce_company(cls, v: Any) -> str:
        """公司名非字符串时兜底为空字符串"""
        return v.strip() if isinstance(v, str) else ""

    @field_validator("years_of_experience", mode="before")
    @classmethod
    def _coerce_years(cls, v: Any) -> float:
        """兼容模型返回 "3年" / "3.5 years" 这类字符串"""
        if isinstance(v, str):
            m = re.search(r"\d+(?:\.\d+)?", v)
            return float(m.group()) if m else 0
        return v if v is not None else 0

    @field_validator("project_count", mode="before")
    @classmethod
    def _coerce_count(cls, v: Any) -> int:
        """兼容模型返回 "2个项目" 这类字符串"""
        if isinstance(v, str):
            m = re.search(r"\d+", v)
            return int(m.group()) if m else 0
        return v if v is not None else 0

    @field_validator("skills", mode="before")
    @classmethod
    def _coerce_skills(cls, v: Any) -> List[str]:
        """兼容模型返回逗号分隔字符串而非数组的情况"""
        if isinstance(v, str):
            return [s.strip() for s in re.split(r"[,，、;；]", v) if s.strip()]
        return v if v is not None else []


# 常见简历标题词，避免被误识别为姓名
_NAME_STOPWORDS = {
    "个人简历", "简历", "求职简历", "个人信息", "基本信息", "联系方式",
    "工作经历", "项目经历", "教育背景", "专业技能", "自我评价", "求职意向",
}

# 公司字段的匹配规则：优先显式字段，其次"就职于"句式
# 分隔符兼容冒号与表格竖线（Word 表格式简历解析后为 "当前公司 | xxx"）
_COMPANY_PATTERNS = [
    re.compile(
        r"(?:当前公司|现任公司|现所在公司|目前公司|所在公司|就职公司|工作单位|公司名称)"
        r"\s*[：:|]\s*([^\n，,；;|]{2,40})"
    ),
    re.compile(r"(?:现|目前|当前)?就职于\s*([^\n，,；;|]{2,40})"),
]

# 公司名常见特征词，用于识别没有"当前公司："标签的写法
_COMPANY_HINTS = ("公司", "集团", "科技", "研究院", "银行", "有限", "事业部", "工作室", "传媒", "网络")

# 职位词：用于排除"公司 | 高级后端工程师"里被误当成公司的职位名
_POSITION_WORDS = (
    "工程师", "经理", "总监", "主管", "架构师", "专家", "实习生",
    "负责人", "开发", "运营", "产品", "设计", "测试", "算法",
)

# 字段标题词：这些词开头的片段不应被当作公司名
_FIELD_STOPWORDS = (
    "技能", "项目", "经历", "教育", "自我评价", "求职意向",
    "个人", "基本", "联系", "姓名", "性别", "年龄", "学历", "专业",
)


def _extract_name(text: str) -> str:
    """抽取姓名：优先"姓名：xxx"字段，其次取开头几行的纯中文短行

    分隔符兼容冒号与表格竖线：Word 表格式简历解析后是 "姓名 | 王芳" 的形式。
    """
    # 中文姓名
    m = re.search(r"姓\s*名\s*[：:|]\s*([\u4e00-\u9fa5]{2,4})", text)
    if m:
        return m.group(1)

    # 英文姓名：如 "姓名：Linda Wang"
    m = re.search(r"姓\s*名\s*[：:|]\s*([A-Za-z][A-Za-z.]*(?:\s[A-Za-z.]+){0,2})", text)
    if m:
        return m.group(1).strip()

    # 兜底：开头 6 行内按分隔符切分，取第一个 2-4 字纯中文片段
    # 兼容 "张伟 | 男 | 28岁 | 138xxxx"、"何军  男  30岁" 这类无标签写法
    for line in text.splitlines()[:6]:
        for part in re.split(r"[|｜\t，,；;]|\s{2,}", line):
            candidate = part.strip().replace(" ", "")
            if 2 <= len(candidate) <= 4 and re.fullmatch(r"[\u4e00-\u9fa5]+", candidate):
                if candidate not in _NAME_STOPWORDS:
                    return candidate
    return ""


def _extract_company(text: str, exclude: str = "") -> str:
    """抽取当前/最近任职公司

    依次尝试三种真实简历中最常见的写法：
    1. 显式字段 "当前公司：xxx" 或 "就职于 xxx"；
    2. 无标签行中含公司特征词的片段，如 "商汤科技 | 算法工程师"；
    3. 工作经历行中时间区间后紧跟的公司名，如 "2019.07-2023.08 小红书 后端工程师"。

    Args:
        text: 简历纯文本
        exclude: 已识别出的姓名，用于避免把姓名行当成公司
    """
    # 1) 显式字段与"就职于"句式
    for pattern in _COMPANY_PATTERNS:
        m = pattern.search(text)
        if m:
            value = m.group(1).strip(" ：:|")
            if value:
                return value

    # 2) 无标签：行内包含公司特征词的片段
    for line in text.splitlines()[:15]:
        for part in re.split(r"[|｜\t，,；;]|\s{2,}", line):
            candidate = part.strip()
            if not (2 <= len(candidate) <= 30):
                continue
            if not any(hint in candidate for hint in _COMPANY_HINTS):
                continue
            if any(label in candidate for label in ("公司名称", "当前公司", "工作单位", "就职公司")):
                continue
            return candidate

    # 3) 无标签且无特征词：形如 "字节跳动 | 高级后端工程师" 的字段行，取第一段
    for line in text.splitlines()[:8]:
        parts = [p.strip() for p in re.split(r"[|｜\t]|\s{2,}", line) if p.strip()]
        if len(parts) < 2:
            continue
        candidate = parts[0]
        if candidate == exclude:
            continue
        if not (2 <= len(candidate) <= 20):
            continue
        if any(word in candidate for word in _POSITION_WORDS):
            continue
        if any(word in candidate for word in _FIELD_STOPWORDS):
            continue
        if re.search(r"\d", candidate):
            continue
        if re.fullmatch(r"[\u4e00-\u9fa5A-Za-z（）()]+", candidate):
            return candidate

    # 4) 工作经历行：时间区间后紧跟的公司名
    for line in text.splitlines():
        m = re.search(
            r"(?:19|20)\d{2}[.\-/年]\d{0,2}\s*[-—~至到]\s*(?:至今|(?:19|20)\d{2}[.\-/年]\d{0,2})\s+"
            r"([^\s，,；;|]{2,25})",
            line,
        )
        if m:
            candidate = m.group(1).strip()
            if candidate and not any(word in candidate for word in _POSITION_WORDS):
                return candidate

    return ""


def _extract_years(text: str) -> float:
    """抽取工作年限：支持"工作年限：5年"字段与"5年开发经验"表述"""
    # 字段式：工作年限：5年 / 工作年限 | 5
    m = re.search(r"工作年限\s*[：:|]\s*(\d+(?:\.\d+)?)", text)
    if m:
        return float(m.group(1))

    # 句式：5年开发经验 / 3年以上工作经验
    m = re.search(r"(\d+(?:\.\d+)?)\s*年(?:以上)?(?:工作|开发|从业|经验)", text)
    return float(m.group(1)) if m else 0.0


def extract_basic_fields(resume_text: str) -> Dict[str, Any]:
    """本地规则抽取基础字段（姓名 / 当前公司 / 工作年限），不依赖大模型

    用于简历文件解析后立即回填表单：即使没有 API Key、额度耗尽或断网也能用。
    规则保持保守，抽不到就返回空值，由用户手工补充。
    """
    text = resume_text or ""
    name = _extract_name(text)
    return {
        "name": name,
        "current_company": _extract_company(text, exclude=name),
        "years_of_experience": _extract_years(text),
    }


def _mock_extract(resume_text: str) -> Dict[str, Any]:
    """Mock 抽取：基于正则与技能词典，保证离线/无 Key 时也能跑通"""
    text = resume_text or ""

    # 姓名：优先匹配"姓名：xxx"格式
    name = ""
    m = re.search(r"(?:姓\s*名|名字)[：:]\s*([\u4e00-\u9fa5]{2,4})", text)
    if m:
        name = m.group(1)

    # 工作年限：匹配"X年工作/开发/经验"
    years = 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*年(?:以上)?(?:工作|开发|从业|经验)", text)
    if m:
        years = float(m.group(1))

    # 当前公司：复用公司字段规则（字段名 / 就职于 / 工作经历行）
    current_company = _extract_company(text, exclude=name)

    # 技能：从词典中做大小写不敏感命中
    skill_pool = [
        "Python", "Java", "Go", "C++", "JavaScript", "TypeScript",
        "FastAPI", "Django", "Flask", "Spring", "React", "Vue",
        "SQL", "MySQL", "PostgreSQL", "Redis", "MongoDB",
        "Docker", "Kubernetes", "Linux", "Git", "CI/CD",
        "RAG", "LangChain", "LlamaIndex", "Agent", "Prompt",
        "大模型", "LLM", "机器学习", "深度学习", "TensorFlow", "PyTorch",
    ]
    lower_text = text.lower()
    skills = [s for s in skill_pool if s.lower() in lower_text]

    # 项目数量：统计"项目名称/项目经验/项目经历/项目："等标题出现次数
    project_count = len(re.findall(r"项目(?:名称|背景|经验|经历|职责|成果)?[：:\s]", text))

    return {
        "name": name,
        "current_company": current_company,
        "years_of_experience": years,
        "skills": skills,
        "project_count": project_count,
        "extract_mode": "mock",
        "retry_count": 0,
    }


async def extract_profile(resume_text: str, max_retry: int = MAX_RETRY) -> Dict[str, Any]:
    """从简历中抽取结构化字段

    Args:
        resume_text: 简历原文
        max_retry: 失败后的最大重试次数

    Returns:
        成功：ResumeProfile 字段 + extract_mode/retry_count
        失败：{"error": "...", "extract_mode": "failed", "retry_count": N}
    """
    text = resume_text or ""

    # Mock 模式：不调用真实大模型
    if ai_service.USE_MOCK_AI:
        return _mock_extract(text)

    prompt = EXTRACT_PROMPT_TEMPLATE.format(resume_text=text[:2000])
    last_err: Any = None

    for attempt in range(max_retry + 1):
        try:
            raw = await ai_service.call_llm_api(prompt)
            if not isinstance(raw, dict):
                raise ValueError(f"模型返回非 JSON 对象：{type(raw).__name__}")
            profile = ResumeProfile(**raw)
            result = profile.model_dump()
            result["extract_mode"] = "live"
            result["retry_count"] = attempt
            return result
        except (ValidationError, json.JSONDecodeError, ValueError, KeyError, TypeError) as e:
            # 结构化输出不合法：记录原因后重试
            last_err = e
        except httpx.HTTPStatusError as e:
            # 4xx（鉴权失败/额度耗尽/参数错误）重试无意义，直接返回降级结构
            if 400 <= e.response.status_code < 500:
                return {
                    "error": f"结构化抽取失败：大模型接口返回 {e.response.status_code}，请检查 API Key/额度",
                    "extract_mode": "failed",
                    "retry_count": attempt,
                }
            last_err = e
        except Exception as e:
            # 网络异常/超时/5xx 等可恢复错误：重试，避免单次抖动直接失败
            last_err = e

    return {
        "error": f"结构化抽取失败（已重试 {max_retry} 次）：{type(last_err).__name__}: {last_err}",
        "extract_mode": "failed",
        "retry_count": max_retry,
    }
