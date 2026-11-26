from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    platform_base_url: str = "http://localhost:8000"
    agent_client_id: str = "livedeal"
    agent_client_secret: str = ""
    agent_public_url: str = "http://localhost:8100"
    llm_provider: str = "gemini"
    llm_api_key: str = ""
    llm_model: str = ""
    token_enc_key: str = ""
    database_url: str = "postgresql+asyncpg://livedeal:change-me@127.0.0.1:5433/livedeal"
