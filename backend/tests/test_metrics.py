"""Prometheus 指标模块（app/metrics.py）单元测试

覆盖范围：
1. 未设置 PROMETHEUS_MULTIPROC_DIR 时 render_metrics 返回 Prometheus 文本格式，
   且包含约定的指标名（f2_http_requests_total / f2_http_request_duration_seconds /
   f2_ai_requests_total / f2_ai_request_duration_seconds）；
2. 计数自增、直方图观测后能反映到输出（用标签差值断言，避免进程内单例互相污染）；
3. METRICS_ENABLED=false 时完全不采集；
4. PROMETHEUS_MULTIPROC_DIR 分支：目录存在但无数据时输出空体；
   目录不存在时回退到单进程指标并只告警一次（不再抛错导致 /metrics 500）；
5. provider_label 只产出少量固定取值，控制标签基数。

隔离策略：
- 指标对象是进程内单例，因此每个用例都使用**唯一标签值**并断言前后差值，
  不做"绝对值等于 N"的断言；
- 每个用例都显式清理 PROMETHEUS_MULTIPROC_DIR，避免污染其他测试。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_metrics.py -v
"""
import logging
import os
import sys

import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import metrics  # noqa: E402


@pytest.fixture(autouse=True)
def _single_process_mode(monkeypatch):
    """默认按单进程模式（未设置多进程目录）运行，用例内需要时再自行设置"""
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)
    monkeypatch.setattr(metrics, "METRICS_ENABLED", True)


def _text() -> str:
    """渲染指标文本（bytes → str）"""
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


# ---------------------------------------------------------------------------
# 一、单进程模式下的输出格式
# ---------------------------------------------------------------------------
def test_render_metrics_returns_prometheus_text_without_multiproc():
    """未配置多进程目录时，输出 Prometheus 文本格式且包含全部约定指标名"""
    # 先打一条数据，保证带标签的指标家族会出现在输出中
    metrics.observe_http("GET", "/unit-metrics-format", 200, 0.002)
    metrics.observe_ai("unit-metrics-format", True, 0.003)

    body, content_type = metrics.render_metrics()

    assert isinstance(body, bytes)
    assert content_type == "text/plain; version=0.0.4; charset=utf-8"

    text = body.decode("utf-8")
    for metric_name in (
        "f2_http_requests_total",
        "f2_http_request_duration_seconds",
        "f2_ai_requests_total",
        "f2_ai_request_duration_seconds",
    ):
        assert f"# TYPE {metric_name}" in text or f"# TYPE {metric_name}_bucket" in text

    # 文本格式的基本特征：HELP / TYPE 注释行 + 样本行
    assert text.startswith("# HELP ")
    assert 'path="/unit-metrics-format"' in text
    assert 'provider="unit-metrics-format"' in text


def test_http_counter_increment_reflected_in_output():
    """记录两次请求后，计数器差值应为 2（status 标签为字符串形式）"""
    path = "/unit-metrics-counter"
    before = _sample_value(
        _text(), "f2_http_requests_total", method="GET", path=path, status="200"
    )

    metrics.observe_http("GET", path, 200, 0.01)
    metrics.observe_http("GET", path, 200, 0.02)

    after = _sample_value(_text(), "f2_http_requests_total", method="GET", path=path, status="200")
    assert after == before + 2


def test_http_duration_histogram_observed():
    """直方图要同时记录采样次数与耗时总和"""
    path = "/unit-metrics-duration"
    before_count = _sample_value(
        _text(), "f2_http_request_duration_seconds_count", method="POST", path=path
    )
    before_sum = _sample_value(
        _text(), "f2_http_request_duration_seconds_sum", method="POST", path=path
    )

    metrics.observe_http("POST", path, 201, 0.42)

    text = _text()
    after_count = _sample_value(
        text, "f2_http_request_duration_seconds_count", method="POST", path=path
    )
    after_sum = _sample_value(
        text, "f2_http_request_duration_seconds_sum", method="POST", path=path
    )

    assert after_count == before_count + 1
    assert after_sum == pytest.approx(before_sum + 0.42, abs=1e-9)
    # 0.42s 落在 0.5 桶内，累计计数应 >= 1
    bucket_05 = _sample_value(
        text,
        "f2_http_request_duration_seconds_bucket",
        method="POST",
        path=path,
        le="0.5",
    )
    assert bucket_05 >= after_count


def test_ai_metrics_separate_success_and_failed():
    """AI 调用成功/失败分别计数，失败率才能算出来"""
    provider = "unit-metrics-ai"
    before_success = _sample_value(
        _text(), "f2_ai_requests_total", provider=provider, result="success"
    )
    before_failed = _sample_value(
        _text(), "f2_ai_requests_total", provider=provider, result="failed"
    )

    metrics.observe_ai(provider, True, 0.8)
    metrics.observe_ai(provider, False, 1.2)

    text = _text()
    assert (
        _sample_value(text, "f2_ai_requests_total", provider=provider, result="success")
        == before_success + 1
    )
    assert (
        _sample_value(text, "f2_ai_requests_total", provider=provider, result="failed")
        == before_failed + 1
    )
    assert _sample_value(
        text, "f2_ai_request_duration_seconds_count", provider=provider
    ) >= 2


