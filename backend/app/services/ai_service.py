"""AI 调用服务模块（核心AI嵌入点 + 知识库RAG增强 + 隐私保护）"""
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

from app.metrics import observe_ai, provider_label
from app.privacy import sanitize_for_llm

# 加载 .env 环境变量
load_dotenv()

# ----- 配置区 -----
USE_MOCK_AI = os.getenv("USE_MOCK_AI", "false").lower() == "true"
MODEL_NAME = os.getenv("MODEL_NAME", "qwen-plus")

# LLM 供应商配置（OpenAI 兼容协议，可切换 DashScope / DeepSeek 等）
# - 默认走通义千问 DashScope，保持原有行为不变
# - 切换 DeepSeek：LLM_API_URL=https://api.deepseek.com/v1/chat/completions
#                 MODEL_NAME=deepseek-chat
API_URL = os.getenv(
    "LLM_API_URL",
    "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
)

# API Key 读取顺序：通用名 LLM_API_KEY > DashScope > DeepSeek，便于多供应商切换
API_KEY = (
    os.getenv("LLM_API_KEY")
    or os.getenv("DASHSCOPE_API_KEY")
    or os.getenv("DEEPSEEK_API_KEY")
    or ""
)

# 兼容旧引用名（其他模块可能引用 DASHSCOPE_API_KEY，保留别名避免破坏）
DASHSCOPE_API_KEY = API_KEY

# ----- AI Prompt模板（F3：企业知识库增强版）-----
ANALYSIS_PROMPT_TEMPLATE = """
你是一位资深AI技术招聘顾问。请根据给定的职位要求、候选人简历，以及企业内部技能标准，逐项进行匹配判断。

【职位要求】
{requirements_text}

【候选人简历】
{resume_text}

【企业岗位技能标准参考】
{knowledge_context_block}

【判断规则】
1. 对每项要求输出三类结论之一：
   - "已满足"（matchedRequirements）：简历中有明确、具体、可验证的经历或技能描述，需引用原文作为证据
   - "未满足"（unmatchedRequirements）：简历中明确表明不具备该项能力或经历
   - "证据不足"（insufficientEvidence）：简历中提及了相关关键词，但表述模糊、缺乏细节、仅停留在 Demo 或 API 调用层面，与企业标准存在差距

2. 【企业标准判定规则】—— 当知识库提供了企业标准时，必须严格对照：
   - 若简历只写了"了解RAG"、"调用过LangChain API"，但没有文档分块、Embedding、检索召回等全过程的实际落地经验，必须判定为"证据不足（insufficientEvidence）"，reason 中说明："仅涉及 API 调用/Demo，未达到企业对 RAG 的全过程要求"
   - 若简历只写了"用过大模型 API"，但没有并发处理、超时重试、Token 成本优化的实际经验，必须判定为"证据不足"
   - 若简历只写了"写过 Python 脚本"，但没有工程化项目经验（模块划分、依赖管理、测试等），必须判定为"证据不足"

3. 必须引用简历原文作为依据，严禁编造。

4. 绝对不能自行给出"录用/淘汰"决定，needHumanReview 必须为 true。

5. 输出格式为 JSON（仅输出 JSON，不要其他内容）：
{{
  "matchedRequirements": [{{"requirement": "要求描述", "evidence": "引用原文"}}],
  "unmatchedRequirements": [{{"requirement": "要求描述", "evidence": "引用原文或说明"}}],
  "insufficientEvidence": [{{"requirement": "要求描述", "reason": "对照企业标准判定证据不足的原因"}}],
  "strengths": "主要优势总结（1-2句）",
  "risks": "主要风险总结（1-2句）",
  "questionsForHumanReview": ["问题1", "问题2", "问题3"],
  "needHumanReview": true,
  "knowledgeStandardReferenced": true
}}
"""


