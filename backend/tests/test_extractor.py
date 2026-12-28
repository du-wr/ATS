"""结构化抽取服务（app/services/extractor.py）单元测试

覆盖范围：
1. 大模型返回带 ```json 代码块包裹的内容时，能否正确解析出 JSON 并落到结构化字段；
2. JSON 损坏 / 返回非对象 / 字段类型非法时的重试次数与降级结构（不能抛异常）；
3. 错误分支：4xx 不重试直接降级、5xx 会重试；
4. ResumeProfile 字段归一化（空字符串、多余空格、类型不一致、逗号分隔的技能串）；
5. Mock 模式抽取与本地规则抽取 extract_basic_fields。

隔离策略：
- 全部通过 monkeypatch 替换 ai_service.call_llm_api，绝不发起真实网络请求；
- 不访问数据库，不依赖任何外部服务。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_extractor.py -v
"""
import asyncio
import json
import os
import sys

import httpx
import pytest
from pydantic import ValidationError

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.services import ai_service, extractor  # noqa: E402
from app.services.extractor import (  # noqa: E402
    MAX_RETRY,
    ResumeProfile,
    extract_basic_fields,
    extract_profile,
)

# 一份典型的"模型正常输出"
_GOOD_RAW = {
    "name": "李四",
    "current_company": "字节跳动",
    "years_of_experience": "5年",
    "skills": ["Python", "FastAPI"],
    "project_count": "3个项目",
}


def _run(coro):
    """同步驱动协程：项目未安装 pytest-asyncio，这里手动跑事件循环"""
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _live_mode(monkeypatch):
    """强制走"真实调用"分支（否则 USE_MOCK_AI 会让 call_llm_api 不被调用）

    .env 里 USE_MOCK_AI 的取值不可控，因此显式固定，保证用例确定性。
    """
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", False)
    monkeypatch.delenv("MOCK_AI_FAILURE", raising=False)


# ---------------------------------------------------------------------------
# 一、正常解析：纯 JSON / markdown 代码块包裹
# ---------------------------------------------------------------------------
def test_extract_profile_parses_plain_json(monkeypatch):
    """模型直接返回 JSON 对象 → 正常落到结构化字段"""
    prompts = []

    async def fake_call(prompt):
        prompts.append(prompt)
        return dict(_GOOD_RAW)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("李四，5年 Python 经验"))

    assert result["name"] == "李四"
    assert result["current_company"] == "字节跳动"
    assert result["years_of_experience"] == 5.0
    assert result["skills"] == ["Python", "FastAPI"]
    assert result["project_count"] == 3
    assert result["extract_mode"] == "live"
    assert result["retry_count"] == 0
    assert "error" not in result
    # Prompt 里应包含简历原文与 JSON 结构约束
    assert "李四，5年 Python 经验" in prompts[0]
    assert "years_of_experience" in prompts[0]


def test_extract_profile_parses_markdown_fenced_json(monkeypatch):
    """模型把 JSON 包在 ```json ... ``` 里时，经 _parse_json_content 能正确解析

    这里复刻真实链路：call_llm_api 内部用 _parse_json_content 解析 content，
    因此把 fenced 文本喂给它，验证抽取服务拿到的是干净 dict。
    """
    fenced = "```json\n" + json.dumps(_GOOD_RAW, ensure_ascii=False) + "\n```"

    async def fake_call(prompt):
        # 与 ai_service.call_llm_api 的实现保持一致：先解析 content
        return ai_service._parse_json_content(fenced)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("随便一段简历"))

    assert result["name"] == "李四"
    assert result["skills"] == ["Python", "FastAPI"]
    assert result["retry_count"] == 0
    assert result["extract_mode"] == "live"
    # fenced 文本不会被当成字段值残留
    assert "```" not in result["name"]


def test_extract_profile_truncates_prompt_resume_text(monkeypatch):
    """超过 2000 字的简历只截断后送模型，避免 Prompt 过长"""
    prompts = []

    async def fake_call(prompt):
        prompts.append(prompt)
        return dict(_GOOD_RAW)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)
    _run(extract_profile("甲" * 3000))

    # 模板固定部分之外，正文只保留 2000 字
    assert "甲" * 2000 in prompts[0]
    assert "甲" * 2001 not in prompts[0]


def test_extract_profile_accepts_none_resume_text(monkeypatch):
    """简历为空 / None 时不报错，照常调用并返回结构"""
    prompts = []

    async def fake_call(prompt):
        prompts.append(prompt)
        return dict(_GOOD_RAW)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile(None))

    assert result["extract_mode"] == "live"
    assert result["retry_count"] == 0
    assert "None" not in prompts[0]


# ---------------------------------------------------------------------------
# 二、失败兜底：重试 + 降级结构（不抛异常）
# ---------------------------------------------------------------------------
def test_extract_profile_retries_on_broken_json_then_degrades(monkeypatch):
    """模型输出损坏 JSON（JSONDecodeError）→ 重试 MAX_RETRY 次后返回 error 结构"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        raise json.JSONDecodeError("Expecting value", "", 0)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历"))

    # 首次 + MAX_RETRY 次重试
    assert len(calls) == MAX_RETRY + 1
    assert result["extract_mode"] == "failed"
    assert result["retry_count"] == MAX_RETRY
    assert "结构化抽取失败" in result["error"]
    assert "JSONDecodeError" in result["error"]
    # 降级结构不含任何业务字段，避免上层误用
    assert "name" not in result


def test_extract_profile_non_dict_response_degrades(monkeypatch):
    """模型返回数组而非对象 → ValueError 分支，最终降级"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        return ["不是", "对象"]

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历"))

    assert len(calls) == MAX_RETRY + 1
    assert result["extract_mode"] == "failed"
    assert "模型返回非 JSON 对象：list" in result["error"]


