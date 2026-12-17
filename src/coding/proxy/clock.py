"""睡眠期间也计时的单调时钟.

``time.monotonic()`` 在 macOS 上是 ``mach_absolute_time()``，在 Linux 上是
``CLOCK_MONOTONIC``，两者都不计系统睡眠时间。合盖睡眠 1 小时后，按它计时的
熔断恢复、限速截止、配额窗口与 token 过期都会少算这 1 小时。熔断、限速、配额
与 token 过期统一改用本模块计时；请求耗时等只关心"运行时长"的场景仍用
``time.monotonic()``。
"""

from __future__ import annotations

import sys
import time


def _pick_clock_id(platform: str) -> int | None:
    """选出计入睡眠时间的 clock id；不可用时返回 None（退回 time.monotonic）."""
    if platform == "darwin":
        # clock_gettime(3)：CLOCK_MONOTONIC 在系统睡眠期间继续递增
        clock_id = getattr(time, "CLOCK_MONOTONIC", None)
    elif platform.startswith("linux"):
        # clock_gettime(2)：CLOCK_BOOTTIME 包含 suspend 时间
        clock_id = getattr(time, "CLOCK_BOOTTIME", None)
    else:
        return None
    if clock_id is None:
        return None
    try:
        time.clock_gettime(clock_id)
    except OSError:
        return None
    return clock_id


_CLOCK_ID = _pick_clock_id(sys.platform)


def monotonic() -> float:
    """单调秒数（起点任意）；macOS / Linux 计入睡眠时间，其他平台同 time.monotonic()."""
    if _CLOCK_ID is None:
        return time.monotonic()
    return time.clock_gettime(_CLOCK_ID)
