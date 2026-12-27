"""简历解析「难样本」评估：模拟真实简历中的噪声与意外排版

与 eval_resume_parser.py（干净样本集）的区别：
- 干净集验证"功能是否正确"，难样本集估算"真实场景成功率"；
- 难样本加入手机拍照透视、阴影、反光、褶皱、印章、水印、强压缩、
  低分辨率、灰度低对比、倾斜、双栏/三栏错序、姓名在页眉、扫描版 PDF 等；
- 本轮只做基线测量，不针对失败样本调规则，避免"样本内过拟合"。

用法（在 backend 目录下执行）：
    python tests/eval_resume_parser_hard.py              # 生成难样本并评估
    python tests/eval_resume_parser_hard.py --keep        # 复用已生成样本
    python tests/eval_resume_parser_hard.py --json r.json # 另存 JSON 结果
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

TEST_DIR = Path(__file__).resolve().parent
if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

# 复用干净样本集的评估与报表逻辑
from eval_resume_parser import evaluate, print_report  # noqa: E402

HARD_DIR = TEST_DIR / "resume_samples_hard"
HARD_MANIFEST = HARD_DIR / "manifest.json"

FONT_HEI = r"C:\Windows\Fonts\simhei.ttf"
FONT_MSYH = r"C:\Windows\Fonts\msyh.ttc"

# 模拟桌面/纸张底色
DESK_COLOR = (236, 231, 222)


# ===== 一、样本定义 =====
SAMPLE_SPECS: List[Dict[str, Any]] = [
    # ---------- Word：排版类意外 ----------
    {
        "file": "h01_docx_plain.docx", "format": "docx", "builder": "plain",
        "name": "张伟", "company": "字节跳动",
        "lines": ["姓名：张伟", "当前公司：字节跳动", "5年后端开发经验，负责推荐系统。", "技能：Python、FastAPI"],
    },
    {
        "file": "h02_docx_multicol_table.docx", "format": "docx", "builder": "multicol_table",
        "name": "王芳", "company": "腾讯科技有限公司",
        "lines": [],
    },
    {
        "file": "h03_docx_name_no_label.docx", "format": "docx", "builder": "plain",
        "name": "张伟", "company": "字节跳动",
        "lines": ["张伟 | 男 | 28岁 | 13800001111", "字节跳动 | 高级后端工程师", "5年Python开发经验", "技能：FastAPI、MySQL"],
    },
    {
        "file": "h04_docx_company_in_exp.docx", "format": "docx", "builder": "plain",
        "name": "刘洋", "company": "美团",
        "lines": [
            "姓名：刘洋", "求职意向：后端开发工程师",
            "工作经历：", "2021.03 - 至今  美团  高级开发工程师",
            "负责到店业务订单系统开发，日均订单千万级。", "技能：Java、Redis、Kafka",
        ],
    },
    {
        "file": "h05_docx_name_in_header.docx", "format": "docx", "builder": "header",
        "name": "赵敏", "company": "京东集团",
        "lines": [],
    },
    {
        "file": "h06_docx_mixed_lang.docx", "format": "docx", "builder": "plain",
        "name": "孙磊", "company": "网易杭州研究院",
        "lines": ["姓名：孙磊", "公司名称：网易杭州研究院", "5年 Search Engine 相关经验", "技能：Python、Elasticsearch、RAG"],
    },
    {
        "file": "h07_docx_company_english.docx", "format": "docx", "builder": "plain",
        "name": "周洁", "company": "字节跳动（ByteDance）",
        "lines": ["姓名：周洁", "当前公司：字节跳动（ByteDance）", "4年广告投放系统开发经验", "技能：Go、MySQL"],
    },
    {
        "file": "h08_docx_name_with_position.docx", "format": "docx", "builder": "plain",
        "name": "吴强", "company": "百度",
        "lines": ["姓名：吴强    应聘岗位：大模型应用开发", "当前公司：百度", "4年搜索相关性经验", "技能：Python、PyTorch"],
    },
    {
        "file": "h09_docx_section_table.docx", "format": "docx", "builder": "section_table",
        "name": "郑昊", "company": "小米科技",
        "lines": [],
    },

    # ---------- PDF：排版与扫描类意外 ----------
    {
        "file": "h10_pdf_plain.pdf", "format": "pdf", "builder": "pdf_plain",
        "name": "冯雪", "company": "快手",
        "lines": ["姓名：冯雪", "工作单位：快手", "3年推荐算法工程经验", "技能：Python、Spark"],
    },
    {
        "file": "h11_pdf_two_column.pdf", "format": "pdf", "builder": "pdf_two_column",
        "name": "韩雪", "company": "哔哩哔哩",
        "lines": [],
    },
    {
        "file": "h12_pdf_three_column.pdf", "format": "pdf", "builder": "pdf_three_column",
        "name": "曹阳", "company": "拼多多",
        "lines": [],
    },
    {
        "file": "h13_pdf_scanned.pdf", "format": "pdf", "builder": "pdf_scanned",
        "name": "沈梦", "company": "华为技术有限公司",
        "lines": ["姓名：沈梦", "现就职于 华为技术有限公司", "6年通信软件研发经验", "技能：C++、Linux"],
    },
    {
        "file": "h14_pdf_no_label.pdf", "format": "pdf", "builder": "pdf_plain",
        "name": "何军", "company": "商汤科技",
        "lines": ["何军  男  30岁  13800002222", "商汤科技  算法工程师", "3年计算机视觉工程经验", "技能：Python、CUDA"],
    },
    {
        "file": "h15_pdf_company_in_exp.pdf", "format": "pdf", "builder": "pdf_plain",
        "name": "许静", "company": "小红书",
        "lines": [
            "姓名：许静", "工作经历：2019.07-2023.08 小红书 后端开发工程师",
            "负责内容社区推荐接口开发。", "技能：Go、Redis",
        ],
    },
    {
        "file": "h16_pdf_tiny_font.pdf", "format": "pdf", "builder": "pdf_tiny",
        "name": "邓伟", "company": "大疆创新",
        "lines": ["姓名：邓伟", "现就职于 大疆创新", "5年嵌入式开发经验", "技能：C、Python、Docker"],
    },

    # ---------- 图片：拍摄与劣化类意外 ----------
    {
        "file": "h17_img_photo_perspective.png", "format": "image", "builder": "img", "degrade": "photo",
        "name": "袁媛", "company": "蔚来汽车",
        "lines": ["姓名：袁媛", "当前公司：蔚来汽车", "4年车联网平台开发经验", "技能：Java、Kafka"],
    },
    {
        "file": "h18_img_low_res.png", "format": "image", "builder": "img", "degrade": "low_res",
        "name": "李娜", "company": "阿里巴巴集团",
        "lines": ["姓名：李娜", "现就职于 阿里巴巴集团", "4年大模型应用开发经验", "技能：Prompt、RAG"],
    },
    {
        "file": "h19_img_jpeg_heavy.jpg", "format": "image", "builder": "img", "degrade": "jpeg_heavy",
        "name": "陈杰", "company": "美团",
        "lines": ["姓名：陈杰", "当前公司：美团", "6年Java与Go后端开发经验", "技能：微服务、MySQL"],
    },
    {
        "file": "h20_img_blur.png", "format": "image", "builder": "img", "degrade": "blur",
        "name": "陈立", "company": "哔哩哔哩",
        "lines": ["姓名：陈立", "公司名称：哔哩哔哩", "2年数据仓库建设经验", "技能：SQL、Hive、Flink"],
    },
    {
        "file": "h21_img_gray_lowcontrast.png", "format": "image", "builder": "img", "degrade": "gray_lowcontrast",
        "name": "赵敏", "company": "京东集团",
        "lines": ["姓名：赵敏", "工作单位：京东集团", "7年供应链系统开发经验", "技能：Java、Spring"],
    },
    {
        "file": "h22_img_rotate.png", "format": "image", "builder": "img", "degrade": "rotate",
        "name": "孙磊", "company": "网易杭州研究院",
        "lines": ["姓名：孙磊", "公司名称：网易杭州研究院", "5年算法工程经验", "技能：Python、Elasticsearch"],
    },
    {
        "file": "h23_img_stamp.png", "format": "image", "builder": "img", "degrade": "stamp",
        "name": "周洁", "company": "携程旅行",
        "lines": ["姓名：周洁", "当前公司：携程旅行", "3年酒店搜索排序服务开发", "技能：Java、Elasticsearch"],
    },
    {
        "file": "h24_img_watermark.png", "format": "image", "builder": "img", "degrade": "watermark",
        "name": "吴强", "company": "百度",
        "lines": ["姓名：吴强", "当前公司：百度", "4年搜索相关性模型服务", "技能：Python、PyTorch"],
    },
    {
        "file": "h25_img_chat_screenshot.png", "format": "image", "builder": "img", "degrade": "chat",
        "name": "郑昊", "company": "小米科技",
        "lines": ["姓名：郑昊", "目前就职于 小米科技", "5年IoT设备管理平台开发", "技能：Go、gRPC"],
    },
    {
        "file": "h26_img_glare.png", "format": "image", "builder": "img", "degrade": "glare",
        "name": "冯雪", "company": "快手",
        "lines": ["姓名：冯雪", "工作单位：快手", "3年推荐算法工程经验", "技能：Python、Spark"],
    },
    {
        "file": "h27_img_crease.png", "format": "image", "builder": "img", "degrade": "crease",
        "name": "韩雪", "company": "哔哩哔哩",
        "lines": ["姓名：韩雪", "公司名称：哔哩哔哩", "6年会员增长系统开发", "技能：Java、Redis"],
    },
]


# ===== 二、Word 生成 =====
def _write_docx_plain(path: Path, spec: Dict[str, Any]) -> None:
    from docx import Document

    document = Document()
    for line in spec["lines"]:
        document.add_paragraph(line)
    document.save(str(path))


def _write_docx_multicol_table(path: Path, spec: Dict[str, Any]) -> None:
    """多列表格简历：姓名夹在单元格中，考验表格解析"""
    from docx import Document

    document = Document()
    table = document.add_table(rows=0, cols=4)
    rows = [
        ("姓名", "王芳", "性别", "女"),
        ("当前公司", "腾讯科技有限公司", "工作年限", "5年"),
        ("技能", "Python、FastAPI、MySQL", "学历", "本科"),
        ("项目经历", "负责支付网关重构，耗时下降 30%", "", ""),
    ]
    for row in rows:
        cells = table.add_row().cells
        for index, value in enumerate(row):
            cells[index].text = value
    document.save(str(path))


def _write_docx_header(path: Path, spec: Dict[str, Any]) -> None:
    """姓名只写在页眉中（正文不含姓名标签），考验边界处理"""
    from docx import Document

    document = Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "姓名：赵敏"
    document.add_paragraph("工作单位：京东集团")
    document.add_paragraph("7年供应链系统开发经验，负责库存调度算法。")
    document.add_paragraph("技能：Java、Spring、Redis")
    document.save(str(path))


def _write_docx_section_table(path: Path, spec: Dict[str, Any]) -> None:
    """分区表格：基本信息表 + 工作经历表，跨表排版"""
    from docx import Document

    document = Document()
    document.add_paragraph("基本信息")
    basic = document.add_table(rows=0, cols=2)
    for key, value in [("姓名", "郑昊"), ("当前公司", "小米科技"), ("工作年限", "5年")]:
        cells = basic.add_row().cells
        cells[0].text = key
        cells[1].text = value

    document.add_paragraph("工作经历")
    exp = document.add_table(rows=0, cols=2)
    for key, value in [("时间", "2019.07-至今"), ("职责", "负责IoT设备管理平台开发与维护")]:
        cells = exp.add_row().cells
        cells[0].text = key
        cells[1].text = value
    document.save(str(path))


# ===== 三、PDF 生成 =====
def _new_pdf():
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.add_font("hei", fname=FONT_HEI)
    pdf.add_page()
    return pdf


def _write_pdf_plain(path: Path, spec: Dict[str, Any]) -> None:
    pdf = _new_pdf()
    pdf.set_font("hei", size=11)
    usable = pdf.w - pdf.l_margin - pdf.r_margin
    for line in spec["lines"]:
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(usable, 7, line)
    pdf.output(str(path))


def _write_pdf_tiny(path: Path, spec: Dict[str, Any]) -> None:
    """小字号 PDF：正文 7pt，考验文本层与阅读顺序"""
    pdf = _new_pdf()
    pdf.set_font("hei", size=7)
    usable = pdf.w - pdf.l_margin - pdf.r_margin
    for line in spec["lines"]:
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(usable, 5, line)
    pdf.output(str(path))


def _write_pdf_two_column(path: Path, spec: Dict[str, Any]) -> None:
    """双栏 PDF：左个人信息、右项目经历，考验文本层提取顺序"""
    pdf = _new_pdf()
    pdf.set_font("hei", size=10)
    left = "姓名：韩雪\n公司名称：哔哩哔哩\n工作年限：6年\n技能：Java、Spring、Redis"
    right = "项目经历：\n负责会员增长系统\n接口性能优化\n活动配置平台建设\n数据报表服务"
    pdf.set_xy(12, 25)
    pdf.multi_cell(88, 7, left)
    pdf.set_xy(108, 25)
    pdf.multi_cell(88, 7, right)
    pdf.output(str(path))


def _write_pdf_three_column(path: Path, spec: Dict[str, Any]) -> None:
    """三栏 PDF：信息被切成三列，最容易出现错序"""
    pdf = _new_pdf()
    pdf.set_font("hei", size=9)
    columns = [
        "姓名：曹阳\n当前公司：拼多多\n工作年限：5年",
        "技能：\nJava\nMySQL\nRocketMQ\n微服务",
        "项目经历：\n负责下单链路稳定性\n支撑大促峰值流量\n接口耗时优化",
    ]
    x_positions = [10, 75, 140]
    for x, content in zip(x_positions, columns, strict=False):
        pdf.set_xy(x, 25)
        pdf.multi_cell(60, 6, content)
    pdf.output(str(path))


def _write_pdf_scanned(path: Path, spec: Dict[str, Any]) -> None:
    """扫描版 PDF：整页是图片、没有文本层（真实简历中非常常见）"""
    from fpdf import FPDF

    image = _render_image(spec["lines"], font_size=24)
    tmp = path.with_suffix(".tmp.png")
    image.save(str(tmp), format="PNG")

    pdf = FPDF(format="A4")
    pdf.add_page()
    pdf.image(str(tmp), x=10, y=10, w=pdf.w - 20)
    pdf.output(str(path))
    tmp.unlink(missing_ok=True)


# ===== 四、图片生成与劣化 =====
def _render_image(lines: List[str], font_size: int = 24, bg: Any = "white") -> Image.Image:
    """渲染一张干净的"简历截图"，作为后续劣化的底图"""
    font = ImageFont.truetype(FONT_MSYH, font_size)
    line_height = int(font_size * 1.85)
    width = 860
    height = 60 + line_height * len(lines) + 40

    image = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(image)
    y = 30
    for line in lines:
        draw.text((32, y), line, fill=(20, 20, 20), font=font)
        y += line_height
    return image


def _perspective_coeffs(source, target):
    """求解透视变换系数（用于模拟手机拍摄的梯形畸变）"""
    matrix = []
    for p1, p2 in zip(source, target, strict=False):
        matrix.append([p1[0], p1[1], 1, 0, 0, 0, -p2[0] * p1[0], -p2[0] * p1[1]])
        matrix.append([0, 0, 0, p1[0], p1[1], 1, -p2[1] * p1[0], -p2[1] * p1[1]])
    a = np.array(matrix, dtype=np.float64)
    b = np.array(target, dtype=np.float64).reshape(8)
    return np.linalg.solve(a.T @ a, a.T @ b).reshape(8)


def _degrade_photo(image: Image.Image) -> Image.Image:
    """手机拍照：桌面背景 + 透视畸变 + 光照不均 + 轻微倾斜"""
    w, h = image.size
    dx, dy = int(w * 0.025), int(h * 0.035)
    coeffs = _perspective_coeffs(
        [(0, 0), (w, 0), (w, h), (0, h)],
        [(dx, dy), (w - dx, 0), (w, h - dy), (0, h)],
    )
    warped = image.transform((w, h), Image.PERSPECTIVE, tuple(coeffs), Image.BICUBIC, fillcolor=DESK_COLOR)

    # 光照不均：从左上到右下逐渐变暗
    arr = np.array(warped).astype(np.float32)
    yy = np.linspace(1.0, 0.72, h)[:, None, None]
    xx = np.linspace(1.0, 0.88, w)[None, :, None]
    arr = arr * yy * xx
    warped = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))

    # 贴到桌面背景上，四周留白模拟拍摄场景
    canvas = Image.new("RGB", (w + 90, h + 110), DESK_COLOR)
    canvas.paste(warped, (45, 40))
    return canvas


def _degrade_low_res(image: Image.Image) -> Image.Image:
    """低分辨率：先缩小到 460 宽再放大，模拟转发压缩"""
    small = image.resize((460, int(image.height * 460 / image.width)), Image.BILINEAR)
    return small.resize(image.size, Image.BICUBIC)


def _degrade_blur(image: Image.Image) -> Image.Image:
    return image.filter(ImageFilter.GaussianBlur(1.4))


def _degrade_gray_lowcontrast(image: Image.Image) -> Image.Image:
    """灰度 + 对比度压缩，模拟老旧扫描件"""
    gray = np.array(image.convert("L")).astype(np.float32)
    gray = 186 + (gray - 186) * 0.45
    return Image.fromarray(np.clip(gray, 0, 255).astype(np.uint8)).convert("RGB")


def _degrade_rotate(image: Image.Image) -> Image.Image:
    return image.rotate(4.5, expand=True, fillcolor="white", resample=Image.BICUBIC)


def _degrade_stamp(image: Image.Image) -> Image.Image:
    """叠加红色公章"""
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx, cy, radius = int(image.width * 0.76), int(image.height * 0.74), 78
    red = (198, 40, 40, 165)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=red, width=5)
    font = ImageFont.truetype(FONT_MSYH, 26)
    draw.text((cx - 34, cy - 14), "已阅", fill=red, font=font)
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def _degrade_watermark(image: Image.Image) -> Image.Image:
    """叠加斜向平铺水印"""
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font = ImageFont.truetype(FONT_MSYH, 34)
    for y in range(0, image.height + 120, 130):
        for x in range(-60, image.width + 120, 300):
            draw.text((x, y), "内部资料 请勿外传", fill=(110, 110, 110, 52), font=font)
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def _degrade_chat(image: Image.Image) -> Image.Image:
    """模拟聊天软件里的简历截图：顶部栏 + 气泡 + 灰底"""
    w, h = image.size
    canvas = Image.new("RGB", (w + 80, h + 150), (237, 237, 237))
    canvas.paste(image, (40, 92))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([0, 0, w + 80, 62], fill=(255, 255, 255))
    draw.text((26, 18), "招聘沟通 - 候选人简历", fill=(58, 58, 58), font=ImageFont.truetype(FONT_MSYH, 22))

    bubble_top = h + 105
    draw.rounded_rectangle([24, bubble_top, w // 2, bubble_top + 36], radius=16, fill=(149, 236, 105))
    draw.text((42, bubble_top + 7), "麻烦看下我的简历", fill=(28, 28, 28), font=ImageFont.truetype(FONT_MSYH, 18))
    return canvas


def _degrade_glare(image: Image.Image) -> Image.Image:
    """反光：右上方叠加白色高光"""
    w, h = image.size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse([w * 0.52, -h * 0.12, w * 1.06, h * 0.46], fill=185)
    mask = mask.filter(ImageFilter.GaussianBlur(38))
    return Image.composite(Image.new("RGB", (w, h), (255, 255, 255)), image, mask)


def _degrade_crease(image: Image.Image) -> Image.Image:
    """褶皱：竖向明暗条纹，模拟纸张折痕"""
    arr = np.array(image).astype(np.float32)
    h, w = arr.shape[:2]
    xs = np.arange(w)
    factor = 0.80 + 0.20 * (0.5 + 0.5 * np.sin(xs / 52.0))
    arr = arr * factor[None, :, None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _degrade_identity(image: Image.Image) -> Image.Image:
    """占位：jpeg_heavy 的劣化由保存时的压缩质量实现，此处不做额外处理"""
    return image


_DEGRADERS = {
    "photo": _degrade_photo,
    "low_res": _degrade_low_res,
    "blur": _degrade_blur,
    "gray_lowcontrast": _degrade_gray_lowcontrast,
    "rotate": _degrade_rotate,
    "stamp": _degrade_stamp,
    "watermark": _degrade_watermark,
    "chat": _degrade_chat,
    "glare": _degrade_glare,
    "crease": _degrade_crease,
    "jpeg_heavy": _degrade_identity,
}


def _write_image_sample(path: Path, spec: Dict[str, Any]) -> None:
    image = _render_image(spec["lines"], font_size=23)
    degrade = spec.get("degrade")
    if degrade:
        image = _DEGRADERS[degrade](image)

    if path.suffix.lower() in {".jpg", ".jpeg"}:
        # 强压缩：quality=28，模拟多次转发
        image.save(str(path), format="JPEG", quality=28)
    else:
        image.save(str(path), format="PNG")


# ===== 五、生成入口 =====
BUILDERS = {
    "plain": _write_docx_plain,
    "multicol_table": _write_docx_multicol_table,
    "header": _write_docx_header,
    "section_table": _write_docx_section_table,
    "pdf_plain": _write_pdf_plain,
    "pdf_tiny": _write_pdf_tiny,
    "pdf_two_column": _write_pdf_two_column,
    "pdf_three_column": _write_pdf_three_column,
    "pdf_scanned": _write_pdf_scanned,
    "img": _write_image_sample,
}


def generate_hard_samples(force: bool = True) -> Path:
    """生成难样本并写标注清单"""
    HARD_DIR.mkdir(parents=True, exist_ok=True)

    manifest: List[Dict[str, Any]] = []
    for spec in SAMPLE_SPECS:
        path = HARD_DIR / spec["file"]
        if force or not path.exists():
            BUILDERS[spec["builder"]](path, spec)
        manifest.append({
            "file": spec["file"],
            "format": spec["format"],
            "expected_name": spec["name"],
            "expected_company": spec["company"],
            "degrade": spec.get("degrade") or spec["builder"],
        })

    HARD_MANIFEST.write_text(
        json.dumps({"samples": manifest}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return HARD_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description="简历解析难样本评估")
    parser.add_argument("--keep", action="store_true", help="复用已生成的难样本")
    parser.add_argument("--json", help="把评估结果另存为 JSON 文件")
    args = parser.parse_args()

    generate_hard_samples(force=not args.keep)
    result = evaluate(HARD_DIR, HARD_MANIFEST)
    print_report(result)

    if args.json:
        Path(args.json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON 结果已保存：{args.json}")


if __name__ == "__main__":
    main()