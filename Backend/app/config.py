"""All settings in one place. Values come from Backend/.env (see .env.example)."""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")

    database_url: str = "postgresql+psycopg://marketpulse:marketpulse@127.0.0.1:5432/marketpulse"
    # Fernet key used to encrypt LLM API keys. Generated into Backend/.secret_key when empty.
    app_secret_key: str = ""
    # Comma-separated list of allowed browser origins, e.g. "https://marketpulse.vercel.app,http://localhost:3010"
    frontend_origin: str = "http://localhost:3010"
    # When set (production), settings, watchlist, alerts, jobs and unlimited AI use need header X-Admin-Token.
    admin_token: str = ""

    # NSE MCP
    nse_bhavcopy_url: str = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
    nse_live_url: str = "https://mcp.nseindia.in/cmmkt/mcp"
    nse_concurrency: int = 3          # be polite: NSE MCP is a free shared service

    # Universe and analytics
    universe: str = "nifty500"        # nifty50 | nifty100 | nifty200 | nifty500
    backfill_months: int = 12
    benchmark_index: str = "Nifty 500"
    mover_min_z: float = 2.5
    mover_min_ret: float = 0.02
    mover_min_vol_ratio: float = 1.5

    # Jobs. On a free host that sleeps (Render), disable the scheduler and let an external cron call
    # POST /api/v1/jobs/{name} with header X-Jobs-Token: <JOBS_TOKEN>.
    scheduler_enabled: bool = True
    jobs_token: str = ""
    news_interval_min: int = 5

    # Optional: seed one LLM provider on first start (the UI is the normal way)
    llm_provider: str = ""            # preset id from llm_providers.yaml, e.g. "openrouter"
    llm_model: str = ""
    llm_api_key: str = ""


settings = Settings()

UNIVERSE_FILES = {
    "nifty50": "ind_nifty50list.csv",
    "nifty100": "ind_nifty100list.csv",
    "nifty200": "ind_nifty200list.csv",
    "nifty500": "ind_nifty500list.csv",
}