def _normalize_ai_result(raw: Dict[str, Any]) -> Dict[str, Any]:
    """将 AI 返回的新 key 映射回数据库存储的旧 key（不改数据库结构的适配层）

    AI Prompt 要求返回：matchedRequirements / unmatchedRequirements / insufficientEvidence
                        strengths / questionsForHumanReview
    数据库存的是：      matched / unmatched / insufficient
                        advantages / suggested_questions / suggest_next_step
    """
    return {
        "matched": raw.get("matchedRequirements", raw.get("matched", [])),
        "unmatched": raw.get("unmatchedRequirements", raw.get("unmatched", [])),
        "insufficient": raw.get("insufficientEvidence", raw.get("insufficient", [])),
        "advantages": raw.get("strengths", raw.get("advantages", "")),
        "risks": raw.get("risks", ""),
        "suggested_questions": raw.get("questionsForHumanReview", raw.get("suggested_questions", [])),
        "suggest_next_step": raw.get("suggest_next_step", "建议进入人工复核"),
        # 标记这次分析是否用到了企业知识库（前端展示用）
        "knowledge_used": raw.get("knowledgeStandardReferenced", False),
    }


# ----- Mock模式（不调用真实API，但也升级为"知识感知Mock"）-----
def get_mock_analysis(
    job_requirements: List[Dict],
    resume_text: str,
    knowledge_context: str = ""
) -> Dict[str, Any]:
    """结构化Mock：基于关键词匹配模拟AI分析，且能感知知识库标准"""
    matched = []
    unmatched = []
    insufficient = []
    resume_lower = resume_text.lower()

    # 从 knowledge_context 解析出命中的企业标准关键词
    kb_terms = []
    if knowledge_context:
        # knowledge_context 格式如：【RAG】xxx  \\n  【Python】xxx
        import re
        kb_terms = re.findall(r"【([^】]+)】", knowledge_context)

    for req in job_requirements:
        keyword = req.get("keyword", req.get("text", ""))
        text = (keyword or req.get("text", "")).lower()

        if not keyword or keyword.lower() not in resume_lower:
            # 简历里没出现关键词
            if req.get("type") == "必须":
                unmatched.append({"requirement": req.get("text"), "evidence": "未发现相关关键词"})
            else:
                insufficient.append({"requirement": req.get("text"), "reason": "未提及，属于加分项"})
            continue

        # 简历里出现了关键词 —— 但要检查是否命中知识库，若是则判定"证据不足"
        hit_kb_term = next((t for t in kb_terms if t.lower() in text), None)
        if hit_kb_term:
            # 命中知识库标准：检查简历是否有深度关键词
            deep_signals = {
                "RAG": ["分块", "embedding", "向量化", "召回", "向量检索", "faiss", "chroma", "milvus", "全过程"],
                "大模型API": ["并发", "重试", "timeout", "成本", "token优化", "限流"],
                "Python": ["模块", "package", "pytest", "requirements", "工程化", "依赖管理", "测试"],
            }
            signals = deep_signals.get(hit_kb_term, [])
            has_depth = any(s in resume_lower for s in signals)

            if not has_depth:
                # 只有关键词没有深度细节 → 判 insufficientEvidence（Mock 版）
                insufficient.append({
                    "requirement": req.get("text"),
                    "reason": f"仅涉及 API 调用/Demo，未达到企业对 {hit_kb_term} 的全过程要求"
                })
                continue

        # 正常匹配
        matched.append({"requirement": req.get("text"), "evidence": f"原文包含关键词：{keyword}"})

    return {
        "matched": matched,
        "unmatched": unmatched,
        "insufficient": insufficient,
        "advantages": "根据简历内容，候选人具备部分岗位所需技能。" if matched else "暂未发现明显匹配优势。",
        "risks": "部分核心要求缺少直接证据，需人工进一步核实。",
        "suggested_questions": ["请补充相关项目经验细节", "请说明技术栈的具体使用场景"],
        "suggest_next_step": "建议进入人工复核" if matched else "建议人工重点核实",
        "knowledge_used": bool(knowledge_context),
    }


# ----- 真实API调用模式 -----
def _parse_json_content(content: str) -> Dict[str, Any]:
    """解析模型返回的 JSON

    不同供应商（通义千问 / DeepSeek）在 JSON 输出时行为略有差异，
    这里兼容被 ```json 代码块包裹的情况，避免直接 json.loads 失败。
    """
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


