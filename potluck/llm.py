"""Model access, kept behind one function.

Two roles, and they are deliberately separate:

  planner     the model that reads the conversation and decides what to
              propose. Quality matters; it runs a handful of times a day.
  classifier  the intent classifier from phase 5. It labels *every* message in
              the room, so it must be cheap and fast. Recall on the actionable
              labels matters more than anything else.

Because both are "provider:model" strings from the environment, the two roles
can come from different vendors, and switching either is an env var rather
than a code change.
"""

from functools import lru_cache
from typing import Literal

from langchain.chat_models import init_chat_model

from potluck.config import get_settings

Role = Literal["planner", "classifier"]


@lru_cache
def get_chat_model(role: Role = "planner"):
    """The model for a role, with its key passed in explicitly.

    The key comes from settings, not the environment: pydantic-settings reads
    `.env` without exporting it, so a provider SDK looking in os.environ would
    find nothing when the app runs outside Docker (`make dev`). Temperature is
    left at the provider's default; recent OpenAI models reject other values.

    OpenAI models go through the Responses API. The GPT-6 Sol models only do
    tool calling there (Chat Completions refuses it), and structured output is
    a tool call, so on Chat Completions every planner call failed.
    """
    settings = get_settings()
    spec = settings.planner_model if role == "planner" else settings.classifier_model
    provider = spec.split(":", 1)[0]
    key = {"openai": settings.openai_api_key, "anthropic": settings.anthropic_api_key}.get(provider)
    options: dict = {"api_key": key} if key else {}
    if provider == "openai":
        options["use_responses_api"] = True
    return init_chat_model(spec, **options)


def configured_models() -> dict[str, str]:
    """What /readyz reports, so a misconfigured deploy is obvious."""
    settings = get_settings()
    return {"planner": settings.planner_model, "classifier": settings.classifier_model}


def missing_key_for(role: Role) -> str | None:
    """The env var this role's model needs and doesn't have, if any."""
    settings = get_settings()
    spec = settings.planner_model if role == "planner" else settings.classifier_model
    if spec.startswith("anthropic:") and not settings.anthropic_api_key:
        return "ANTHROPIC_API_KEY"
    if spec.startswith("openai:") and not settings.openai_api_key:
        return "OPENAI_API_KEY"
    return None


def missing_api_keys() -> list[str]:
    """Which providers are referenced by the model settings but have no key."""
    settings = get_settings()
    specs = f"{settings.planner_model} {settings.classifier_model}"
    missing = []
    if "anthropic" in specs and not settings.anthropic_api_key:
        missing.append("ANTHROPIC_API_KEY")
    if "openai" in specs and not settings.openai_api_key:
        missing.append("OPENAI_API_KEY")
    return missing
