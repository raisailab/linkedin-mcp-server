"""The pace guard: a gap between LinkedIn calls, a stop after throttling, a daily cap."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from linkedin_mcp_server.pace import (
    PaceGuard,
    PaceRefused,
    PaceSettings,
)

NOON = datetime(2026, 12, 12, 12, 0).timestamp()


class Clock:
    def __init__(self, now: float = NOON) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def guard(tmp_path, clock, **settings) -> PaceGuard:
    return PaceGuard(
        tmp_path, PaceSettings(**settings), clock=clock, jitter=lambda: 0.0
    )


def test_the_first_call_runs_at_once(tmp_path):
    assert guard(tmp_path, Clock()).wait_before("search_people") == 0


def test_the_next_call_waits_out_the_gap(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock)
    pace.after("search_people", throttled=False, restricted=False)
    clock.now += 10
    assert pace.wait_before("search_people") == pytest.approx(20)
    clock.now += 25
    assert pace.wait_before("search_people") == 0


def test_the_pace_is_shared_through_the_file(tmp_path):
    """A second process sees the first one's call."""
    clock = Clock()
    guard(tmp_path, clock).after(
        "get_person_profile", throttled=False, restricted=False
    )
    assert guard(tmp_path, clock).wait_before("search_people") == pytest.approx(30)


def test_a_gap_too_long_to_sleep_is_refused(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock, gap_seconds=300)
    pace.after("search_people", throttled=False, restricted=False)
    with pytest.raises(PaceRefused) as refused:
        pace.wait_before("search_people")
    assert refused.value.retry_after == 300


def test_a_throttle_stops_calls_for_the_cooldown(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock)
    pace.after("search_people", throttled=True, restricted=False)
    clock.now += 600
    with pytest.raises(PaceRefused) as refused:
        pace.wait_before("send_message")
    assert refused.value.retry_after == 300
    assert "throttled" in str(refused.value)
    clock.now += 301
    assert pace.wait_before("search_people") == 0


def test_a_second_throttle_stops_calls_until_tomorrow(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock)
    pace.after("search_people", throttled=True, restricted=False)
    clock.now += 1000
    pace.after("search_people", throttled=True, restricted=False)
    clock.now += 3600
    with pytest.raises(PaceRefused) as refused:
        pace.wait_before("search_people")
    assert "twice today" in str(refused.value)
    clock.now = datetime(2026, 12, 13, 0, 0, 1).timestamp()
    assert pace.wait_before("search_people") == 0


def test_a_restricted_account_stops_calls_until_tomorrow(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock)
    pace.after("get_inbox", throttled=False, restricted=True)
    clock.now += 7200
    with pytest.raises(PaceRefused, match="restricted"):
        pace.wait_before("get_inbox")


def test_reads_stop_at_the_daily_cap_but_actions_do_not(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock, daily_reads=2)
    for _ in range(2):
        pace.after("search_people", throttled=False, restricted=False)
    clock.now += 60
    with pytest.raises(PaceRefused, match="2 LinkedIn reads"):
        pace.wait_before("get_person_profile")
    assert pace.wait_before("send_message") == 0
    clock.now = datetime(2026, 12, 13, 8, 0).timestamp()
    assert pace.wait_before("get_person_profile") == 0


def test_a_cap_of_zero_means_no_cap(tmp_path):
    clock = Clock()
    pace = guard(tmp_path, clock, daily_reads=0)
    for _ in range(500):
        pace.after("search_people", throttled=False, restricted=False)
    clock.now += 60
    assert pace.wait_before("search_people") == 0


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.delenv("LINKEDIN_PACE", raising=False)
    monkeypatch.setenv("LINKEDIN_PACE_GAP_SECONDS", "45")
    monkeypatch.setenv("LINKEDIN_PACE_DAILY_READS", "0")
    monkeypatch.setenv("LINKEDIN_PACE_COOLDOWN_SECONDS", "nonsense")
    assert PaceSettings.from_env() == PaceSettings(
        gap_seconds=45, cooldown_seconds=900, daily_reads=0
    )
    monkeypatch.setenv("LINKEDIN_PACE", "off")
    assert PaceSettings.from_env() is None


class TestThroughTheMiddleware:
    @pytest.fixture
    def browser(self, monkeypatch):
        monkeypatch.setenv("LINKEDIN_PACE", "on")
        lease = MagicMock()
        lease.try_acquire.return_value = True
        monkeypatch.setattr(
            "linkedin_mcp_server.sequential_tool_middleware.get_profile_lease",
            lambda: lease,
        )
        for name in ("note_call_started", "note_activity"):
            monkeypatch.setattr(
                f"linkedin_mcp_server.drivers.browser.{name}", lambda: None
            )
        monkeypatch.setattr(
            "linkedin_mcp_server.drivers.browser.release_profile_if_idle_or_requested",
            AsyncMock(),
        )
        return lease

    @staticmethod
    def context(name: str = "search_people"):
        context = MagicMock()
        context.message.name = name
        context.fastmcp_context = None
        return context

    async def test_a_throttled_call_refuses_the_next_with_a_rate_limit(self, browser):
        from linkedin_mcp_server.error_handler import CodedToolError, ErrorCode
        from linkedin_mcp_server.sequential_tool_middleware import (
            SequentialToolExecutionMiddleware,
        )

        middleware = SequentialToolExecutionMiddleware()

        async def throttled(context):
            raise CodedToolError("slow down", ErrorCode.RATE_LIMITED, retry_after=60)

        with pytest.raises(CodedToolError):
            await middleware.on_call_tool(self.context(), throttled)

        ran = AsyncMock(return_value="ok")
        with pytest.raises(CodedToolError) as refused:
            await middleware.on_call_tool(self.context(), ran)

        assert refused.value.code is ErrorCode.RATE_LIMITED
        assert 0 < refused.value.retry_after <= 900
        ran.assert_not_awaited()
        # The refused call gave the lease back; the first call's was returned too.
        assert browser.release.call_count == 2

    async def test_a_browserless_call_is_not_paced(self, browser):
        from linkedin_mcp_server.sequential_tool_middleware import (
            SequentialToolExecutionMiddleware,
        )

        middleware = SequentialToolExecutionMiddleware()
        ran = AsyncMock(return_value="ok")
        for _ in range(3):
            await middleware.on_call_tool(self.context("get_session_status"), ran)
        assert ran.await_count == 3
