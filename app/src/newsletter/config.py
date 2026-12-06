from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_FEEDS = ",".join(
    [
        "https://openai.com/news/rss.xml",
        "https://blog.google/technology/ai/rss/",
        "https://huggingface.co/blog/feed.xml",
        "https://simonwillison.net/atom/everything/",
        "https://techcrunch.com/category/artificial-intelligence/feed/",
    ]
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    newsletter_name: str = "The AI Brief for Developers"
    site_url: str = "https://aibrief.dev"
    owner_name: str = "Vaishnavi Thekkekkara"
    owner_email: str = ""
    from_name: str = "Vaishnavi Thekkekkara"
    from_email: str = "vaishnavi@aibrief.dev"
    tz: str = "Asia/Kolkata"

    database_url: str = "postgresql://newsletter_app:change-me@db:5432/newsletter"
    agent_database_url: str = "postgresql://newsletter_agent:change-me@db:5432/newsletter"

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = 180
    llm_max_retries: int = 3
    # Payload size knobs. Lower these for providers with a low tokens-per-minute
    # limit (for example Groq's free plan).
    llm_pick_limit: int = 120
    llm_candidate_summary_chars: int = 400
    research_excerpt_chars: int = 8000

    feeds: str = DEFAULT_FEEDS

    pipeline_hour: int = 5
    pipeline_minute: int = 30
    approval_cutoff_hour: int = 7
    approval_cutoff_minute: int = 30
    discard_hour: int = 7
    discard_minute: int = 45
    send_hour: int = 8
    practice_mode: bool = True
    enable_scheduler: bool = True

    review_username: str = "vaishnavi"
    review_password: str = ""

    # Reader email sign-in and the MCP endpoint. Generate both with
    # `python -c "import secrets; print(secrets.token_hex(32))"`.
    session_secret: str = ""
    mcp_token: str = ""
    login_link_ttl_minutes: int = 15
    session_ttl_days: int = 30

    listmonk_url: str = "http://listmonk:9000"
    listmonk_admin_user: str = ""
    listmonk_admin_password: str = ""
    listmonk_api_user: str = ""
    listmonk_api_token: str = ""
    listmonk_list_id: int | None = None

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""

    @field_validator("listmonk_list_id", mode="before")
    @classmethod
    def blank_to_none(cls, value: object) -> object:
        if value == "" or value is None:
            return None
        return value

    @property
    def feed_urls(self) -> list[str]:
        return [f.strip() for f in self.feeds.split(",") if f.strip()]

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def unsubscribe_url(self) -> str:
        return f"{self.site_url.rstrip('/')}/subscription"


@lru_cache
def get_settings() -> Settings:
    return Settings()
