"""Every knob in one place, every value from the environment.

Nothing else in the codebase may read os.environ directly. That rule is what
lets someone else run Potluck for their own group with nothing but a .env file.
"""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- app ---------------------------------------------------------------
    app_name: str = "potluck"
    env: Literal["local", "staging", "prod"] = "local"
    log_level: str = "INFO"
    port: int = 8000

    # --- safety ------------------------------------------------------------
    # The master switch. While true, no tool call that spends money runs for
    # real. Default is ON so that forgetting to set it can never cost you a
    # biryani.
    dry_run: bool = True
    # Where Swiggy's data comes from while DRY_RUN is on:
    #   fake  the in-process fake Swiggy: made-up restaurants and addresses
    #   live  practice mode: real Swiggy for everything (your addresses, real
    #         search, menus and cart) except the calls that spend money, which
    #         the client stops and answers itself
    # Ignored when DRY_RUN is off: then everything is live.
    swiggy_data: Literal["fake", "live"] = "fake"
    daily_budget_inr: int = 1500

    # --- database ----------------------------------------------------------
    database_url: str = "postgresql+asyncpg://potluck:potluck@localhost:5432/potluck"

    @property
    def swiggy_mode(self) -> Literal["fake", "practice", "live"]:
        """fake: nothing real. practice: real data, no money. live: real orders."""
        if not self.dry_run:
            return "live"
        return "practice" if self.swiggy_data == "live" else "fake"

    db_echo: bool = False

    # --- models ------------------------------------------------------------
    # "provider:model" strings, resolved by langchain's init_chat_model. OpenAI
    # by default; any provider init_chat_model knows works with its key set.
    planner_model: str = "openai:gpt-6.2-sol"
    # The cheap model that labels every message (phase 5). GATE_MODEL is the
    # old name from the relevance-gate plan and is still accepted.
    classifier_model: str = Field(
        default="openai:gpt-6-luna",
        validation_alias=AliasChoices("classifier_model", "gate_model"),
    )
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None

    # --- the room (phase 1) ------------------------------------------------
    # Where people open the room. Used to build invite and guest links; when
    # unset, links are built from the request's own address.
    public_base_url: str | None = None
    # The household's clock. "Tonight" and "end of the night" are local ideas.
    timezone: str = "Asia/Kolkata"
    # A night belongs to the evening it started in until this hour the next
    # morning, so a 1am "who's paying?" still lands in last night's room.
    # Guest links expire at this hour too.
    night_ends_hour: int = Field(default=4, ge=0, le=12)

    # --- security ----------------------------------------------------------
    # Used to derive the key that encrypts Swiggy tokens at rest.
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    secret_key: str | None = None

    # --- swiggy mcp --------------------------------------------------------
    # The surface URLs are fixed; only the base changes (never, in practice).
    swiggy_base_url: str = "https://mcp.swiggy.com"
    swiggy_scopes: str = "mcp:tools mcp:resources mcp:prompts"
    # Must exactly match a registered redirect. http://localhost is allowed for
    # development; everything else has to be https.
    swiggy_redirect_uri: str = "http://localhost:8000/auth/swiggy/callback"

    # Development shim ONLY, read by potluck/scripts/probe.py and nothing else.
    # The agent resolves the address through the human — see "Deferred
    # requirements" in CLAUDE.md.
    swiggy_dev_address_id: str | None = None

    @property
    def swiggy_food_url(self) -> str:
        return f"{self.swiggy_base_url}/food"

    @property
    def swiggy_instamart_url(self) -> str:
        return f"{self.swiggy_base_url}/im"

    @property
    def swiggy_dineout_url(self) -> str:
        return f"{self.swiggy_base_url}/dineout"

    @property
    def is_local(self) -> bool:
        return self.env == "local"


@lru_cache
def get_settings() -> Settings:
    """Cached so the .env file is parsed once per process."""
    return Settings()
