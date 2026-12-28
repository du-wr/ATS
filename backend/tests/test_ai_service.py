"""AI 调用服务（app/services/ai_service.py）降级路径单元测试

覆盖范围（全部为降级/结构类断言，不真实调用大模型）：
1. USE_MOCK_AI=true 时的模拟返回结构（含知识库感知的判定分支）；
2. MOCK_AI_FAILURE=true 故障注入：在调用大模型前抛出异常；
3. 真实调用分支的失败路径：异常向上抛出，且 f2_ai_requests_total{result="failed"} 自增；
4. 真实调用分支的成功路径：可解析 ```json 代码块包裹的内容，并记录成功指标；
5. 发送给大模型的 Prompt 已脱敏（手机号 / 邮箱）；
6. _parse_json_content / _normalize_ai_result 两个纯函数。

关于"降级结构"的落点说明：
本模块的 analyze_candidate 在故障注入与真实调用失败时会抛出异常（不吞异常），
降级结构（{"status": "degraded", ...}）由路由层 app/routers/screening.py 生成。
因此这里断言的是"ai_service 明确抛错 + 失败指标自增"，
路由层的降级行为已由 tests/test_api.py 覆盖。

隔离策略：
- httpx.AsyncClient 用本地测试桩替换，绝不发起真实网络请求；
- 不访问数据库。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_ai_service.py -v
"""
import asyncio
import json
import os
import sys

import httpx
import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import metrics  # noqa: E402
from app.services import ai_service  # noqa: E402

# 固定一个测试专用供应商地址，保证指标标签稳定（不受 .env 里 LLM_API_URL 影响）
_PROVIDER_URL = "https://unit-test.provider.invalid/v1/chat/completions"
_PROVIDER_LABEL = "unit-test.provider.invalid"

_REQUIREMENTS = [
    {"text": "具备完整 RAG 系统落地经验", "type": "必须", "keyword": "RAG"},
    {"text": "熟悉 Python 工程化开发", "type": "必须", "keyword": "Python"},
]


def _run(coro):
    """同步驱动协程：项目未安装 pytest-asyncio"""
    return asyncio.run(coro)


def _render_text() -> str:
    """渲染当前进程内的 Prometheus 指标文本"""
    body, _ = metrics.render_metrics()
    return body.decode("utf-8")


def _sample_value(text: str, sample_name: str, **labels: str) -> float:
    """从 Prometheus 文本里取出某个样本的数值；不存在时返回 0.0"""
    prefix = sample_name + "{"
    for line in text.splitlines():
        if not line.startswith(prefix):
            continue
        if all(f'{k}="{v}"' in line for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])
    return 0.0


class _FakeFailClient:
    """httpx.AsyncClient 测试桩：任何请求都抛连接异常"""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        raise httpx.ConnectError(
            "连接失败（测试桩，不发起真实网络请求）",
            request=httpx.Request("POST", url),
        )


class _FakeResponse:
    """httpx.Response 测试桩：返回固定的大模型响应体"""

    def __init__(self, content: str):
        self._content = content

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class _FakeOkClient:
    """httpx.AsyncClient 测试桩：返回一段被 ```json 包裹的内容"""

    content = "```json\n" + json.dumps(
        {
            "matchedRequirements": [{"requirement": "RAG", "evidence": "原文"}],
            "unmatchedRequirements": [],
            "insufficientEvidence": [],
            "strengths": "有 RAG 落地经验",
            "risks": "项目规模未知",
            "questionsForHumanReview": ["RAG 召回率多少？"],
            "needHumanReview": True,
            "knowledgeStandardReferenced": True,
        },
        ensure_ascii=False,
    ) + "\n```"

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        return _FakeResponse(self.content)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """清掉故障注入开关，避免外部环境变量泄漏进用例"""
    monkeypatch.delenv("MOCK_AI_FAILURE", raising=False)


