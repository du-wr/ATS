"""配置校验（app/config.py）单元测试

覆盖点（validate_required_env 的 4 条规则 + 正常/开发环境）：
1. AUTH_MODE=jwt 但没给 JWT_SECRET → 启动失败
2. 生产环境用 header 模式 → 启动失败（X-User-Id 可被伪造）
3. 生产环境开 USE_MOCK_AI=true → 启动失败（模拟结果会被当真）
4. 生产环境开 MOCK_AI_FAILURE=true → 启动失败（新增规则，AI 会全挂）
5. 生产环境配置齐全 → 不报错
6. 开发环境开着各种开关 → 不报错（本地调试需要）

隔离策略：
config 模块的常量是导入时读环境变量得到的，测试里用 monkeypatch.setattr
直接改写模块属性（IS_PRODUCTION / AUTH_MODE / JWT_SECRET），
运行时开关（USE_MOCK_AI / MOCK_AI_FAILURE）用 monkeypatch.setenv 控制。
每个用例结束后 monkeypatch 会自动恢复，不影响其他用例。
"""
import os
import sys

import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import config  # noqa: E402


@pytest.fixture()
def prod_jwt(monkeypatch):
    """基线：生产 + jwt + 有密钥 + 两个 Mock 开关都关闭"""
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "AUTH_MODE", "jwt")
    monkeypatch.setattr(config, "JWT_SECRET", "unit-test-secret")
    monkeypatch.setenv("USE_MOCK_AI", "false")
    monkeypatch.setenv("MOCK_AI_FAILURE", "false")


def test_passes_with_valid_production_config(prod_jwt):
    """生产配置齐全时不抛异常"""
    config.validate_required_env()


def test_jwt_mode_requires_secret(prod_jwt, monkeypatch):
    """jwt 模式缺 JWT_SECRET：直接失败，并提示生成方式"""
    monkeypatch.setattr(config, "JWT_SECRET", "")

    with pytest.raises(RuntimeError) as exc_info:
        config.validate_required_env()

    assert "JWT_SECRET" in str(exc_info.value)


def test_production_forbids_header_mode(prod_jwt, monkeypatch):
    """生产环境用 header 模式：失败（X-User-Id 可以被任意伪造）"""
    monkeypatch.setattr(config, "AUTH_MODE", "header")

    with pytest.raises(RuntimeError) as exc_info:
        config.validate_required_env()

    assert "AUTH_MODE=header" in str(exc_info.value)


def test_production_forbids_mock_ai(prod_jwt, monkeypatch):
    """生产环境开 USE_MOCK_AI：失败（会把模拟结论当真）"""
    monkeypatch.setenv("USE_MOCK_AI", "true")

    with pytest.raises(RuntimeError) as exc_info:
        config.validate_required_env()

    assert "USE_MOCK_AI" in str(exc_info.value)


def test_production_forbids_failure_injection(prod_jwt, monkeypatch):
    """生产环境开 MOCK_AI_FAILURE：失败（所有 AI 调用会直接失败）

    这个开关是演练降级链路用的，误开后界面只显示「已降级」，
    很难被及时发现，所以在启动阶段就拦住。
    """
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")

    with pytest.raises(RuntimeError) as exc_info:
        config.validate_required_env()

    assert "MOCK_AI_FAILURE" in str(exc_info.value)


def test_development_allows_switches(monkeypatch):
    """开发环境：header 模式 + Mock + 故障注入都允许，方便本地调试"""
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    monkeypatch.setattr(config, "AUTH_MODE", "header")
    monkeypatch.setattr(config, "JWT_SECRET", "")
    monkeypatch.setenv("USE_MOCK_AI", "true")
    monkeypatch.setenv("MOCK_AI_FAILURE", "true")

    config.validate_required_env()