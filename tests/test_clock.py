"""clock 模块：按平台选取计入睡眠时间的时钟."""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest

from coding.proxy import clock


def _ok(clock_id: int) -> float:
    return 1.0


def _einval(clock_id: int) -> float:
    raise OSError("EINVAL")


def test_darwin_picks_clock_monotonic(monkeypatch):
    monkeypatch.setattr(
        clock, "time", SimpleNamespace(CLOCK_MONOTONIC=6, clock_gettime=_ok)
    )
    assert clock._pick_clock_id("darwin") == 6


def test_linux_picks_clock_boottime(monkeypatch):
    monkeypatch.setattr(
        clock,
        "time",
        SimpleNamespace(CLOCK_MONOTONIC=1, CLOCK_BOOTTIME=7, clock_gettime=_ok),
    )
    assert clock._pick_clock_id("linux") == 7


def test_linux_without_boottime_falls_back(monkeypatch):
    monkeypatch.setattr(
        clock, "time", SimpleNamespace(CLOCK_MONOTONIC=1, clock_gettime=_ok)
    )
    assert clock._pick_clock_id("linux") is None


def test_unusable_clock_falls_back(monkeypatch):
    monkeypatch.setattr(
        clock, "time", SimpleNamespace(CLOCK_BOOTTIME=7, clock_gettime=_einval)
    )
    assert clock._pick_clock_id("linux") is None


def test_other_platform_falls_back():
    assert clock._pick_clock_id("win32") is None


def test_monotonic_reads_selected_clock(monkeypatch):
    monkeypatch.setattr(clock, "_CLOCK_ID", 7)
    monkeypatch.setattr(
        clock, "time", SimpleNamespace(clock_gettime={7: 42.0}.__getitem__)
    )
    assert clock.monotonic() == 42.0


def test_monotonic_falls_back_to_time_monotonic(monkeypatch):
    monkeypatch.setattr(clock, "_CLOCK_ID", None)
    monkeypatch.setattr(clock, "time", SimpleNamespace(monotonic=lambda: 3.5))
    assert clock.monotonic() == 3.5


@pytest.mark.skipif(sys.platform != "darwin", reason="仅 macOS")
def test_darwin_runtime_counts_sleep():
    assert clock._CLOCK_ID == time.CLOCK_MONOTONIC
    # 起点同为开机时刻；前者计入睡眠，不会落后于 mach_absolute_time
    before = time.monotonic()
    assert clock.monotonic() >= before - 1e-3


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="仅 Linux")
def test_linux_runtime_counts_suspend():
    assert clock._CLOCK_ID == time.CLOCK_BOOTTIME