def test_extract_profile_invalid_field_type_degrades(monkeypatch):
    """字段类型非法（项目数给了小数）→ ValidationError 重试，最终降级"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        return {"project_count": 3.7}

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历"))

    assert len(calls) == MAX_RETRY + 1
    assert result["extract_mode"] == "failed"
    assert "ValidationError" in result["error"]


def test_extract_profile_retry_count_respects_max_retry(monkeypatch):
    """max_retry=0 时只调用一次，retry_count 为 0"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        raise ValueError("boom")

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历", max_retry=0))

    assert len(calls) == 1
    assert result["retry_count"] == 0
    assert "已重试 0 次" in result["error"]


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    """构造一个带指定状态码的 httpx.HTTPStatusError"""
    request = httpx.Request("POST", "https://unit-test.invalid/v1/chat/completions")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=request, response=response)


def test_extract_profile_4xx_does_not_retry(monkeypatch):
    """4xx（鉴权失败/额度耗尽）重试无意义 → 只调用一次，直接返回降级结构"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        raise _http_status_error(401)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历"))

    assert len(calls) == 1
    assert result["extract_mode"] == "failed"
    assert result["retry_count"] == 0
    assert "401" in result["error"]
    assert "API Key" in result["error"]


def test_extract_profile_5xx_is_retried(monkeypatch):
    """5xx 属于可恢复错误 → 会重试 MAX_RETRY 次后降级"""
    calls = []

    async def fake_call(prompt):
        calls.append(prompt)
        raise _http_status_error(503)

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("简历"))

    assert len(calls) == MAX_RETRY + 1
    assert result["extract_mode"] == "failed"
    assert "HTTPStatusError" in result["error"]


# ---------------------------------------------------------------------------
# 三、字段归一化（空值 / 空格 / 类型不一致）
# ---------------------------------------------------------------------------
def test_profile_schema_normalizes_values():
    """字符串前后空格、中文数字表述、中文标点分隔的技能串都要归一化"""
    profile = ResumeProfile(
        name="  张三  ",
        current_company=" 商汤科技 ",
        years_of_experience="3年",
        skills="Python，Java、Go;Rust",
        project_count="2个项目",
    )
    data = profile.model_dump()

    assert data["name"] == "张三"
    assert data["current_company"] == "商汤科技"
    assert data["years_of_experience"] == 3.0
    assert data["skills"] == ["Python", "Java", "Go", "Rust"]
    assert data["project_count"] == 2


def test_profile_schema_empty_and_wrong_types_fallback():
    """None / 非字符串 / 无法解析的文本 → 全部兜底为默认值，不报错"""
    data = ResumeProfile(
        name=None,
        current_company=12345,
        years_of_experience="无相关经验",
        skills=None,
        project_count="若干",
    ).model_dump()

    assert data["name"] == ""
    assert data["current_company"] == ""
    assert data["years_of_experience"] == 0
    assert data["skills"] == []
    assert data["project_count"] == 0


def test_profile_schema_empty_strings_and_extra_fields():
    """空字符串保持空；模型多给的未知字段被忽略（不污染结构化结果）"""
    data = ResumeProfile(
        name="", current_company="", years_of_experience="", skills="", project_count="",
        extra_note="这一段是模型多说的话",
    ).model_dump()

    assert data["name"] == ""
    assert data["current_company"] == ""
    assert data["years_of_experience"] == 0
    assert data["skills"] == []
    assert data["project_count"] == 0
    assert "extra_note" not in data


def test_profile_schema_rejects_fractional_project_count():
    """项目数量给小数时抛 ValidationError（由 extract_profile 捕获后重试）"""
    with pytest.raises(ValidationError) as exc_info:
        ResumeProfile(project_count=3.7)

    assert "int_from_float" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 四、Mock 模式与本地规则抽取
# ---------------------------------------------------------------------------
def test_extract_profile_mock_mode_skips_llm(monkeypatch):
    """USE_MOCK_AI=true 时完全不走大模型，返回 mock 结构"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)

    async def fake_call(prompt):
        raise AssertionError("Mock 模式不允许调用大模型")

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(extract_profile("姓名：王芳\n5年开发经验\n熟悉 Python 与 Docker\n项目经历："))

    assert result["extract_mode"] == "mock"
    assert result["retry_count"] == 0
    assert result["name"] == "王芳"
    assert result["years_of_experience"] == 5.0
    assert "Python" in result["skills"]
    assert "Docker" in result["skills"]
    assert result["project_count"] >= 1


def test_extract_basic_fields_local_rules():
    """本地规则抽取：姓名 / 当前公司 / 工作年限，不依赖大模型"""
    text = (
        "姓名：王芳\n"
        "工作年限：5.5年\n"
        "当前公司：商汤科技\n"
        "项目经历：负责推荐系统\n"
    )

    fields = extract_basic_fields(text)

    assert fields == {
        "name": "王芳",
        "current_company": "商汤科技",
        "years_of_experience": 5.5,
    }


def test_extract_basic_fields_empty_text_returns_blank():
    """空文本抽不到任何字段时返回空值，由用户手工补充"""
    assert extract_basic_fields("") == {
        "name": "",
        "current_company": "",
        "years_of_experience": 0.0,
    }
    assert extract_basic_fields(None) == {
        "name": "",
        "current_company": "",
        "years_of_experience": 0.0,
    }


def test_extractor_max_retry_constant():
    """重试次数是业务约定值，改动需要同步更新告警阈值"""
    assert extractor.MAX_RETRY == 2