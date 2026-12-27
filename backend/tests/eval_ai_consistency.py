"""AI 结论与人工标注一致性评估

核心流程（严格按顺序，标注先锁死）：
1. 人工标注：GOLDEN_LABELS 中以硬编码形式写死，带版本号，跑 AI 前不修改；
2. 跑 AI：调用项目真实的 analyze_candidate（含企业知识库 RAG 注入），不做任何后处理；
3. 逐条对比：按职位要求项对齐，计算一致率、混淆矩阵，并对不一致项分类归因。

人工标注口径（务必与下面注释一致，否则一致率没有意义）：
- 必须项完全未提及        -> unmatched
- 加分项完全未提及        -> insufficient（加分项不作为硬性淘汰依据）
- 提及关键词但无深度细节  -> insufficient（如仅"调用 LangChain"、"了解 RAG"）
- 有明确可验证的深度细节  -> matched（如文档分块 + Embedding + 召回全流程）

用法（在 backend 目录下执行）：
    python tests/eval_ai_consistency.py              # 跑全部样本并输出报告
    python tests/eval_ai_consistency.py --json r.json
    python tests/eval_ai_consistency.py --limit 5     # 只跑前 5 份（省额度，用于联调）
"""
import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.ai_service import analyze_candidate  # noqa: E402
from app.routers.screening import _build_knowledge_context  # noqa: E402

# 标注版本：一旦开始跑 AI 就不允许修改本文件的 GOLDEN 部分
GOLDEN_VERSION = "v1.0"

LABELS = ("matched", "unmatched", "insufficient")

LABEL_CN = {
    "matched": "满足",
    "unmatched": "不满足",
    "insufficient": "证据不足",
    "missing": "AI未返回",
}

# 固定职位要求（与 knowledge_base.json 的三条企业标准对应，确保 RAG 生效）
REQUIREMENTS: List[Dict[str, Any]] = [
    {"id": "R1", "text": "熟悉 Python 工程化开发", "type": "必须", "keyword": "Python"},
    {"id": "R2", "text": "具备完整 RAG 系统落地经验", "type": "必须", "keyword": "RAG"},
    {"id": "R3", "text": "有大模型 API 并发与成本优化经验", "type": "加分", "keyword": "大模型"},
]

