"""PII 脱敏（app/privacy.py）单元测试

覆盖点：
1. 单个手机号被掩码（保留前 3 位与后 4 位）
2. 一个字符串里同时出现多个手机号 / 邮箱，全部被掩码
3. 空字符串 / None 不崩溃；非字符串输入的实际行为（见 test_non_string_input）
4. 幂等性：对已脱敏文本再次脱敏，结果不变

隔离策略：
本模块是纯函数工具，不依赖数据库、网络与大模型，
因此无需 fixture 隔离，直接在进程内调用即可；断言全部比对具体字符串。
已确认「非字符串输入会抛 TypeError」，属于实现层的行为，本文件按真实行为断言，
问题证据写在测试注释与交付报告中，不修改业务代码。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_privacy.py -v
"""
import os
import sys

import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.privacy import mask_pii  # noqa: E402


# ---------------------------------------------------------------------------
# 单一类型 PII
# ---------------------------------------------------------------------------
def test_mask_single_phone_keeps_prefix_and_suffix():
    """单个手机号：只保留前 3 位与后 4 位，中间 4 位变成 ****"""
    assert mask_pii("13812341234") == "138****1234"
    # 带上下文时，前后文字必须原样保留
    assert mask_pii("联系电话：13812341234。") == "联系电话：138****1234。"
    # 13~19 号段都覆盖
    assert mask_pii("19900001111") == "199****1111"


def test_mask_phone_requires_isolated_11_digits():
    """前后紧邻其它数字时不视为手机号，避免误伤订单号 / 学号"""
    # 13 位数字（前面多一位）不应被掩码
    assert mask_pii("8613812341234") == "8613812341234"
    # 后面还有数字的 12 位串也不应被掩码
    assert mask_pii("138123412345") == "138123412345"
    # 纯学号不含 1[3-9] 开头，保持不变
    assert mask_pii("学号 2021001") == "学号 2021001"


def test_mask_single_email_keeps_first_char_and_domain():
    """邮箱：本地部分只保留首字符，域名完整保留"""
    assert mask_pii("zhangsan@example.com") == "z***@example.com"
    # 本地部分含点号时同样只保留首字符
    assert mask_pii("li.si@test.cn") == "l***@test.cn"
    # 本地部分只有 1 个字符时也不会被破坏成空
    assert mask_pii("a@b.com") == "a***@b.com"


# ---------------------------------------------------------------------------
# 多 PII 混合
# ---------------------------------------------------------------------------
def test_mask_multiple_pii_in_one_text():
    """同一段文本里的多个手机号与多个邮箱必须全部掩码"""
    raw = "手机 13812341234 邮箱 zhangsan@example.com 备用 13900001111 邮箱 li.si@test.cn"

    masked = mask_pii(raw)

    assert masked == "手机 138****1234 邮箱 z***@example.com 备用 139****1111 邮箱 l***@test.cn"
    # 原文里的任何明文 PII 都不能残留
    for plain in ("13812341234", "13900001111", "zhangsan@example.com", "li.si@test.cn"):
        assert plain not in masked


def test_text_without_pii_is_unchanged():
    """不含 PII 的文本原样返回"""
    raw = "熟悉 Python 与 RAG，做过 3 年后端开发"
    assert mask_pii(raw) == raw


# ---------------------------------------------------------------------------
# 边界输入
# ---------------------------------------------------------------------------
def test_empty_string_and_none_do_not_crash():
    """空字符串返回空字符串，None 返回空字符串（不抛异常）"""
    assert mask_pii("") == ""
    assert mask_pii(None) == ""
    # 其余"假值"输入同样走兜底分支，返回空字符串
    assert mask_pii(0) == ""


def test_non_string_input_raises_type_error():
    """非字符串（非假值）输入的当前真实行为：抛 TypeError

    期望行为本应是不崩溃（任务要求），但 app/privacy.py 第 21-23 行只做了
    `if not text` 兜底，没有类型判断，因此 int / bytes / list 会直接进入
    re.sub 抛 TypeError。此处按真实行为断言，缺陷证据见交付报告。
    """
    for value in (123, 1.5, ["13812341234"], b"13812341234"):
        with pytest.raises(TypeError):
            mask_pii(value)


# ---------------------------------------------------------------------------
# 幂等性
# ---------------------------------------------------------------------------
def test_mask_pii_is_idempotent():
    """对已掩码的文本再脱敏一次，结果必须完全一致"""
    raw = "手机 13812341234 邮箱 zhangsan@example.com 另一个 li.si@test.cn"

    once = mask_pii(raw)
    twice = mask_pii(once)

    assert once == "手机 138****1234 邮箱 z***@example.com 另一个 l***@test.cn"
    assert twice == once


def test_mask_pii_idempotent_for_single_values():
    """单一手机号 / 单字符邮箱也要幂等（掩码产物不会再被二次掩码）"""
    for raw in ("13812341234", "a@b.com", "z***@example.com", "138****1234"):
        assert mask_pii(mask_pii(raw)) == mask_pii(raw)