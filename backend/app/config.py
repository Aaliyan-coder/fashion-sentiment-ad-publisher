"""Application settings, read from environment variables / the project-root .env file."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql://pkfashion:pkfashion@localhost:5432/pkfashion"

    # --- YouTube Data API v3 -------------------------------------------------
    youtube_api_keys: str = ""                 # comma-separated, rotated automatically
    youtube_daily_quota_per_key: int = 10_000
    youtube_quota_reserve: int = 100           # units per key left unused as a safety margin
    youtube_max_units_per_run: int = 0         # 0 = no per-run cap
    youtube_discovery_share: float = 0.5       # max share of today's quota spent on search (rest -> comments)
    search_region_code: str = "PK"
    search_max_pages: int = 1                  # pages (50 results, 100 units each) per query per cycle
    search_recheck_days: int = 7               # re-run each search query for new videos every N days
    uploads_recheck_days: int = 1
    max_new_videos_per_brand: int = 200        # per run
    comment_recheck_days_recent: int = 2       # videos < 30 days old
    comment_recheck_days_old: int = 30
    max_videos_per_run: int = 2000

    # --- Product catalogs -------------------------------------------------------
    catalog_user_agent: str = "PKFashionSentimentBot/1.0 (research; contact: you@example.com)"
    catalog_request_delay: float = 2.0         # seconds between requests to the same host
    catalog_max_products_per_brand: int = 3000
    catalog_cache_hours: int = 20
    catalog_recheck_days: int = 7

    # --- Matching -------------------------------------------------------------
    match_threshold: float = 0.72

    # --- Sentiment ------------------------------------------------------------
    sentiment_model: str = "cardiffnlp/twitter-xlm-roberta-base-sentiment"
    sentiment_batch_size: int = 32
    sentiment_max_length: int = 128
    sentiment_text_mode: str = "demojized"     # demojized | raw  (raw keeps emoji characters)
    sentiment_db_batch: int = 512

    # --- Gemini chatbot ------------------------------------------------------
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # --- Ad publisher (Cloudflare R2 -> YouTube) -------------------------------
    publisher_admin_password: str = ""         # password for the /publish page
    publisher_secret_key: str = ""             # signs sessions, encrypts the stored Google token
    publisher_session_hours: int = 12
    publisher_frontend_url: str = ""           # where Google sign-in returns to; default = first CORS origin
    publisher_runner_enabled: bool = True      # run the upload queue inside the API process
    publisher_chunk_mb: int = 8                # upload chunk size (also the memory used per upload)
    publisher_max_attempts: int = 5            # automatic resumes before an upload is marked failed
    publisher_stale_minutes: int = 10          # an upload silent for this long is resumed by another runner
    publisher_default_privacy: str = "private"  # private | unlisted | public
    r2_account_id: str = ""
    r2_endpoint_url: str = ""                  # optional override, e.g. the EU jurisdiction endpoint
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    r2_prefix: str = ""                        # only objects under this folder are listed / uploadable
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = "http://localhost:8000/api/publisher/oauth/callback"

    # --- API ------------------------------------------------------------------
    cors_origins: str = "http://localhost:3000"
    api_cache_ttl: int = 300

    # --- Scheduler (worker) ---------------------------------------------------
    schedule_timezone: str = "Asia/Karachi"
    # YouTube quota resets at midnight US Pacific = 12:00/13:00 PKT, so collect after that.
    collect_cron: str = "0 14 * * *"
    catalog_cron: str = "0 4 * * 0"
    sentiment_cron: str = "30 */3 * * *"
    run_on_start: bool = False

    # --- Paths ----------------------------------------------------------------
    brands_config: Path = ROOT_DIR / "config" / "brands.yaml"
    categories_config: Path = ROOT_DIR / "config" / "categories.yaml"
    aspects_config: Path = ROOT_DIR / "config" / "aspects.yaml"
    schema_path: Path = ROOT_DIR / "db" / "schema.sql"
    data_dir: Path = ROOT_DIR / "data"

    @property
    def api_keys(self) -> list[str]:
        return [k.strip() for k in self.youtube_api_keys.split(",") if k.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # --- Ad publisher helpers ---------------------------------------------------
    @property
    def publisher_auth_configured(self) -> bool:
        return bool(self.publisher_admin_password and self.publisher_secret_key)

    @property
    def r2_endpoint(self) -> str:
        if self.r2_endpoint_url:
            return self.r2_endpoint_url.rstrip("/")
        return f"https://{self.r2_account_id}.r2.cloudflarestorage.com" if self.r2_account_id else ""

    @property
    def r2_configured(self) -> bool:
        return bool(self.r2_endpoint and self.r2_access_key_id and self.r2_secret_access_key and self.r2_bucket)

    @property
    def r2_key_prefix(self) -> str:
        """Configured folder, normalised to '' or 'folder/'."""
        p = self.r2_prefix.strip().lstrip("/")
        return p if not p or p.endswith("/") else p + "/"

    @property
    def google_oauth_configured(self) -> bool:
        return bool(self.google_oauth_client_id and self.google_oauth_client_secret
                    and self.google_oauth_redirect_uri)

    @property
    def publisher_upload_dir(self) -> Path:
        """Where videos sent from the browser wait until they are on YouTube."""
        return self.data_dir / "ad_uploads"

    @property
    def publisher_return_url(self) -> str:
        base = self.publisher_frontend_url or (self.cors_origin_list[0] if self.cors_origin_list else "")
        return base.rstrip("/") + "/publish"


@lru_cache
def get_settings() -> Settings:
    return Settings()
