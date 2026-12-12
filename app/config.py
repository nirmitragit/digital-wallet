from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Read from environment variables or a .env file."""

    database_url: str = "postgresql://wallet:wallet@localhost:5433/wallet"
    test_database_url: str = "postgresql://wallet:wallet@localhost:5433/wallet_test"
    admin_database_url: str = "postgresql://wallet:wallet@localhost:5433/wallet"  # used to create the test DB
    llm_provider: str = "mock"  # "mock" or "anthropic"
    llm_model: str = "claude-haiku-5-5"
    anthropic_api_key: str = ""
    recon_time_utc: str = "02:00"  # nightly job time, HH:MM in UTC
    pool_size: int = 20

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
