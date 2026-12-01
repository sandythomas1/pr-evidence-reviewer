"""GET /api/providers: which model providers this machine can use, and Ollama's installed models."""

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from pr_evidence_reviewer.api.errors import ErrorResponse
from pr_evidence_reviewer.errors import ProviderUnavailableError, ReviewerError
from pr_evidence_reviewer.llm.base import LLMProvider, ProviderStatus
from pr_evidence_reviewer.llm.ollama import InstalledModel, OllamaProvider

MAX_PROVIDER_ID_LENGTH = 64

# The provider field on every request that calls a model. llm.selection.select_provider checks the
# id against this runner's providers, so here it only needs to be a short string.
ProviderChoice = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=MAX_PROVIDER_ID_LENGTH,
        description="A provider id from GET /api/providers. Omit it to use the first ready one.",
    ),
]

router = APIRouter()


@router.get("/api/providers", response_model=list[ProviderStatus])
def list_providers(request: Request) -> list[ProviderStatus]:
    providers: list[LLMProvider] = request.app.state.providers
    return [provider.status() for provider in providers]


NOT_OFFERED = "Ollama isn't offered by this runner."
NO_MODELS = "No models are installed. Run `ollama pull <name>`."


class OllamaModelsResponse(BaseModel):
    reachable: bool
    detail: str
    model: str | None
    models: list[InstalledModel]


@router.get(
    "/api/providers/ollama/models",
    response_model=OllamaModelsResponse,
    responses={503: {"model": ErrorResponse}},
)
def list_ollama_models(request: Request) -> OllamaModelsResponse:
    """The models installed in the configured Ollama. Nothing in the request changes where it asks.

    Ollama being down is an empty state for the settings page (200, `reachable=false`), not an error.
    """
    providers: list[LLMProvider] = request.app.state.providers
    ollama = next((p for p in providers if isinstance(p, OllamaProvider)), None)
    if ollama is None:
        raise ProviderUnavailableError(NOT_OFFERED)
    try:
        models = ollama.installed_models()
    except ReviewerError as error:
        return OllamaModelsResponse(
            reachable=False, detail=error.message, model=ollama.model, models=[]
        )
    return OllamaModelsResponse(
        reachable=True, detail=_installed(len(models)), model=ollama.model, models=models
    )


def _installed(count: int) -> str:
    if count == 0:
        return NO_MODELS
    return "1 model installed." if count == 1 else f"{count} models installed."
