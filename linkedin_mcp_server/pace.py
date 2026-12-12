"""A pace for the calls that drive LinkedIn, kept across processes and restarts.

LinkedIn restricts accounts that read too fast, and the serializing middleware
only makes calls one at a time: back to back, an agent can still open a page
every few seconds all day. So every browser call passes this guard first:

* at least ``LINKEDIN_PACE_GAP_SECONDS`` (default 30, plus up to half again at
  random) after the previous call ended; a wait of up to two minutes is slept
  through, a longer one is refused;
* after LinkedIn throttles a call (HTTP 429 or 999, or a rate-limit failure),
  nothing for ``LINKEDIN_PACE_COOLDOWN_SECONDS`` (default 900); a second
  throttle the same day, or a restricted account, stops calls until tomorrow;
* at most ``LINKEDIN_PACE_DAILY_READS`` reads a day (default 100, 0 for no
  cap). Actions such as sending a message are paced but not counted, since
  they answer people rather than read pages.

``LINKEDIN_PACE=off`` turns the guard off.

The state is one small JSON file beside the browser profile. It is read and
written only while the profile lease is held, which already serializes every
process that drives this profile, so it needs no lock of its own.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

PACE_FILE = "pace.json"

#: Tools that act for the user rather than read a page: paced, never counted.
ACTION_TOOLS = frozenset(
    {
        "send_message",
        "reply_to_conversation",
        "connect_with_person",
        "archive_conversation",
        "save_job",
        "dismiss_job",
        "submit_easy_apply",
    }
)

#: The longest gap slept through inside a call; a longer wait is refused.
MAX_SLEEP_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class PaceSettings:
    gap_seconds: float = 30.0
    cooldown_seconds: float = 900.0
    daily_reads: int = 100

    @classmethod
    def from_env(cls) -> PaceSettings | None:
        """The settings, or None when the guard is turned off."""
        if os.environ.get("LINKEDIN_PACE", "").strip().lower() in {"off", "0", "false"}:
            return None
        default = cls()
        return cls(
            gap_seconds=_number("LINKEDIN_PACE_GAP_SECONDS", default.gap_seconds),
            cooldown_seconds=_number(
                "LINKEDIN_PACE_COOLDOWN_SECONDS", default.cooldown_seconds
            ),
            daily_reads=int(_number("LINKEDIN_PACE_DAILY_READS", default.daily_reads)),
        )


def _number(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Ignoring %s=%r: not a number", key, raw)
        return default
    return max(value, 0.0)


@dataclass(slots=True)
class PaceState:
    day: str = ""
    reads: int = 0
    actions: int = 0
    throttles: int = 0
    last_call_ended: float = 0.0
    blocked_until: float = 0.0
    blocked_reason: str = ""


class PaceRefused(Exception):
    """A call the guard will not let through yet."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class PaceGuard:
    def __init__(
        self,
        root: Path,
        settings: PaceSettings,
        *,
        clock=time.time,
        jitter=random.random,
    ) -> None:
        self._path = root / PACE_FILE
        self._settings = settings
        self._clock = clock
        self._jitter = jitter

    # -- state -------------------------------------------------------------- #

    def _today(self, now: float) -> str:
        return datetime.fromtimestamp(now).date().isoformat()

    def _load(self, now: float) -> PaceState:
        try:
            state = PaceState(**json.loads(self._path.read_text()))
        except FileNotFoundError:
            state = PaceState()
        except (ValueError, TypeError):
            logger.warning("Pace file %s unreadable; starting it afresh", self._path)
            state = PaceState()
        today = self._today(now)
        if state.day != today:
            state.day, state.reads, state.actions, state.throttles = today, 0, 0, 0
        return state

    def _save(self, state: PaceState) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state)))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self._path)

    def _tomorrow(self, now: float) -> float:
        midnight = datetime.fromtimestamp(now).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        return midnight.timestamp()

    # -- the guard ---------------------------------------------------------- #

    def wait_before(self, tool: str) -> float:
        """Seconds to sleep before *tool* runs; raises PaceRefused to refuse."""
        now = self._clock()
        state = self._load(now)

        if state.blocked_until > now:
            raise PaceRefused(
                _refusal(state.blocked_reason, state.blocked_until, now),
                retry_after=_seconds(state.blocked_until - now),
            )

        cap = self._settings.daily_reads
        if tool not in ACTION_TOOLS and cap and state.reads >= cap:
            until = self._tomorrow(now)
            raise PaceRefused(
                _refusal(f"today's {cap} LinkedIn reads are used", until, now),
                retry_after=_seconds(until - now),
            )

        gap = self._settings.gap_seconds * (1 + 0.5 * self._jitter())
        wait = max(0.0, state.last_call_ended + gap - now)
        if wait > MAX_SLEEP_SECONDS:
            until = now + wait
            raise PaceRefused(
                _refusal("the pace between LinkedIn calls", until, now),
                retry_after=_seconds(wait),
            )
        return wait

    def after(self, tool: str, *, throttled: bool, restricted: bool) -> None:
        """Note how a call that ran ended."""
        now = self._clock()
        state = self._load(now)
        state.last_call_ended = now
        if tool in ACTION_TOOLS:
            state.actions += 1
        else:
            state.reads += 1
        if restricted:
            state.blocked_until = self._tomorrow(now)
            state.blocked_reason = "LinkedIn restricted the account"
        elif throttled:
            state.throttles += 1
            if state.throttles >= 2:
                state.blocked_until = self._tomorrow(now)
                state.blocked_reason = "LinkedIn throttled this session twice today"
            else:
                state.blocked_until = now + self._settings.cooldown_seconds
                state.blocked_reason = "LinkedIn throttled this session"
        self._save(state)


def _seconds(value: float) -> int:
    return max(1, int(value + 0.999))


def _refusal(reason: str, until: float, now: float) -> str:
    at = datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M")
    return (
        f"Paused to protect the LinkedIn account: {reason}. No LinkedIn call "
        f"runs before {at} (in {_seconds(until - now)} s). Do not retry before "
        "then; tell the user and carry on with work that does not need LinkedIn."
    )


def pace_guard() -> PaceGuard | None:
    """The guard for this profile, or None when it is turned off."""
    settings = PaceSettings.from_env()
    if settings is None:
        return None
    from linkedin_mcp_server.session_state import auth_root_dir

    return PaceGuard(auth_root_dir().expanduser(), settings)
