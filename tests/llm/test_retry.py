"""The retry rule for hosted model APIs (threat T5): bounded attempts, full jitter, vendor delays
only when they fit, and never past the total deadline."""

import math

import httpx
import pytest

from pr_evidence_reviewer.llm.retry import NEVER, RetryPolicy, next_delay, retry_after_seconds

POLICY = RetryPolicy()
RETRY_INFO = "type.googleapis.com/google.rpc.RetryInfo"


def fixed(value: float) -> "FixedRng":
    return FixedRng(value)


class FixedRng:
    def __init__(self, value: float) -> None:
        self.value = value
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.value


def delay(
    attempt: int = 1,
    vendor_delay: float | None = None,
    *,
    now: float = 0.0,
    deadline: float = 300.0,
    rng: float = 0.5,
    policy: RetryPolicy = POLICY,
) -> float | None:
    return next_delay(
        policy,
        attempt=attempt,
        vendor_delay=vendor_delay,
        now=now,
        deadline=deadline,
        rng=fixed(rng),
    )


# --- the policy --------------------------------------------------------------------------------


def test_the_default_policy_matches_the_plan() -> None:
    assert POLICY.max_attempts == 3
    assert POLICY.base_delay == 0.5
    assert POLICY.max_delay == 8.0
    assert POLICY.max_vendor_delay == 60.0
    assert POLICY.deadline_margin == 10.0


def test_at_most_three_attempts_in_all() -> None:
    assert delay(attempt=1) is not None
    assert delay(attempt=2) is not None
    assert delay(attempt=3) is None
    assert delay(attempt=4) is None


@pytest.mark.parametrize(
    ("attempt", "cap"),
    [(1, 0.5), (2, 1.0), (3, 2.0), (4, 4.0), (5, 8.0), (6, 8.0), (9, 8.0)],
)
def test_full_jitter_stays_between_zero_and_the_capped_exponential(
    attempt: int, cap: float
) -> None:
    roomy = RetryPolicy(max_attempts=20)

    assert delay(attempt, rng=0.0, policy=roomy) == 0.0
    assert delay(attempt, rng=0.5, policy=roomy) == pytest.approx(cap / 2)
    high = delay(attempt, rng=0.999999, policy=roomy)
    assert high is not None
    assert high < cap


@pytest.mark.parametrize("value", [-1.0, 7.0, math.nan])
def test_an_out_of_range_rng_value_is_kept_inside_the_cap(value: float) -> None:
    chosen = delay(rng=value)

    assert chosen is not None
    assert 0.0 <= chosen <= POLICY.base_delay


def test_a_vendor_delay_replaces_the_computed_one() -> None:
    rng = fixed(0.9)

    chosen = next_delay(POLICY, attempt=1, vendor_delay=5.0, now=0.0, deadline=300.0, rng=rng)

    assert chosen == 5.0
    assert rng.calls == 0


def test_a_vendor_delay_of_exactly_sixty_seconds_is_honoured() -> None:
    assert delay(vendor_delay=60.0) == 60.0


@pytest.mark.parametrize("vendor_delay", [60.5, 61.0, 999999.0, NEVER])
def test_a_vendor_delay_over_sixty_seconds_means_no_retry(vendor_delay: float) -> None:
    assert delay(vendor_delay=vendor_delay) is None


def test_a_retry_happens_only_when_the_wait_and_ten_seconds_fit_before_the_deadline() -> None:
    assert delay(vendor_delay=20.0, now=100.0, deadline=130.0) == 20.0
    assert delay(vendor_delay=20.0, now=100.0, deadline=129.9) is None
    assert delay(rng=0.0, now=100.0, deadline=109.9) is None


# --- retry_after_seconds -----------------------------------------------------------------------


def headers(**values: str) -> httpx.Headers:
    return httpx.Headers({name.replace("_", "-"): value for name, value in values.items()})


@pytest.mark.parametrize(("value", "seconds"), [("0", 0.0), ("7", 7.0), ("60", 60.0), (" 7 ", 7.0)])
def test_retry_after_in_whole_seconds_is_read(value: str, seconds: float) -> None:
    assert retry_after_seconds(headers(retry_after=value), None) == seconds


def test_a_huge_retry_after_never_sleeps_past_the_deadline() -> None:
    wait = retry_after_seconds(headers(retry_after="999999"), None)

    assert wait == 999999.0
    assert delay(vendor_delay=wait) is None


def test_an_absurdly_long_retry_after_means_no_retry() -> None:
    assert retry_after_seconds(headers(retry_after="9" * 400), None) == NEVER


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("Wed, 21 Oct 2026 07:28:00 GMT", id="http-date"),
        pytest.param("1.5", id="fraction"),
        pytest.param("-3", id="negative"),
        pytest.param("", id="empty"),
        pytest.param("7s", id="suffix"),
    ],
)
def test_other_retry_after_forms_are_ignored(value: str) -> None:
    assert retry_after_seconds(headers(retry_after=value), None) is None


def test_a_non_ascii_digit_is_ignored() -> None:
    # httpx decodes a non-ASCII header value rather than refusing it, and str.isdigit() accepts it.
    assert retry_after_seconds({"retry-after": "\u0663"}, None) is None


@pytest.mark.parametrize("value", ["false", "FALSE", " false "])
def test_x_should_retry_false_means_no_retry(value: str) -> None:
    wait = retry_after_seconds(headers(x_should_retry=value, retry_after="1"), None)

    assert wait == NEVER
    assert delay(vendor_delay=wait) is None


def test_x_should_retry_true_is_no_hint() -> None:
    assert retry_after_seconds(headers(x_should_retry="true"), None) is None


def gemini_body(retry_delay: object, type_url: str = RETRY_INFO) -> object:
    return {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": []},
                {"@type": type_url, "retryDelay": retry_delay},
            ],
        }
    }


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("37s", 37.0), ("0.2s", 1.0), ("1.000000001s", 2.0), ("0s", 0.0), ("999999s", 999999.0)],
)
def test_gemini_retry_info_is_read_and_rounded_up(value: str, seconds: float) -> None:
    assert retry_after_seconds(headers(), gemini_body(value)) == seconds


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(gemini_body("37"), id="no-unit"),
        pytest.param(gemini_body("1m"), id="minutes"),
        pytest.param(gemini_body("9999999s"), id="seven-digits"),
        pytest.param(gemini_body(37), id="number"),
        pytest.param(gemini_body("37s", "type.googleapis.com/google.rpc.Help"), id="other-type"),
        pytest.param({"error": {"details": "37s"}}, id="details-not-a-list"),
        pytest.param({"error": "37s"}, id="error-not-an-object"),
        pytest.param(["37s"], id="not-an-object"),
        pytest.param(None, id="no-body"),
    ],
)
def test_other_gemini_bodies_give_no_hint(body: object) -> None:
    assert retry_after_seconds(headers(), body) is None


def test_the_header_wins_over_the_body() -> None:
    assert retry_after_seconds(headers(retry_after="3"), gemini_body("37s")) == 3.0