# ---------------------------------------------------------------------------
# 一、Mock 模式返回结构
# ---------------------------------------------------------------------------
def test_mock_mode_returns_full_structure(monkeypatch):
    """USE_MOCK_AI=true时的返回结构：老 key + ai_mode/ai_error/ai_model"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)

    async def forbidden(prompt):
        raise AssertionError("Mock 模式不允许调用大模型")

    monkeypatch.setattr(ai_service, "call_llm_api", forbidden)

    result = _run(
        ai_service.analyze_candidate(
            job_requirements=_REQUIREMENTS,
            resume_text="做过 RAG 项目，熟悉 Python 开发",
        )
    )

    # 数据库侧使用的老 key 必须齐全
    for key in (
        "matched",
        "unmatched",
        "insufficient",
        "advantages",
        "risks",
        "suggested_questions",
        "suggest_next_step",
    ):
        assert key in result

    assert result["ai_mode"] == "mock"
    assert result["ai_error"] is None
    assert result["ai_model"] == ai_service.MODEL_NAME
    # 未传知识库上下文 → knowledge_used 为 False
    assert result["knowledge_used"] is False
    assert isinstance(result["matched"], list)
    assert isinstance(result["suggested_questions"], list)
    assert result["suggest_next_step"] == "建议进入人工复核"


def test_mock_mode_unmatched_when_keyword_absent(monkeypatch):
    """简历里没有命中关键词的"必须"项 → 落到 unmatched，并说明未发现关键词"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)

    result = _run(
        ai_service.analyze_candidate(
            job_requirements=_REQUIREMENTS,
            resume_text="只会写 Excel 报表",
        )
    )

    assert result["matched"] == []
    unmatched_texts = [item["requirement"] for item in result["unmatched"]]
    assert "具备完整 RAG 系统落地经验" in unmatched_texts
    assert all(item["evidence"] == "未发现相关关键词" for item in result["unmatched"])
    # 没有任何匹配 → 下一步建议走人工核实
    assert result["suggest_next_step"] == "建议人工重点核实"


def test_mock_mode_knowledge_aware_insufficient(monkeypatch):
    """命中知识库标准但简历缺少深度细节 → 判定"证据不足"（Mock 版）"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)

    result = _run(
        ai_service.analyze_candidate(
            job_requirements=[_REQUIREMENTS[0]],
            resume_text="调用过 LangChain 和大模型 API，做过一个 RAG Demo",
            knowledge_context="【RAG】需要文档分块、Embedding、检索召回的全过程经验",
        )
    )

    assert result["matched"] == []
    assert len(result["insufficient"]) == 1
    reason = result["insufficient"][0]["reason"]
    assert "仅涉及 API 调用/Demo" in reason
    assert "RAG" in reason
    assert result["knowledge_used"] is True


def test_mock_mode_knowledge_aware_matched_with_depth(monkeypatch):
    """命中知识库标准且简历有深度信号 → 正常判为 matched"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)

    result = _run(
        ai_service.analyze_candidate(
            job_requirements=[_REQUIREMENTS[0]],
            resume_text="落地过 RAG：文档分块 + embedding 向量化 + 向量检索召回",
            knowledge_context="【RAG】需要文档分块、Embedding、检索召回的全过程经验",
        )
    )

    assert len(result["matched"]) == 1
    assert result["matched"][0]["requirement"] == _REQUIREMENTS[0]["text"]
    assert result["insufficient"] == []
    assert result["knowledge_used"] is True


# ---------------------------------------------------------------------------
# 二、故障注入（MOCK_AI_FAILURE=true）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("use_mock", [True, False])
def test_failure_injection_raises_before_calling_llm(monkeypatch, use_mock):
    """故障注入在调用大模型之前生效：抛 RuntimeError，且不发起任何调用

    说明：ai_service 不吞异常，降级由路由层负责（见模块 docstring）。
    """
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", use_mock)
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")

    async def forbidden(prompt):
        raise AssertionError("故障注入时不允许调用大模型")

    monkeypatch.setattr(ai_service, "call_llm_api", forbidden)

    with pytest.raises(RuntimeError) as exc_info:
        _run(ai_service.analyze_candidate(_REQUIREMENTS, "简历正文"))

    assert "MOCK_AI_FAILURE" in str(exc_info.value)


