"""企业微信群机器人中转服务（告警通知）

为什么需要这一层：
    Alertmanager 的 webhook 推的是它自己的结构
    （{"version":"4","status":"firing","alerts":[...]}），
    企业微信群机器人只认 {"msgtype":"markdown","markdown":{"content":"..."}}，
    直接推过去会被拒绝（errcode=40008 invalid message type）。
    这里把前者翻译成后者，Alertmanager 侧因此可以保持原生配置。

对外接口：
    POST /alert   接收 Alertmanager webhook，转成 markdown 推送到企业微信群
    GET  /health  健康检查，返回值里带 webhook 是否已配置

刻意设计的两点：
    1. 没配置 WECOM_WEBHOOK_URL 时返回 200 而不是 4xx。
       返回 4xx 会让 Alertmanager 按重试策略反复推送，日志被刷屏、
       还会挤掉其他告警的重试窗口；真实状态在日志里明确写「未配置」。
    2. 配上 webhook 后推送失败返回 502，让 Alertmanager 重试
       （网络抖动、企业微信限流都属于可恢复错误）。

实现只用标准库，容器直接跑 python:3.10-slim，不需要额外构建镜像。
"""
import json
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 企业微信群机器人 webhook 地址，由 compose 从项目根 .env 注入
WECOM_WEBHOOK_URL = os.getenv("WECOM_WEBHOOK_URL", "").strip()
# 监听端口，与 compose 中 alertmanager 的 receiver 保持一致
PORT = int(os.getenv("RELAY_PORT", "9099"))

# 企业微信 markdown 内容上限 4096 字节，留出余量避免被截断成乱码
MAX_CONTENT_BYTES = 3800
# 单条消息最多展示的告警条数，超出折叠成「另有 N 条」
MAX_ALERTS = 5

# 级别 → 企业微信支持的颜色（info/green、comment/gray、warning/orange）
SEVERITY_COLOR = {"critical": "warning", "warning": "comment", "info": "info"}

# 小数秒：Alertmanager 给的是纳秒精度（9 位），
# 而 Python 3.10 的 datetime.fromisoformat 只认 3 位或 6 位，先截断再用
_FRACTION_PATTERN = re.compile(r"\.(\d+)")


