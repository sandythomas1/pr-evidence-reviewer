import httpx
import pytest
from fastapi.testclient import TestClient

from pr_evidence_reviewer.api.app import create_app
from pr_evidence_reviewer.config import Settings
from pr_evidence_reviewer.llm.claude_code import ClaudeCodeProvider
from pr_evidence_reviewer.llm.ollama import (
    NO_MODEL,
    STATUS_TIMEOUT,
    UNEXPECTED,
    UNREACHABLE,
    OllamaProvider,
)
from tests.client import local_client
from tests.llm import test_ollama as ollama_tests
from tests.llm.fakes import FakeProvider
from tests.llm.test_ollama import MODEL, answer, fail_with, tags


def test_lists_each_provider_with_its_availability() -> None:
    app = create_app(
        providers=[ClaudeCodeProvider(which=lambda _: None), FakeProvider(available=True)]
    )

    response = local_client(app).get("/api/providers")

    assert response.status_code == 200
    claude, fake = response.json()
    assert claude["id"] == "claude_code"
    assert claude["available"] is False
    assert "isn't installed" in claude["detail"]
    assert fake == {"id": "fake", "name": "Fake model", "available": True, "detail": "Ready."}


def test_signed_in_cli_providers_then_ollama_are_offered_by_default_in_order() -> None:
    response = local_client(create_app()).get("/api/providers")

    assert response.status_code == 200
    assert [provider["id"] for provider in response.json()] == [
        "claude_code",
        "codex",
        "gemini",
        "ollama",
    ]
    # No model is configured by default, so this status needs no call to Ollama.
    assert response.json()[-1] == {
        "id": "ollama",
        "name": "Ollama",
        "available": False,
        "detail": NO_MODEL,
    }


def test_create_app_wires_the_configured_ollama_settings() -> None:
    settings = Settings(
        ollama_url="http://192.168.1.20:11434", ollama_model="llama3.1:8b", ollama_allow_remote=True
    )

    ollama = create_app(settings).state.providers[-1]

    assert isinstance(ollama, OllamaProvider)
    assert ollama.model == "llama3.1:8b"
    assert ollama._endpoint.url == httpx.URL("http://192.168.1.20:11434")
    assert ollama._endpoint.remote is True


# GET /api/providers/ollama/models (task 8)

MODELS_PATH = "/api/providers/ollama/models"


def models_client(respond: ollama_tests.Handler, model: str | None = MODEL) -> TestClient:
    ollama, _ = ollama_tests.provider(respond, model=model)
    return local_client(create_app(providers=[FakeProvider(available=True), ollama]))


def test_lists_the_installed_models_sorted_with_size_and_time() -> None:
    body = tags(
        "qwen2.5:7b",
        "llama3.1:8b",
        size=4_920_753_328,
        modified_at="2026-11-20T10:00:00.123456789-08:00",
    )

    response = models_client(answer(body)).get(MODELS_PATH)

    assert response.status_code == 200
    entry = {"size_bytes": 4_920_753_328, "modified_at": "2026-11-20T10:00:00.123456-08:00"}
    assert response.json() == {
        "reachable": True,
        "detail": "2 models installed.",
        "model": MODEL,
        "models": [{"name": "llama3.1:8b", **entry}, {"name": "qwen2.5:7b", **entry}],
    }


def test_one_model_reads_naturally() -> None:
    response = models_client(answer(tags("llama3.1:8b"))).get(MODELS_PATH)

    assert response.json()["detail"] == "1 model installed."


def test_no_models_installed_says_how_to_get_one() -> None:
    response = models_client(answer(tags()), model=None).get(MODELS_PATH)

    assert response.status_code == 200
    assert response.json() == {
        "reachable": True,
        "detail": "No models are installed. Run `ollama pull <name>`.",
        "model": None,
        "models": [],
    }


@pytest.mark.parametrize(
    ("respond", "detail"),
    [
        pytest.param(fail_with(httpx.ConnectError), UNREACHABLE, id="down"),
        pytest.param(fail_with(httpx.ReadTimeout), STATUS_TIMEOUT, id="timeout"),
        pytest.param(answer({"error": "boom"}, status=500), UNEXPECTED, id="error"),
        pytest.param(answer(["not", "tags"]), UNEXPECTED, id="odd-answer"),
    ],
)
def test_ollama_not_answering_is_an_empty_state_not_an_error(
    respond: ollama_tests.Handler, detail: str
) -> None:
    response = models_client(respond).get(MODELS_PATH)

    assert response.status_code == 200
    assert response.json() == {"reachable": False, "detail": detail, "model": MODEL, "models": []}


def test_a_runner_without_ollama_says_so() -> None:
    app = create_app(providers=[FakeProvider(available=True)])

    response = local_client(app).get(MODELS_PATH)

    assert response.status_code == 503
    assert response.json() == {
        "error": {"code": "llm_unavailable", "message": "Ollama isn't offered by this runner."}
    }


def test_a_page_on_another_origin_gets_no_cors_permission() -> None:
    response = models_client(answer(tags("llama3.1:8b"))).get(
        MODELS_PATH, headers={"Origin": "https://evil.example"}
    )

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
