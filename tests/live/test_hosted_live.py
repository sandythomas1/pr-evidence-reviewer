"""Opt-in live smoke test of the API-key providers against the real vendors (api-key-adapters task 12).

The offline tests prove our side of each request against recorded shapes. Only a real call proves the
vendor still accepts them and that the default model ids exist. It sends one tiny claim-extraction
request per vendor with the default model, and it spends real money, so it runs only when asked:

    PREV_LIVE_HOSTED=1 uv run pytest tests/live/test_hosted_live.py -v -rs

Each vendor is skipped unless its key is saved in your own key store (the default data folder, the
one `prev serve` uses). Nothing is written anywhere; the key is read, never printed. The pull
request text is made up and holds no code.
"""

import asyncio
import os

import pytest

from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.domain.claims import ExtractionOutput
from pr_evidence_reviewer.errors import ReviewerError
from pr_evidence_reviewer.keys.store import KeyStore
from pr_evidence_reviewer.llm.anthropic_api import VENDOR as ANTHROPIC
from pr_evidence_reviewer.llm.base import StructuredRequest
from pr_evidence_reviewer.llm.gemini_api import VENDOR as GEMINI_API
from pr_evidence_reviewer.llm.hosted import HostedApiProvider, Vendor
from pr_evidence_reviewer.llm.openai_api import VENDOR as OPENAI
from pr_evidence_reviewer.review.claim_extraction import SYSTEM_PROMPT

pytestmark = pytest.mark.skipif(
    os.environ.get("PREV_LIVE_HOSTED") != "1",
    reason="live API-key provider check: set PREV_LIVE_HOSTED=1 to run (spends money on your keys)",
)

PR_TEXT = (
    "Title: Retry failed uploads\n\n"
    "Description: upload() now retries a failed request up to three times. Adds unit tests for "
    "the retry loop."
)
REQUEST = StructuredRequest(
    system_prompt=SYSTEM_PROMPT, user_content=PR_TEXT, output_type=ExtractionOutput
)
# Generous, so a slow first token doesn't fail the smoke test; the default is 300 s.
TIMEOUT_SECONDS = 120.0


def live_provider(vendor: Vendor) -> HostedApiProvider:
    """The vendor's provider with the default model and your saved key, or a skip."""
    keys = KeyStore(Settings().data_dir)
    try:
        saved = keys.get(vendor.key)
    except ReviewerError as error:
        pytest.skip(f"{vendor.name}: the key store can't be used. {error.message}")
    if saved is None:
        pytest.skip(f"{vendor.name}: no {vendor.vendor} API key is saved")
    return HostedApiProvider(vendor, keys, vendor.default_model, timeout=TIMEOUT_SECONDS)


@pytest.mark.parametrize("vendor", [ANTHROPIC, OPENAI, GEMINI_API], ids=lambda v: v.provider_id)
def test_a_real_vendor_returns_a_validated_extraction_with_usage(vendor: Vendor) -> None:
    provider = live_provider(vendor)
    assert provider.status().available is True

    result = asyncio.run(provider.complete_structured(REQUEST))

    assert isinstance(result.output, ExtractionOutput)
    assert result.output.claims, "a PR that makes two claims should yield at least one"
    assert result.provider == vendor.provider_id
    assert result.model == vendor.default_model
    assert result.usage.input_tokens is not None
    assert result.usage.input_tokens > 0
    assert result.usage.output_tokens is not None
    assert result.usage.output_tokens > 0
