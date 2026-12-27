"""简历解析成功率评估脚本

作用：
1. 生成 20 份贴近真实排版的多格式简历样本（Word / PDF / 图片），并输出标注清单；
2. 批量调用 app.services.resume_parser 与 extract_basic_fields，统计解析成功率；
3. 支持评估真实简历目录（无标注时只统计文本提取成功率与耗时）。

用法（在 backend 目录下执行）：
    python tests/eval_resume_parser.py                 # 生成合成样本并评估
    python tests/eval_resume_parser.py --keep          # 复用已有样本，不再重新生成
    python tests/eval_resume_parser.py --dir "D:\\我的简历"   # 评估真实简历目录（无标注）
    python tests/eval_resume_parser.py --json out.json # 额外输出 JSON 结果
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 保证可以直接以脚本方式运行（把 backend 加入模块搜索路径）
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.extractor import extract_basic_fields  # noqa: E402
from app.services.resume_parser import parse_resume_file  # noqa: E402

# 样本默认输出目录
SAMPLE_DIR = Path(__file__).resolve().parent / "resume_samples"
MANIFEST_PATH = SAMPLE_DIR / "manifest.json"

# 系统中文字体（Windows 自带）
FONT_HEI = r"C:\Windows\Fonts\simhei.ttf"
FONT_MSYH = r"C:\Windows\Fonts\msyh.ttc"

# 判定"解析成功"的最小字符数
MIN_OK_CHARS = 20


# ===== 一、样本定义 =====
# 每条包含：文件名、格式、期望姓名、期望公司，以及正文行
SAMPLE_SPECS: List[Dict[str, Any]] = [
    {
        "file": "01_docx_field.docx", "format": "docx",
        "name": "张伟", "company": "字节跳动",
        "lines": [
            "姓名：张伟",
            "当前公司：字节跳动",
            "工作年限：5年",
            "技能：Python、FastAPI、Docker",
            "项目经历：负责推荐系统后端服务开发，支撑日均千万级请求。",
        ],
    },
    {
        "file": "02_docx_header.docx", "format": "docx",
        "name": "李娜", "company": "阿里巴巴集团",
        "lines": [
            "李娜",
            "电话：13800001111",
            "现就职于 阿里巴巴集团",
            "4年大模型应用开发经验，主导智能客服问答链路建设。",
            "技能：Prompt 工程、RAG、Agent",
        ],
    },
    {
        "file": "03_docx_table.docx", "format": "docx",
        "name": "王芳", "company": "腾讯科技有限公司",
        "lines": ["TABLE"],  # 特殊标记：用表格排版
    },
    {
        "file": "04_docx_mixed.docx", "format": "docx",
        "name": "陈杰", "company": "美团",
        "lines": [
            "姓名：陈杰",
            "当前公司：美团",
            "6年 Java 与 Go 后端开发经验，负责履约系统架构设计。",
            "熟悉微服务拆分、分布式事务与高并发调优。",
        ],
    },
    {
        "file": "05_docx_nocompany.docx", "format": "docx",
        "name": "刘洋", "company": None,
        "lines": [
            "姓名：刘洋",
            "求职意向：Python 后端开发",
            "3年 Python 开发经验，参与自动化测试平台建设。",
            "技能：Python、Pytest、MySQL",
        ],
    },
    {
        "file": "06_docx_workunit.docx", "format": "docx",
        "name": "赵敏", "company": "京东集团",
        "lines": [
            "姓名：赵敏",
            "工作单位：京东集团",
            "7年供应链系统开发经验，负责库存调度算法落地。",
            "技能：Java、Spring、Redis",
        ],
    },
    {
        "file": "07_docx_title.docx", "format": "docx",
        "name": "孙磊", "company": "网易杭州研究院",
        "lines": [
            "个人简历",
            "孙磊",
            "求职意向：大模型应用开发工程师",
            "5年算法工程经验，负责内容推荐与文本分类模型工程化。",
            "公司名称：网易杭州研究院",
        ],
    },
    {
        "file": "08_docx_long.docx", "format": "docx",
        "name": "周洁", "company": "携程旅行",
        "lines": [
            "姓名：周洁",
            "当前公司：携程旅行",
            "教育背景：某大学 计算机科学与技术 本科",
            "工作经历：负责酒店搜索排序服务，QPS 峰值 8000。",
            "项目经历：主导搜索链路重构，接口耗时下降 40%。",
            "技能：Java、Elasticsearch、Kafka",
            "自我评价：沟通顺畅，能独立承担模块设计。",
        ],
    },
    {
        "file": "09_pdf_field.pdf", "format": "pdf",
        "name": "吴强", "company": "百度",
        "lines": [
            "姓名：吴强",
            "当前公司：百度",
            "工作年限：4年",
            "技能：Python、PyTorch、模型部署",
            "项目经历：负责搜索相关性模型线上服务与 A/B 实验平台。",
        ],
    },
    {
        "file": "10_pdf_header.pdf", "format": "pdf",
        "name": "郑昊", "company": "小米科技",
        "lines": [
            "郑昊",
            "邮箱：zheng****@example.com",
            "目前就职于 小米科技",
            "5年后端开发经验，负责 IoT 设备管理平台。",
            "技能：Go、gRPC、MySQL",
        ],
    },
    {
        "file": "11_pdf_workfield.pdf", "format": "pdf",
        "name": "冯雪", "company": "快手",
        "lines": [
            "姓名：冯雪",
            "工作单位：快手",
            "3年推荐算法工程经验，负责召回与排序服务。",
            "技能：Python、Spark、TensorFlow",
        ],
    },
    {
        "file": "12_pdf_nocompany.pdf", "format": "pdf",
        "name": "陈立", "company": None,
        "lines": [
            "姓名：陈立",
            "求职意向：数据开发工程师",
            "2年数据仓库建设经验，负责离线与实时数仓开发。",
            "技能：SQL、Hive、Flink",
        ],
    },
    {
        "file": "13_pdf_twocolumn.pdf", "format": "pdf",
        "name": "韩雪", "company": "哔哩哔哩",
        "lines": ["TWO_COLUMN"],
    },
    {
        "file": "14_pdf_english.pdf", "format": "pdf",
        "name": "Linda Wang", "company": "滴滴出行",
        "lines": [
            "姓名：Linda Wang",
            "当前公司：滴滴出行",
            "4年国际化业务后端开发经验，负责多语言网关建设。",
            "技能：Java、Spring Cloud、Redis",
        ],
    },
    {
        "file": "15_img_hd.png", "format": "image",
        "name": "曹阳", "company": "拼多多",
        "lines": [
            "姓名：曹阳",
            "当前公司：拼多多",
            "5年电商交易系统开发经验，负责下单链路稳定性。",
            "技能：Java、MySQL、RocketMQ",
        ],
        "font_size": 26,
    },
    {
        "file": "16_img_normal.png", "format": "image",
        "name": "沈梦", "company": "华为技术有限公司",
        "lines": [
            "姓名：沈梦",
            "现就职于 华为技术有限公司",
            "6年通信软件研发经验，负责协议栈模块开发。",
            "技能：C++、Linux、网络编程",
        ],
        "font_size": 22,
    },
    {
        "file": "17_img_small.jpg", "format": "image",
        "name": "何军", "company": "商汤科技",
        "lines": [
            "姓名：何军",
            "公司名称：商汤科技",
            "3年计算机视觉算法工程经验，负责模型推理加速。",
            "技能：Python、CUDA、TensorRT",
        ],
        "font_size": 17,
        "jpeg_quality": 60,
    },
    {
        "file": "18_img_blur.jpg", "format": "image",
        "name": "许静", "company": "小红书",
        "lines": [
            "姓名：许静",
            "当前公司：小红书",
            "4年内容社区后端开发经验，负责笔记推荐接口。",
            "技能：Go、Redis、Kafka",
        ],
        "font_size": 22,
        "blur": 0.9,
        "jpeg_quality": 45,
    },
    {
        "file": "19_img_gray.png", "format": "image",
        "name": "邓伟", "company": "大疆创新",
        "lines": [
            "姓名：邓伟",
            "现就职于 大疆创新",
            "5年嵌入式与云平台开发经验，负责设备固件升级服务。",
            "技能：C、Python、Docker",
        ],
        "font_size": 24,
        "bg": "#f0f0f0",
    },
    {
        "file": "20_img_rotate.png", "format": "image",
        "name": "袁媛", "company": "蔚来汽车",
        "lines": [
            "姓名：袁媛",
            "当前公司：蔚来汽车",
            "4年车联网平台开发经验，负责车况数据上报链路。",
            "技能：Java、Kafka、InfluxDB",
        ],
        "font_size": 23,
        "rotate": 1.5,
    },
]


# ===== 二、样本生成 =====
def _write_docx(path: Path, spec: Dict[str, Any]) -> None:
    """生成 Word 样本（支持普通段落与表格式排版）"""
    from docx import Document

    document = Document()

    if spec["lines"] == ["TABLE"]:
        # 表格式简历：字段名与值分列，考验表格解析能力
        table = document.add_table(rows=0, cols=2)
        rows = [
            ("姓名", spec["name"]),
            ("当前公司", spec["company"]),
            ("工作年限", "5年"),
            ("技能", "Python、FastAPI、MySQL"),
            ("项目经历", "负责订单中心服务重构，接口耗时下降 35%。"),
        ]
        for key, value in rows:
            cells = table.add_row().cells
            cells[0].text = key
            cells[1].text = value or ""
        document.save(str(path))
        return

    for line in spec["lines"]:
        document.add_paragraph(line)
    document.save(str(path))


def _write_pdf(path: Path, spec: Dict[str, Any]) -> None:
    """生成 PDF 样本（支持单栏与双栏排版）"""
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.add_font("hei", fname=FONT_HEI)
    pdf.add_page()
    pdf.set_font("hei", size=11)

    if spec["lines"] == ["TWO_COLUMN"]:
        # 双栏排版：考验文本层提取的顺序与完整性
        left = "姓名：韩雪\n公司名称：哔哩哔哩\n工作年限：6年\n技能：Java、Spring、Redis"
        right = "项目经历：负责会员增长系统\n接口性能优化\n活动配置平台建设\n数据报表服务"
        pdf.set_xy(15, 25)
        pdf.multi_cell(85, 7, left)
        pdf.set_xy(110, 25)
        pdf.multi_cell(85, 7, right)
        pdf.output(str(path))
        return

    # 显式指定宽度（0 在部分版本会触发"横向空间不足"异常）
    usable_width = pdf.w - pdf.l_margin - pdf.r_margin
    for line in spec["lines"]:
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(usable_width, 7, line)
    pdf.output(str(path))


def _write_image(path: Path, spec: Dict[str, Any]) -> None:
    """生成图片样本（可控制字号、模糊、旋转、背景色、JPEG 质量）"""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    font_size = spec.get("font_size", 24)
    font = ImageFont.truetype(FONT_MSYH, font_size)
    line_height = int(font_size * 1.8)
    width = 820
    height = 50 + line_height * len(spec["lines"]) + 40

    image = Image.new("RGB", (width, height), spec.get("bg", "white"))
    draw = ImageDraw.Draw(image)
    y = 30
    for line in spec["lines"]:
        draw.text((30, y), line, fill="black", font=font)
        y += line_height

    # 模拟拍摄/压缩造成的画质下降
    blur = spec.get("blur", 0)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))

    rotate = spec.get("rotate", 0)
    if rotate:
        image = image.rotate(rotate, expand=True, fillcolor=spec.get("bg", "white"))

    quality = spec.get("jpeg_quality")
    if quality:
        image.save(str(path), format="JPEG", quality=quality)
    else:
        image.save(str(path), format="PNG")


def generate_samples(force: bool = True) -> Path:
    """生成 20 份样本并写入标注清单"""
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)

    manifest: List[Dict[str, Any]] = []
    for spec in SAMPLE_SPECS:
        path = SAMPLE_DIR / spec["file"]
        if force or not path.exists():
            if spec["format"] == "docx":
                _write_docx(path, spec)
            elif spec["format"] == "pdf":
                _write_pdf(path, spec)
            else:
                _write_image(path, spec)
        manifest.append({
            "file": spec["file"],
            "format": spec["format"],
            "expected_name": spec["name"],
            "expected_company": spec["company"],
        })

    MANIFEST_PATH.write_text(
        json.dumps({"samples": manifest}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return SAMPLE_DIR


# ===== 三、评估 =====
def _normalize(text: Optional[str]) -> str:
    """去掉空白与常见公司后缀，便于做宽松比对"""
    if not text:
        return ""
    value = re.sub(r"\s+", "", str(text))
    for suffix in ("有限公司", "股份有限公司", "有限责任公司", "集团", "科技"):
        value = value.replace(suffix, "")
    return value


def _is_match(extracted: Optional[str], expected: Optional[str]) -> bool:
    """宽松匹配：提取值与期望值互相包含即算命中"""
    a, b = _normalize(extracted), _normalize(expected)
    if not a or not b:
        return False
    return a == b or b in a or a in b


def evaluate(sample_dir: Path, manifest_path: Optional[Path]) -> Dict[str, Any]:
    """批量评估目录下的简历文件"""
    manifest_map: Dict[str, Dict[str, Any]] = {}
    if manifest_path and manifest_path.exists():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for item in data.get("samples", []):
            manifest_map[item["file"]] = item

    files = sorted(
        p for p in sample_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".docx", ".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
    )

    rows: List[Dict[str, Any]] = []
    for path in files:
        expected = manifest_map.get(path.name, {})
        started = time.perf_counter()
        result = parse_resume_file(path.name, path.read_bytes())
        elapsed = round(time.perf_counter() - started, 3)

        text = result.get("text") or ""
        fields = extract_basic_fields(text) if text else {"name": "", "current_company": ""}

        ok = (not result.get("error")) and result.get("char_count", 0) >= MIN_OK_CHARS
        rows.append({
            "file": path.name,
            "format": expected.get("format") or path.suffix.lstrip("."),
            "ok": ok,
            "char_count": result.get("char_count", 0),
            "parse_mode": result.get("parse_mode"),
            "elapsed": elapsed,
            "has_expected": bool(expected),
            "expected_name": expected.get("expected_name"),
            "expected_company": expected.get("expected_company"),
            "got_name": fields.get("name", ""),
            "got_company": fields.get("current_company", ""),
            "name_ok": _is_match(fields.get("name"), expected.get("expected_name")) if expected else None,
            "company_ok": _is_match(fields.get("current_company"), expected.get("expected_company")) if expected else None,
            "error": result.get("error"),
        })

    return {
        "sample_dir": str(sample_dir),
        "total": len(rows),
        "rows": rows,
        "summary": _summarize(rows),
    }


def _summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """汇总成功率、字段准确率与耗时"""
    total = len(rows)
    if total == 0:
        return {}

    ok_rows = [r for r in rows if r["ok"]]
    labeled = [r for r in rows if r["has_expected"]]
    # 姓名/公司准确率只在"解析成功且有期望值"的样本上统计
    name_base = [r for r in labeled if r["ok"]]
    company_base = [r for r in labeled if r["ok"] and r.get("expected_company")]

    by_format: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        bucket = by_format.setdefault(r["format"], {"total": 0, "ok": 0, "elapsed": []})
        bucket["total"] += 1
        bucket["ok"] += 1 if r["ok"] else 0
        bucket["elapsed"].append(r["elapsed"])

    format_stats = {}
    for fmt, bucket in by_format.items():
        format_stats[fmt] = {
            "total": bucket["total"],
            "ok": bucket["ok"],
            "rate": round(bucket["ok"] / bucket["total"] * 100, 1),
            "avg_elapsed": round(sum(bucket["elapsed"]) / len(bucket["elapsed"]), 3),
        }

    return {
        "text_ok": len(ok_rows),
        "text_rate": round(len(ok_rows) / total * 100, 1),
        "name_hit": sum(1 for r in name_base if r["name_ok"]),
        "name_base": len(name_base),
        "name_rate": round(sum(1 for r in name_base if r["name_ok"]) / len(name_base) * 100, 1) if name_base else 0.0,
        "company_hit": sum(1 for r in company_base if r["company_ok"]),
        "company_base": len(company_base),
        "company_rate": round(sum(1 for r in company_base if r["company_ok"]) / len(company_base) * 100, 1) if company_base else 0.0,
        "avg_elapsed": round(sum(r["elapsed"] for r in rows) / total, 3),
        "max_elapsed": round(max(r["elapsed"] for r in rows), 3),
        "by_format": format_stats,
    }


# ===== 四、输出 =====
def _pad(text: Any, width: int) -> str:
    """按显示宽度截断/补齐（中文按 2 个字符宽度近似处理）"""
    value = str(text if text is not None else "-")
    # 中文字符按 2 宽度计算，保证控制台对齐
    display_len = sum(2 if ord(ch) > 127 else 1 for ch in value)
    while display_len > width and len(value) > 1:
        value = value[:-1]
        display_len = sum(2 if ord(ch) > 127 else 1 for ch in value)
    return value + " " * max(0, width - display_len)


def print_report(result: Dict[str, Any]) -> None:
    """打印明细与汇总"""
    rows = result["rows"]
    summary = result["summary"]

    print("=" * 116)
    print("简历解析成功率评估")
    print(f"样本目录：{result['sample_dir']}")
    print(f"样本数量：{result['total']}")
    print("=" * 116)

    header = (
        _pad("#", 4) + _pad("文件", 32) + _pad("格式", 8) + _pad("字符", 6)
        + _pad("解析", 6) + _pad("姓名", 16) + _pad("公司", 28) + _pad("耗时", 8)
    )
    print(header)
    print("-" * 116)

    for index, r in enumerate(rows, start=1):
        name_cell = f"{r['got_name'] or '-'}"
        if r["has_expected"]:
            name_cell += " ✓" if r["name_ok"] else " ✗"
        company_cell = f"{r['got_company'] or '-'}"
        if r["has_expected"] and r["expected_company"]:
            company_cell += " ✓" if r["company_ok"] else " ✗"
        print(
            _pad(index, 4) + _pad(r["file"], 32) + _pad(r["format"], 8)
            + _pad(r["char_count"], 6) + _pad("成功" if r["ok"] else "失败", 6)
            + _pad(name_cell, 16) + _pad(company_cell, 28) + _pad(f"{r['elapsed']}s", 8)
        )

    print("-" * 116)
    print("【汇总】")
    print(f"  文本解析成功率 ：{summary['text_ok']}/{result['total']}  ({summary['text_rate']}%)")
    print(f"  姓名识别准确率 ：{summary['name_hit']}/{summary['name_base']}  ({summary['name_rate']}%)")
    print(f"  公司识别准确率 ：{summary['company_hit']}/{summary['company_base']}  ({summary['company_rate']}%)")
    print(f"  平均耗时       ：{summary['avg_elapsed']}s  最大 {summary['max_elapsed']}s")
    print("【按格式】")
    for fmt, stat in summary["by_format"].items():
        print(
            f"  {fmt:<6}: {stat['ok']}/{stat['total']}  ({stat['rate']}%)"
            f"  平均 {stat['avg_elapsed']}s"
        )

    failed = [r for r in rows if not r["ok"]]
    if failed:
        print("【失败样本】")
        for r in failed:
            print(f"  - {r['file']}: {r['error'] or '解析字符不足'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="简历解析成功率评估")
    parser.add_argument("--dir", help="待评估的简历目录（默认使用内置合成样本目录）")
    parser.add_argument("--keep", action="store_true", help="复用已有合成样本，不重新生成")
    parser.add_argument("--json", help="把评估结果另存为 JSON 文件")
    args = parser.parse_args()

    if args.dir:
        target_dir = Path(args.dir)
        if not target_dir.is_dir():
            print(f"目录不存在：{target_dir}")
            sys.exit(1)
        manifest = target_dir / "manifest.json"
        result = evaluate(target_dir, manifest if manifest.exists() else None)
    else:
        generate_samples(force=not args.keep)
        result = evaluate(SAMPLE_DIR, MANIFEST_PATH)

    print_report(result)

    if args.json:
        Path(args.json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON 结果已保存：{args.json}")


if __name__ == "__main__":
    main()