def _fmt_time(value: str) -> str:
    """RFC3339 时间 → 「YYYY-MM-DD HH:MM:SS UTC」

    Alertmanager 给的是带时区的 RFC3339；容器固定 TZ=UTC，
    这里统一按 UTC 展示并显式标注，避免读者误以为是本地时间。
    """
    if not value:
        return "-"
    text = value.replace("Z", "+00:00")
    # 纳秒截断成微秒，否则 Python 3.10 解析失败会原样吐出 2026-12-27T13:37:58.926053111Z
    text = _FRACTION_PATTERN.sub(lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return value
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _truncate(text: str, limit: int = MAX_CONTENT_BYTES) -> str:
    """按 UTF-8 字节数截断（企业微信按字节限制，不是按字符）"""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    kept = raw[: limit - 30].decode("utf-8", "ignore")
    return kept + "\n\n...（内容过长已截断，完整信息见 Alertmanager）"


def build_markdown(payload: dict) -> str:
    """把 Alertmanager 的 webhook 负载渲染成企业微信 markdown 文本"""
    status = payload.get("status", "firing")
    common_labels = payload.get("commonLabels") or {}
    alerts = payload.get("alerts") or []

    firing = [item for item in alerts if item.get("status") == "firing"]
    resolved = [item for item in alerts if item.get("status") == "resolved"]

    # 整组都恢复时才显示「已恢复」，避免恢复消息盖住仍在 firing 的告警
    all_resolved = (status == "resolved") or (not firing and bool(resolved))
    if all_resolved:
        title = "✅ 告警已恢复"
        title_color = "info"
    else:
        title = "🚨 告警触发"
        title_color = "warning"

    lines = [
        f'## <font color="{title_color}">{title}</font>',
        f"> 环境：{common_labels.get('env', 'unknown')}"
        f"　服务：{common_labels.get('service', 'f2-mvp')}"
        f"　触发 {len(firing)} 条 / 恢复 {len(resolved)} 条",
    ]

    shown = alerts[:MAX_ALERTS]
    for item in shown:
        labels = item.get("labels") or {}
        annotations = item.get("annotations") or {}
        severity = labels.get("severity", "unknown")
        color = SEVERITY_COLOR.get(severity, "comment")
        # Alertmanager 0.27 已废弃 status 字段的展示，这里直接用 alerts[].status
        state = "已恢复" if item.get("status") == "resolved" else "触发中"

        lines.append("")
        lines.append(
            f'**<font color="{color}">{labels.get("alertname", "未知告警")}</font>**'
            f"（{severity} / {state}）"
        )
        summary = annotations.get("summary")
        if summary:
            lines.append(f"> 摘要：{summary}")
        description = annotations.get("description")
        if description:
            # 规则里的多行描述压成一段，否则手机端一行只有几个字
            lines.append("> 详情：" + " ".join(description.split()))
        if labels.get("component"):
            lines.append(f"> 组件：{labels['component']}")
        lines.append(f"> 开始：{_fmt_time(item.get('startsAt'))}")
        if item.get("endsAt") and item.get("status") == "resolved":
            lines.append(f"> 恢复：{_fmt_time(item.get('endsAt'))}")

    if len(alerts) > MAX_ALERTS:
        lines.append("")
        lines.append(f"> 另有 {len(alerts) - MAX_ALERTS} 条告警未展开，请查看 Alertmanager 面板")

    return _truncate("\n".join(lines))


def send_to_wecom(content: str) -> tuple[bool, str]:
    """推送到企业微信群机器人，返回 (是否成功, 失败原因)"""
    body = json.dumps(
        {"msgtype": "markdown", "markdown": {"content": content}},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        WECOM_WEBHOOK_URL,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read().decode("utf-8", "ignore")
    except (urllib.error.URLError, OSError) as exc:
        return False, f"请求企业微信失败：{exc}"

    # 企业微信即使密钥错误/限流也返回 HTTP 200，真正的错误码在 body 里
    try:
        result = json.loads(raw)
    except ValueError:
        return False, f"企业微信响应不是 JSON：{raw[:200]}"
    if result.get("errcode", 0) != 0:
        return False, (
            f"企业微信返回 errcode={result.get('errcode')} "
            f"errmsg={result.get('errmsg')}"
        )
    return True, "ok"


class AlertRelayHandler(BaseHTTPRequestHandler):
    """最小 HTTP 处理器：只有 /alert 与 /health 两个路径"""

    server_version = "f2-alert-relay/1.0"

    def _reply(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 - 标准库要求的方法名
        if self.path.rstrip("/") in ("", "/health"):
            self._reply(200, {"status": "ok", "wecom_configured": bool(WECOM_WEBHOOK_URL)})
            return
        self._reply(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802 - 标准库要求的方法名
        if self.path.rstrip("/") != "/alert":
            self._reply(404, {"detail": "not found"})
            return

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            logging.warning("收到无法解析的告警内容：%s", exc)
            self._reply(400, {"detail": "invalid json"})
            return

        content = build_markdown(payload)

        if not WECOM_WEBHOOK_URL:
            # 未配置：留日志、返回 200，原因见模块头部注释
            logging.warning(
                "未配置 WECOM_WEBHOOK_URL，告警未外发；内容：%s",
                content.replace("\n", " | "),
            )
            self._reply(200, {"delivered": False, "reason": "wecom webhook not configured"})
            return

        delivered, detail = send_to_wecom(content)
        if not delivered:
            logging.error(
                "推送企业微信失败：%s；内容：%s",
                detail,
                content.replace("\n", " | "),
            )
            # 502 让 Alertmanager 重试
            self._reply(502, {"delivered": False, "reason": detail})
            return

        logging.info("告警已推送到企业微信群：%s", content.split("\n")[0])
        self._reply(200, {"delivered": True})

    def log_message(self, fmt, *args):
        # 统一交给 logging，与管理日志格式一致
        logging.info("%s - %s", self.address_string(), fmt % args)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    logging.info(
        "告警中转启动：监听 0.0.0.0:%s，企业微信 %s",
        PORT,
        "已配置" if WECOM_WEBHOOK_URL else "未配置 WECOM_WEBHOOK_URL（告警只写日志）",
    )
    ThreadingHTTPServer(("0.0.0.0", PORT), AlertRelayHandler).serve_forever()


if __name__ == "__main__":
    main()