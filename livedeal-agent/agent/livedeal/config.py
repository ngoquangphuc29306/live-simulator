from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Single .env file at livedeal-agent/.env shared by docker-compose and local Python runs.
AGENT_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=AGENT_ROOT_ENV, extra="ignore")

    platform_base_url: str = "http://localhost:8000"
    agent_client_id: str = "livedeal"
    agent_client_secret: str = ""
    agent_public_url: str = "http://localhost:8100"
    allowed_embed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    openai_api_key: str = ""
    llm_model: str = "gpt-5.4-mini"
    stt_model: str = "gpt-transcribe"
    speech_needs_confirm: bool = False
    delegated_momo_demo_paid: bool = False
    dialogue_mode: Literal["legacy", "shadow", "adaptive"] = "adaptive"
    segment_queue_max: int = 8
    stt_timeout_s: float = 18.0
    llm_budget_capacity: int = 30
    llm_budget_refill_per_min: float = 4.0
    llm_budget_reserve_p0: int = 10
    shadow_budget_capacity: int = 20
    shadow_budget_refill_per_min: float = 3.0
    # Lets typed text stand in for the seller's voice, for the scenario runner only. Never on when public.
    allow_speech_injection: bool = False
    # Drafting a task calls the language model before any task limit applies, and anyone can register.
    drafts_per_account_per_10_min: int = 10
    drafts_at_once: int = 3
    token_enc_key: str = ""
    agent_db_password: str = "change-me"
    database_url: str = ""

    @model_validator(mode="after")
    def _default_database_url(self) -> "Settings":
        if not self.database_url:
            self.database_url = (
                f"postgresql+asyncpg://livedeal:{self.agent_db_password}@127.0.0.1:5433/livedeal"
            )
        return self
