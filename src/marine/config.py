from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
STATIC_DIR = DATA_DIR / "static"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
CACHE_DIR = DATA_DIR / "cache"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # -- LLM: the only paid-or-free-tier component. "auto" picks gemini > anthropic > none.
    llm_provider: str = "auto"  # auto | gemini | anthropic | ollama | none
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"  # verified 2026-09-16; free tier, Tamil OK
    # Tried in order when the model above is out of its daily free quota (429) or overloaded
    # (503). Free-tier quotas are per model, so each fallback has its own daily allowance.
    gemini_fallback_models: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    llm_timeout_s: float = 20.0  # Anthropic and Ollama
    # Gemini, measured 2026-12-27 (BUILD_LOG Step 57): the backup models mostly start within
    # 1.4 s and paused for 0.9 s at most; the main one took 5 to 19 s; one call never answered.
    llm_first_word_s: float = 2.5  # nothing by then: the other models are asked as well
    llm_deadline_s: float = 12.0  # nothing from any model by then: carry on without
    llm_stall_s: float = 3.0  # silence in the middle of a reply
    copernicus_username: str = ""
    copernicus_password: str = ""
    imd_api_key: str = ""
    bhashini_user_id: str = ""
    bhashini_api_key: str = ""

    # Any single fetch slower than this falls down the source chain (CLAUDE.md rule 3).
    fetch_timeout_s: float = 2.0
    # Sources that are slow by nature (WFS downloads) get this budget in the snapshot job only.
    snapshot_timeout_s: float = 60.0
    # FORCE_OFFLINE=1: refuse every outbound request (data sources and the model), as if the
    # wifi were off — for rehearsing the offline demo. Cache and snapshot still answer.
    force_offline: bool = False
    # OPEN_TO_ALL=1: anyone can reach this server, so questions are counted (marine/limits.py).
    # Not "public": Windows sets PUBLIC to a folder.
    open_to_all: bool = False
    # The built page (web/dist), served by this server too when set: one address for everything.
    page_dir: str = ""


settings = Settings()