def test_failure_injection_is_read_at_call_time(monkeypatch):
    """故障注入开关是运行时读取的：清掉环境变量后即可恢复正常"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")

    with pytest.raises(RuntimeError):
        _run(ai_service.analyze_candidate(_REQUIREMENTS, "简历"))

    monkeypatch.delenv("MOCK_AI_FAILURE", raising=False)
    result = _run(ai_service.analyze_candidate(_REQUIREMENTS, "简历"))
    assert result["ai_mode"] == "mock"


def test_failure_injection_records_failed_metric(monkeypatch):
    """故障注入也要计入失败指标，否则 AiFailureRateHigh 告警规则无法演练"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", True)
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")
    provider = ai_service.provider_label(ai_service.API_URL)

    before_failed = _sample_value(
        _render_text(), "f2_ai_requests_total", provider=provider, result="failed"
    )
    before_success = _sample_value(
        _render_text(), "f2_ai_requests_total", provider=provider, result="success"
    )

    with pytest.raises(RuntimeError):
        _run(ai_service.analyze_candidate(_REQUIREMENTS, "简历正文"))

    text = _render_text()
    assert (
        _sample_value(text, "f2_ai_requests_total", provider=provider, result="failed")
        == before_failed + 1
    )
    # 注入的是失败，不能顺手把成功数也加上
    assert (
        _sample_value(text, "f2_ai_requests_total", provider=provider, result="success")
        == before_success
    )