async def call_llm_api(prompt: str) -> Dict[str, Any]:
    """调用大模型API（OpenAI 兼容协议，支持 DashScope / DeepSeek 等）"""
    if USE_MOCK_AI:
        return None  # 由上层处理Mock

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {API_KEY}"
    }

    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": "你是一位AI招聘顾问，请严格按JSON格式输出，needHumanReview必须为true。"},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"}
    }

    # 指标：记录调用次数与耗时，成功/失败都要记（失败率是核心业务指标）
    provider = provider_label(API_URL)
    started = time.perf_counter()

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(API_URL, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            result = _parse_json_content(content)
    except Exception:
        observe_ai(provider, False, time.perf_counter() - started)
        raise

    observe_ai(provider, True, time.perf_counter() - started)
    return result


def _simulate_failure_if_needed() -> None:
    """故障注入：用于验证降级链路

    读取环境变量 MOCK_AI_FAILURE（调用时读取，便于运行时切换），
    为 true 时先记一次失败指标，再抛出异常，模拟大模型调用失败。

    为什么注入也要记指标：
    故障注入本身就是用来演练「降级 + 失败率告警」的，
    如果这条路径不计入 f2_ai_requests_total{result="failed"}，
    指标恒为 0，AiFailureRateHigh 规则永远触发不了，演练等于没做。
    耗时记 0.0：注入路径没有真实网络耗时，不该污染延迟直方图。
    """
    if os.getenv("MOCK_AI_FAILURE", "false").lower() == "true":
        observe_ai(provider_label(API_URL), False, 0.0)
        raise RuntimeError("MOCK_AI_FAILURE=true：模拟大模型调用失败（故障注入）")


# ----- 主分析函数 -----
async def analyze_candidate(
    job_requirements: List[Dict],
    resume_text: str,
    knowledge_context: Optional[str] = None
) -> Dict[str, Any]:
    """执行候选人匹配分析（F3：已注入企业知识库增强）

    Args:
        job_requirements: 结构化职位要求列表
        resume_text: 候选人简历原文
        knowledge_context: RAG 检索到的企业岗位标准文本（可能为空字符串）

    Returns:
        字典额外包含 ai_mode / ai_error / knowledge_used 字段；
        AI 返回的新 key 已映射回数据库存储的旧 key。

    Raises:
        大模型调用失败、超时、JSON 解析失败等异常会向上抛出，
        由路由层统一记录 AIRunLog(FAIL) 并返回降级结构。
    """
    if knowledge_context is None:
        knowledge_context = ""

    # 隐私保护：发送给大模型前去除手机号与邮箱
    safe_resume_text = sanitize_for_llm(resume_text)

    # 故障注入（在调用大模型前检查）
    _simulate_failure_if_needed()

    requirements_text = "\n".join([
        f"- {req.get('text')}（{req.get('type')}）"
        for req in job_requirements
    ])

    knowledge_context_block = knowledge_context if knowledge_context else "（当前职位要求和简历均未命中企业知识库中的特定技能标准）"

    prompt = ANALYSIS_PROMPT_TEMPLATE.format(
        requirements_text=requirements_text,
        resume_text=safe_resume_text[:2000],  # 限制长度（已脱敏）
        knowledge_context_block=knowledge_context_block
    )

    if USE_MOCK_AI:
        result = get_mock_analysis(job_requirements, safe_resume_text, knowledge_context)
        result["ai_mode"] = "mock"
        result["ai_error"] = None
        result["ai_model"] = MODEL_NAME
        result["knowledge_used"] = bool(knowledge_context)
        return result

    # 真实调用：异常不再内部吞掉，交由路由层记录 FAIL 日志并降级
    raw = await call_llm_api(prompt)
    result = _normalize_ai_result(raw)
    result["ai_mode"] = "live"
    result["ai_error"] = None
    result["ai_model"] = MODEL_NAME
    result["knowledge_used"] = bool(knowledge_context)
    return result