def test_metrics_disabled_skips_collection(monkeypatch):
    """METRICS_ENABLED=false 时 observe_* 直接返回，不产生新序列"""
    path = "/unit-metrics-disabled"
    provider = "unit-metrics-disabled"

    monkeypatch.setattr(metrics, "METRICS_ENABLED", False)
    metrics.observe_http("GET", path, 200, 0.01)
    metrics.observe_ai(provider, False, 0.01)

    text = _text()
    assert 'path="/unit-metrics-disabled"' not in text
    assert 'provider="unit-metrics-disabled"' not in text


# ---------------------------------------------------------------------------
# 二、多进程（PROMETHEUS_MULTIPROC_DIR）分支
# ---------------------------------------------------------------------------
def test_render_metrics_with_multiproc_dir_returns_empty_body(tmp_path, monkeypatch):
    """配置了多进程目录但还没有数据文件时，输出空体且不报错"""
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))

    body, content_type = metrics.render_metrics()

    assert body == b""
    assert content_type == "text/plain; version=0.0.4; charset=utf-8"


def test_render_metrics_with_missing_multiproc_dir_falls_back(tmp_path, monkeypatch, caplog):
    """多进程目录不存在时回退到单进程指标并打一次 WARNING，不能抛错

    修复前这里会抛 ValueError，导致 /metrics 返回 500 —— 监控端点自己挂掉，
    是最难排查的一类故障。现在要求：不抛异常、至少返回本进程指标、只告警一次。
    """
    missing_dir = tmp_path / "not-exist-dir"
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(missing_dir))
    monkeypatch.setattr(metrics, "_multiproc_warned", False)
    # 造一条本进程样本，用于证明回退后的 registry 确实有数据
    metrics.observe_http("GET", "/unit-metrics-missing-dir", 200, 0.001)

    with caplog.at_level(logging.WARNING, logger="app.metrics"):
        body, content_type = metrics.render_metrics()

    assert content_type == "text/plain; version=0.0.4; charset=utf-8"
    assert 'path="/unit-metrics-missing-dir"' in body.decode("utf-8")
    first_round = [
        record for record in caplog.records if "PROMETHEUS_MULTIPROC_DIR" in record.getMessage()
    ]
    assert len(first_round) == 1
    assert first_round[0].levelno == logging.WARNING

    # 只告警一次：Prometheus 每 15 秒抓一次，重复打日志会盖住真正的问题
    with caplog.at_level(logging.WARNING, logger="app.metrics"):
        metrics.render_metrics()
    all_warnings = [
        record for record in caplog.records if "PROMETHEUS_MULTIPROC_DIR" in record.getMessage()
    ]
    assert len(all_warnings) == 1


def test_prepare_multiproc_dir_creates_missing_dir(tmp_path, monkeypatch):
    """目录缺失时在定义指标前自动创建，避免第一次计数抛 FileNotFoundError"""
    target = tmp_path / "prom-multiproc"
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(target))

    metrics._prepare_multiproc_dir()

    assert target.is_dir()
    # 创建成功时环境变量必须保留，否则会误退回单进程模式
    assert os.environ["PROMETHEUS_MULTIPROC_DIR"] == str(target)


def test_prepare_multiproc_dir_falls_back_when_creation_fails(tmp_path, monkeypatch, caplog):
    """创建失败（父路径是普通文件）时清掉环境变量并告警，退回单进程模式

    宁可指标口径变小，也不能让每次计数都抛错把接口打成 500。
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(blocker / "prom-multiproc"))

    with caplog.at_level(logging.WARNING, logger="app.metrics"):
        metrics._prepare_multiproc_dir()

    assert "PROMETHEUS_MULTIPROC_DIR" not in os.environ
    assert any("PROMETHEUS_MULTIPROC_DIR" in record.getMessage() for record in caplog.records)


def test_render_metrics_ignores_multiproc_env_when_unset(monkeypatch):
    """显式确认：环境变量为空字符串时按单进程模式输出（不能误入多进程分支）"""
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "")
    metrics.observe_http("GET", "/unit-metrics-empty-env", 200, 0.001)

    text = _text()
    assert 'path="/unit-metrics-empty-env"' in text


# ---------------------------------------------------------------------------
# 三、供应商标签
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("api_url", "expected"),
    [
        ("https://api.deepseek.com/v1/chat/completions", "deepseek"),
        ("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions", "dashscope"),
        ("https://api.openai.com/v1/chat/completions", "api.openai.com"),
        ("", "unknown"),
    ],
)
def test_provider_label_mapping(api_url, expected):
    """供应商标签只产出少量固定取值，控制时间序列数量"""
    assert metrics.provider_label(api_url) == expected