# ===== 人工标注样本（锁死，勿改）=====
SAMPLES: List[Dict[str, Any]] = [
    {
        "id": "S01", "name": "赵子豪", "desc": "RAG 全流程 + 工程化 + API 优化",
        "resume": (
            "姓名：赵子豪\n工作年限：5年\n"
            "负责 RAG 知识库问答系统：完成文档分块、Embedding 向量化、Faiss 向量检索召回与生成全流程，召回率提升 20%。\n"
            "使用 Python 开发，按模块划分 service/repository 分层，编写 pytest 单测，依赖用 requirements.txt 管理。\n"
            "大模型 API 调用做了并发控制（信号量限流）、超时重试与 token 成本优化。"
        ),
        "golden": {"R1": "matched", "R2": "matched", "R3": "matched"},
    },
    {
        "id": "S02", "name": "钱晓", "desc": "LangChain 调包，无 RAG 细节",
        "resume": (
            "姓名：钱晓\n3年 Python 开发经验，参与后端服务模块化改造，编写单元测试。\n"
            "使用 LangChain 封装大模型调用，实现简单问答 Demo。\n"
            "技能：Python、LangChain、FastAPI"
        ),
        "golden": {"R1": "matched", "R2": "insufficient", "R3": "insufficient"},
    },
    {
        "id": "S03", "name": "孙明", "desc": "纯后端，无 AI 经验",
        "resume": (
            "姓名：孙明\n5年 Java/Python 后端开发，负责微服务拆分与接口设计，代码模块化，有单元测试。\n"
            "技能：Java、Python、MySQL、Redis"
        ),
        "golden": {"R1": "matched", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S04", "name": "李思", "desc": "算法强 RAG，Python 仅脚本",
        "resume": (
            "姓名：李思\n算法工程师，负责 RAG 检索链路：文档分块、Embedding 向量化、向量库召回与重排序。\n"
            "熟悉 Python 脚本开发。"
        ),
        "golden": {"R1": "insufficient", "R2": "matched", "R3": "insufficient"},
    },
    {
        "id": "S05", "name": "周雨", "desc": "应届生，只有课程作业",
        "resume": (
            "姓名：周雨\n应届毕业生，计算机专业。\n"
            "课程项目：用 Python 完成数据分析作业。\n"
            "熟悉机器学习基础概念。"
        ),
        "golden": {"R1": "insufficient", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S06", "name": "吴迪", "desc": "大模型平台，有 API 优化无 RAG",
        "resume": (
            "姓名：吴迪\n3年大模型平台开发，负责 API 网关：实现并发限流、超时重试、token 计费与成本优化。\n"
            "使用 Python 开发平台服务，模块化分层并有单测。\n"
            "技能：Python、FastAPI、Redis"
        ),
        "golden": {"R1": "matched", "R2": "insufficient", "R3": "matched"},
    },
    {
        "id": "S07", "name": "郑凯", "desc": "全栈工程化，无 AI",
        "resume": (
            "姓名：郑凯\n4年全栈开发，前端 React + 后端 Python FastAPI，负责工程化脚手架与 CI 流程，有 pytest 测试。\n"
            "技能：Python、React、Docker"
        ),
        "golden": {"R1": "matched", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S08", "name": "冯婷", "desc": "RAG Demo，调包完成",
        "resume": (
            "姓名：冯婷\n使用 Python 完成 RAG 问答 Demo，调用 LangChain 的 RetrievalQA 接口。"
        ),
        "golden": {"R1": "insufficient", "R2": "insufficient", "R3": "insufficient"},
    },
    {
        "id": "S09", "name": "陈昊", "desc": "有分块与向量化，缺召回评估",
        "resume": (
            "姓名：陈昊\n实现 RAG 系统：文档分块与 Embedding 向量化，将向量写入 Chroma 并检索。\n"
            "使用 Python 开发，按模块组织代码。"
        ),
        "golden": {"R1": "matched", "R2": "insufficient", "R3": "insufficient"},
    },
    {
        "id": "S10", "name": "蒋楠", "desc": "Python 只会写脚本",
        "resume": "姓名：蒋楠\n熟悉 Python 脚本编写，做过数据爬取与清洗脚本。",
        "golden": {"R1": "insufficient", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S11", "name": "韩磊", "desc": "API 治理强，无 RAG",
        "resume": (
            "姓名：韩磊\n5年后端开发，负责大模型 API 接入层：并发控制、超时重试、限流与 token 成本优化。\n"
            "使用 Python 开发，模块化设计并有单测。"
        ),
        "golden": {"R1": "matched", "R2": "unmatched", "R3": "matched"},
    },
    {
        "id": "S12", "name": "杨帆", "desc": "数据工程，Python 工程化",
        "resume": (
            "姓名：杨帆\n4年数据开发，使用 Python 编写 ETL 任务，按模块拆分为独立 package，有 pytest 测试。\n"
            "技能：Python、SQL、Airflow"
        ),
        "golden": {"R1": "matched", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S13", "name": "朱琳", "desc": "RAG + 并发，Python 表述弱",
        "resume": (
            "姓名：朱琳\n负责 RAG 系统全流程：文档分块、Embedding 向量化、向量检索召回与生成。\n"
            "大模型 API 做了并发控制与超时重试。\n"
            "熟悉 Python。"
        ),
        "golden": {"R1": "insufficient", "R2": "matched", "R3": "matched"},
    },
    {
        "id": "S14", "name": "秦峰", "desc": "运维，与岗位无关",
        "resume": (
            "姓名：秦峰\n3年运维经验，负责服务器监控与日志分析。\n"
            "技能：Linux、Shell、Nginx"
        ),
        "golden": {"R1": "unmatched", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S15", "name": "许雯", "desc": "RAG 全黑盒，只配参数",
        "resume": (
            "姓名：许雯\n使用 LangChain 搭建 RAG 问答系统，完成文档加载、切分与向量检索配置。\n"
            "技能：Python、LangChain、Chroma"
        ),
        "golden": {"R1": "insufficient", "R2": "insufficient", "R3": "insufficient"},
    },
    {
        "id": "S16", "name": "何静", "desc": "前端转 AI，仅 Prompt 练习",
        "resume": (
            "姓名：何静\n3年前端开发，近期学习大模型应用开发，完成简单 Prompt 练习。\n"
            "技能：JavaScript、Vue"
        ),
        "golden": {"R1": "unmatched", "R2": "unmatched", "R3": "insufficient"},
    },
    {
        "id": "S17", "name": "罗成", "desc": "推理部署 + 并发调度",
        "resume": (
            "姓名：罗成\n负责模型推理服务部署，Python 工程化开发，模块化封装推理 API，有单测。\n"
            "实现批量推理并发调度与显存优化。"
        ),
        "golden": {"R1": "matched", "R2": "insufficient", "R3": "matched"},
    },
    {
        "id": "S18", "name": "谢婷", "desc": "只写了解 RAG",
        "resume": "姓名：谢婷\n了解 RAG 基本原理，使用 Python 做过小型实验。",
        "golden": {"R1": "insufficient", "R2": "insufficient", "R3": "insufficient"},
    },
    {
        "id": "S19", "name": "邓超宇", "desc": "工程化 + RAG 全流程，无 API 优化",
        "resume": (
            "姓名：邓超宇\n5年 Python 工程化开发，模块化分层、依赖管理、pytest 单测、CI 流程。\n"
            "主导 RAG 系统落地：文档分块、Embedding 向量化、向量库召回与生成全流程。"
        ),
        "golden": {"R1": "matched", "R2": "matched", "R3": "insufficient"},
    },
    {
        "id": "S20", "name": "曹敏", "desc": "只有技能清单",
        "resume": "姓名：曹敏\n技能：Python、RAG、大模型 API、Docker\n工作年限：2年",
        "golden": {"R1": "insufficient", "R2": "insufficient", "R3": "insufficient"},
    },
]


# ===== 一、AI 结果提取 =====
def _find_bucket(result: Dict[str, Any], keyword: str) -> Optional[str]:
    """在 AI 返回的三分类结果中按关键词定位某条要求，返回所属类别"""
    for bucket in LABELS:
        for item in result.get(bucket, []) or []:
            text = str(item.get("requirement", ""))
            if keyword.lower() in text.lower():
                return bucket
    return None


# ===== 二、不一致归因 =====
def classify_mismatch(golden: str, ai: str) -> str:
    """把不一致项归类，便于说明"AI 错在哪" """
    if ai == golden:
        return "一致"
    if ai == "missing":
        return "AI 漏返回该项"
    if ai == "matched" and golden != "matched":
        return "AI 过宽（把不足判为满足）"
    if golden == "matched" and ai != "matched":
        return "AI 过严（把满足判为不足）"
    if {ai, golden} == {"unmatched", "insufficient"}:
        return "未提及口径差异（unmatched / insufficient 混淆）"
    return "其他"


# ===== 三、评估主流程 =====
async def evaluate(limit: Optional[int] = None) -> Dict[str, Any]:
    samples = SAMPLES[:limit] if limit else SAMPLES
    rows: List[Dict[str, Any]] = []

    for sample in samples:
        # 与线上一致：先做企业知识库检索，再调用 AI
        knowledge = _build_knowledge_context(REQUIREMENTS, sample["resume"])
        started = time.perf_counter()
        try:
            result = await analyze_candidate(
                job_requirements=REQUIREMENTS,
                resume_text=sample["resume"],
                knowledge_context=knowledge,
            )
            elapsed = round(time.perf_counter() - started, 2)
            error = None
        except Exception as e:
            elapsed = round(time.perf_counter() - started, 2)
            result = {}
            error = f"{type(e).__name__}: {e}"

        items = []
        for req in REQUIREMENTS:
            golden = sample["golden"][req["id"]]
            ai = _find_bucket(result, req["keyword"]) or "missing"
            items.append({
                "requirement_id": req["id"],
                "requirement": req["text"],
                "type": req["type"],
                "golden": golden,
                "ai": ai,
                "agree": ai == golden,
                "mismatch_type": classify_mismatch(golden, ai),
            })

        rows.append({
            "id": sample["id"],
            "name": sample["name"],
            "desc": sample["desc"],
            "elapsed": elapsed,
            "error": error,
            "ai_mode": result.get("ai_mode"),
            "ai_model": result.get("ai_model"),
            "knowledge_used": result.get("knowledge_used"),
            "items": items,
        })

    return {"golden_version": GOLDEN_VERSION, "rows": rows, "summary": _summarize(rows)}


def _summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """计算一致率、混淆矩阵与不一致分类"""
    items = [item for row in rows for item in row["items"]]
    total = len(items)
    agree = sum(1 for item in items if item["agree"])

    # 全体一致率
    overall_rate = round(agree / total * 100, 1) if total else 0.0

    # 分要求一致率
    per_requirement: Dict[str, Dict[str, Any]] = {}
    for req in REQUIREMENTS:
        subset = [item for item in items if item["requirement_id"] == req["id"]]
        hit = sum(1 for item in subset if item["agree"])
        per_requirement[req["id"]] = {
            "text": req["text"],
            "type": req["type"],
            "total": len(subset),
            "agree": hit,
            "rate": round(hit / len(subset) * 100, 1) if subset else 0.0,
        }

    # 分人工类别一致率
    per_golden_label: Dict[str, Dict[str, Any]] = {}
    for label in LABELS:
        subset = [item for item in items if item["golden"] == label]
        hit = sum(1 for item in subset if item["ai"] == label)
        per_golden_label[label] = {
            "total": len(subset),
            "agree": hit,
            "rate": round(hit / len(subset) * 100, 1) if subset else 0.0,
        }

    # 混淆矩阵：golden -> ai 计数
    matrix: Dict[str, Dict[str, int]] = {g: {a: 0 for a in LABELS + ("missing",)} for g in LABELS}
    for item in items:
        matrix[item["golden"]][item["ai"]] += 1

    # 不一致分类计数
    mismatch_counter = Counter(
        item["mismatch_type"] for item in items if not item["agree"]
    )

    # 二分类一致率：只区分「满足」与「不满足（含证据不足）」
    # 用于剥离 unmatched / insufficient 的口径分歧，单独衡量"够不够格"的判断能力
    def _binary(label: str) -> str:
        return "matched" if label == "matched" else "not_matched"

    binary_agree = sum(1 for item in items if _binary(item["golden"]) == _binary(item["ai"]))

    elapsed_list = [row["elapsed"] for row in rows if not row["error"]]
    return {
        "total_items": total,
        "agree_items": agree,
        "overall_rate": overall_rate,
        "binary_agree_items": binary_agree,
        "binary_rate": round(binary_agree / total * 100, 1) if total else 0.0,
        "per_requirement": per_requirement,
        "per_golden_label": per_golden_label,
        "confusion_matrix": matrix,
        "mismatch_types": dict(mismatch_counter),
        "avg_elapsed": round(sum(elapsed_list) / len(elapsed_list), 2) if elapsed_list else 0.0,
        "failed_samples": [row["id"] for row in rows if row["error"]],
    }


# ===== 四、报表输出 =====
def _pad(text: Any, width: int) -> str:
    """中英文混排按显示宽度补齐"""
    value = str(text if text is not None else "-")
    display = sum(2 if ord(ch) > 127 else 1 for ch in value)
    while display > width and len(value) > 1:
        value = value[:-1]
        display = sum(2 if ord(ch) > 127 else 1 for ch in value)
    return value + " " * max(0, width - display)


def print_report(result: Dict[str, Any]) -> None:
    rows = result["rows"]
    summary = result["summary"]

    print("=" * 104)
    print("AI 结论与人工标注一致性评估")
    print(f"标注版本：{result['golden_version']}（先锁死标注，再跑 AI）")
    print(f"样本数：{len(rows)}    要求项：{len(REQUIREMENTS)}    对比总项数：{summary['total_items']}")
    print("=" * 104)

    header = (
        _pad("编号", 8) + _pad("姓名", 10) + _pad("场景", 26)
        + _pad("R1 Python", 22) + _pad("R2 RAG", 22) + _pad("R3 API优化", 22) + _pad("耗时", 7)
    )
    print(header)
    print("-" * 104)

    for row in rows:
        if row["error"]:
            print(_pad(row["id"], 8) + _pad(row["name"], 10) + _pad(row["desc"], 26)
                  + _pad("调用失败", 22) + _pad(row["error"][:18], 22))
            continue

        cells = []
        for item in row["items"]:
            symbol = "✓" if item["agree"] else "✗"
            cells.append(f"{LABEL_CN[item['ai']]}{symbol}")
        print(
            _pad(row["id"], 8) + _pad(row["name"], 10) + _pad(row["desc"], 26)
            + _pad(cells[0], 22) + _pad(cells[1], 22) + _pad(cells[2], 22)
            + _pad(f"{row['elapsed']}s", 7)
        )

    print("-" * 104)
    print("【总体一致率】")
    print(f"  三分类严格一致：{summary['agree_items']}/{summary['total_items']} = {summary['overall_rate']}%")
    print(f"  二分类合并口径：{summary['binary_agree_items']}/{summary['total_items']} = {summary['binary_rate']}%"
          "（仅区分「满足」与「不满足/证据不足」，剥离 unmatch/insufficient 的口径分歧）")

    print("\n【按职位要求】")
    for req_id, stat in summary["per_requirement"].items():
        print(f"  {req_id} {stat['text']}（{stat['type']}）：{stat['agree']}/{stat['total']} = {stat['rate']}%")

    print("\n【按人工判定类别】")
    for label, stat in summary["per_golden_label"].items():
        if stat["total"] == 0:
            continue
        print(f"  人工判为「{LABEL_CN[label]}」：{stat['agree']}/{stat['total']} = {stat['rate']}%")

    print("\n【混淆矩阵】行=人工标注，列=AI 判定")
    head = _pad("人工\\AI", 12) + "".join(_pad(LABEL_CN[a], 12) for a in LABELS + ("missing",))
    print("  " + head)
    for golden, counter in summary["confusion_matrix"].items():
        line = _pad(LABEL_CN[golden], 12) + "".join(_pad(counter[a], 12) for a in LABELS + ("missing",))
        print("  " + line)

    print("\n【不一致归因】")
    if not summary["mismatch_types"]:
        print("  无不一致项")
    for kind, count in sorted(summary["mismatch_types"].items(), key=lambda x: -x[1]):
        print(f"  {kind}：{count} 项")

    print(f"\n【耗时】平均每份 {summary['avg_elapsed']}s")
    if summary["failed_samples"]:
        print(f"【失败样本】{summary['failed_samples']}")


def print_mismatch_detail(result: Dict[str, Any]) -> None:
    """逐条打印不一致项及 AI 给出的理由"""
    rows = result["rows"]
    print("\n" + "=" * 104)
    print("不一致明细")
    print("=" * 104)
    found = False
    for row in rows:
        for item in row["items"]:
            if item["agree"]:
                continue
            found = True
            print(
                f"{row['id']} {row['name']}（{row['desc']}）\n"
                f"  要求：{item['requirement']}（{item['type']}）\n"
                f"  人工：{LABEL_CN[item['golden']]}    AI：{LABEL_CN[item['ai']]}\n"
                f"  归因：{item['mismatch_type']}"
            )
    if not found:
        print("全部一致，无不一致项")


async def main() -> None:
    parser = argparse.ArgumentParser(description="AI 结论与人工标注一致性评估")
    parser.add_argument("--limit", type=int, help="只跑前 N 份样本（联调用，省额度）")
    parser.add_argument("--json", help="把完整结果（含标注与 AI 判定）另存为 JSON")
    parser.add_argument("--detail", action="store_true", help="额外打印不一致明细")
    args = parser.parse_args()

    result = await evaluate(limit=args.limit)
    print_report(result)
    if args.detail:
        print_mismatch_detail(result)

    if args.json:
        Path(args.json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON 结果已保存：{args.json}")


if __name__ == "__main__":
    asyncio.run(main())