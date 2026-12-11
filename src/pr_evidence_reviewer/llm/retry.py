"""When a hosted model API call may be tried again, and after how long (threat T5).

Pure functions: no I/O, no clock, no randomness of their own. The caller passes the time and a
random source, so tests are exact.

- At most three attempts in all, the same as the vendors' own SDKs.
- Backoff is full jitter: `rng() * min(8, 0.5 * 2**retry_index)`.
- A delay the vendor asks for replaces the computed one. Only whole seconds in `retry-after` are
  read (an HTTP-date is ignored), or Gemini's `RetryInfo.retryDelay`. A wait over 60 s, or
  `x-should-retry: false`, means no retry at all.
- A retry happens only if the wait plus a 10 s margin still fits before the total deadline.

Which failures are worth retrying (rate limits, overload, connect errors) is the caller's decision.
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

# The vendor asked for no retry, or for a wait no review should sit through.
NEVER: Final = math.inf

_WHOLE_SECONDS = re.compile(r"[0-9]{1,9}")
_DIGITS = re.compile(r"[0-9]+")
_GOOGLE_DURATION = re.compile(r"([0-9]{1,6}(?:\.[0-9]{1,9})?)s")
_RETRY_INFO_TYPE = "type.googleapis.com/google.rpc.RetryInfo"
# Far past any cap, and small enough that the power never overflows.
_MAX_DOUBLINGS = 32


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    max_vendor_delay: float = 60.0
    deadline_margin: float = 10.0


def next_delay(
    policy: RetryPolicy,
    *,
    attempt: int,
    vendor_delay: float | None,
    now: float,
    deadline: float,
    rng: Callable[[], float],
) -> float | None:
    """Seconds to wait before the next attempt, or None when there is no next attempt.

    `attempt` counts the attempts made so far (1 after the first). `vendor_delay` comes from
    `retry_after_seconds`.
    """
    if attempt >= policy.max_attempts:
        return None
    if vendor_delay is None:
        ceiling = policy.base_delay * 2.0 ** min(attempt - 1, _MAX_DOUBLINGS)
        delay = _jitter(rng()) * min(policy.max_delay, ceiling)
    elif vendor_delay > policy.max_vendor_delay:
        return None
    else:
        delay = vendor_delay
    if now + delay + policy.deadline_margin > deadline:
        return None
    return delay


def retry_after_seconds(headers: Mapping[str, str], body: object | None) -> float | None:
    """The wait the vendor asked for, NEVER when it asked for no retry, or None for no hint.

    `body` is the parsed (capped) error body, for Gemini's `RetryInfo`.
    """
    if headers.get("x-should-retry", "").strip().lower() == "false":
        return NEVER
    header = headers.get("retry-after", "").strip()
    if _WHOLE_SECONDS.fullmatch(header):
        return float(int(header))
    if _DIGITS.fullmatch(header):
        return NEVER
    return _google_retry_delay(body)


def _jitter(value: float) -> float:
    """The random fraction, kept in [0, 1] whatever the source returns."""
    return min(max(value, 0.0), 1.0) if value == value else 0.0


def _google_retry_delay(body: object | None) -> float | None:
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, list):
        return None
    for detail in details:
        if isinstance(detail, dict) and detail.get("@type") == _RETRY_INFO_TYPE:
            value = detail.get("retryDelay")
            match = _GOOGLE_DURATION.fullmatch(value) if isinstance(value, str) else None
            if match is not None:
                return float(math.ceil(float(match.group(1))))
    return None