# ---------------------------------------------------------------------------
# 三、真实调用分支：失败不降级但必须记录失败指标 / 成功解析 fenced JSON
# ---------------------------------------------------------------------------
def test_live_call_failure_records_failed_metric(monkeypatch):
    """httpx 连接异常：异常向上抛出，同时 f2_ai_requests_total{result=failed} 自增"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", False)
    monkeypatch.setattr(ai_service, "API_URL", _PROVIDER_URL)
    monkeypatch.setattr(ai_service.httpx, "AsyncClient", _FakeFailClient)

    before_failed = _sample_value(
        _render_text(), "f2_ai_requests_total", provider=_PROVIDER_LABEL, result="failed"
    )
    before_duration = _sample_value(
        _render_text(), "f2_ai_request_duration_seconds_count", provider=_PROVIDER_LABEL
    )

    with pytest.raises(httpx.ConnectError):
        _run(ai_service.call_llm_api("测试 prompt"))

    text = _render_text()
    after_failed = _sample_value(
        text, "f2_ai_requests_total", provider=_PROVIDER_LABEL, result="failed"
    )
    after_duration = _sample_value(
        text, "f2_ai_request_duration_seconds_count", provider=_PROVIDER_LABEL
    )

    assert after_failed == before_failed + 1
    # 失败也要记录耗时，否则失败率与耗时无法关联
    assert after_duration == before_duration + 1


def test_live_call_success_parses_fenced_json_and_records_metric(monkeypatch):
    """成功调用：解析 ```json 包裹的内容，并记录 success 指标"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", False)
    monkeypatch.setattr(ai_service, "API_URL", _PROVIDER_URL)
    monkeypatch.setattr(ai_service.httpx, "AsyncClient", _FakeOkClient)

    before_success = _sample_value(
        _render_text(), "f2_ai_requests_total", provider=_PROVIDER_LABEL, result="success"
    )

    raw = _run(ai_service.call_llm_api("测试 prompt"))

    assert raw["strengths"] == "有 RAG 落地经验"
    assert raw["needHumanReview"] is True
    assert raw["matchedRequirements"][0]["requirement"] == "RAG"

    after_success = _sample_value(
        _render_text(), "f2_ai_requests_total", provider=_PROVIDER_LABEL, result="success"
    )
    assert after_success == before_success + 1


def test_analyze_candidate_sanitizes_resume_before_llm(monkeypatch):
    """发给大模型的 Prompt 不含明文手机号与邮箱"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", False)
    prompts = []

    async def fake_call(prompt):
        prompts.append(prompt)
        return {"matchedRequirements": [], "strengths": "ok"}

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    _run(
        ai_service.analyze_candidate(
            job_requirements=_REQUIREMENTS,
            resume_text="张三，手机 13812341234，邮箱 zhangsan@example.com，做过 RAG",
        )
    )

    assert len(prompts) == 1
    assert "13812341234" not in prompts[0]
    assert "zhangsan@example.com" not in prompts[0]
    assert "138****1234" in prompts[0]


def test_analyze_candidate_maps_new_keys_to_storage_keys(monkeypatch):
    """真实模式下 AI 的新 key 被映射回数据库老 key"""
    monkeypatch.setattr(ai_service, "USE_MOCK_AI", False)

    async def fake_call(prompt):
        return {
            "matchedRequirements": [{"requirement": "RAG", "evidence": "原文"}],
            "unmatchedRequirements": [{"requirement": "K8s", "evidence": "无"}],
            "insufficientEvidence": [{"requirement": "Python", "reason": "太浅"}],
            "strengths": "优势",
            "risks": "风险",
            "questionsForHumanReview": ["问题1"],
            "knowledgeStandardReferenced": True,
        }

    monkeypatch.setattr(ai_service, "call_llm_api", fake_call)

    result = _run(ai_service.analyze_candidate(_REQUIREMENTS, "简历"))

    assert result["matched"] == [{"requirement": "RAG", "evidence": "原文"}]
    assert result["unmatched"] == [{"requirement": "K8s", "evidence": "无"}]
    assert result["insufficient"] == [{"requirement": "Python", "reason": "太浅"}]
    assert result["advantages"] == "优势"
    assert result["risks"] == "风险"
    assert result["suggested_questions"] == ["问题1"]
    assert result["ai_mode"] == "live"
    assert result["ai_error"] is None
    # 未传 knowledge_context → knowledge_used 强制为 False（不看模型自述）
    assert result["knowledge_used"] is False


# ---------------------------------------------------------------------------
# 四、纯函数
# ---------------------------------------------------------------------------
def test_parse_json_content_handles_code_fence_variants():
    """兼容 ```json / ``` 两种代码块包裹，以及裸 JSON"""
    payload = {"name": "张三", "skills": ["Python"]}
    raw_json = json.dumps(payload, ensure_ascii=False)

    assert ai_service._parse_json_content("```json\n" + raw_json + "\n```") == payload
    assert ai_service._parse_json_content("```\n" + raw_json + "\n```") == payload
    assert ai_service._parse_json_content("  " + raw_json + "  ") == payload


def test_parse_json_content_invalid_raises_json_error():
    """内容不是 JSON 时抛 JSONDecodeError，由上层捕获后重试"""
    with pytest.raises(json.JSONDecodeError):
        ai_service._parse_json_content("这不是 JSON")
    # 空内容同样是非法 JSON
    with pytest.raises(json.JSONDecodeError):
        ai_service._parse_json_content("")


def test_normalize_ai_result_prefers_new_keys():
    """新 key 优先，老 key 兜底"""
    raw = {
        "matchedRequirements": [1],
        "unmatchedRequirements": [2],
        "insufficientEvidence": [3],
        "strengths": "优势",
        "risks": "风险",
        "questionsForHumanReview": [4],
        "knowledgeStandardReferenced": True,
    }

    result = ai_service._normalize_ai_result(raw)

    assert result == {
        "matched": [1],
        "unmatched": [2],
        "insufficient": [3],
        "advantages": "优势",
        "risks": "风险",
        "suggested_questions": [4],
        "suggest_next_step": "建议进入人工复核",
        "knowledge_used": True,
    }


def test_normalize_ai_result_falls_back_to_old_keys():
    """模型直接返回老 key（或空对象）时也要能兜住"""
    old_style = ai_service._normalize_ai_result(
        {
            "matched": ["m"],
            "unmatched": ["u"],
            "insufficient": ["i"],
            "advantages": "老字段优势",
            "suggested_questions": ["q"],
        }
    )
    assert old_style["matched"] == ["m"]
    assert old_style["advantages"] == "老字段优势"
    assert old_style["suggested_questions"] == ["q"]
    assert old_style["knowledge_used"] is False

    empty = ai_service._normalize_ai_result({})
    assert empty["matched"] == []
    assert empty["unmatched"] == []
    assert empty["insufficient"] == []
    assert empty["advantages"] == ""
    assert empty["risks"] == ""
    assert empty["suggested_questions"] == []
    assert empty["suggest_next_step"] == "建议进入人工复核"


def test_provider_label_derived_from_api_url(monkeypatch):
    """指标供应商标签取自 API_URL，切换供应商后标签随之变化"""
    monkeypatch.setattr(ai_service, "API_URL", "https://api.deepseek.com/v1/chat/completions")
    assert metrics.provider_label(ai_service.API_URL) == "deepseek"

    monkeypatch.setattr(ai_service, "API_URL", _PROVIDER_URL)
    assert metrics.provider_label(ai_service.API_URL) == _PROVIDER_LABEL