from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, field_validator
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

    newsletter_name: str = "The AI Brief"
    site_url: str = "https://aibrief.dev"
    owner_name: str = "Vaishnavi Thekkekkara"
    owner_email: str = ""
    from_name: str = "Vaishnavi Thekkekkara"
    from_email: str = "vaishnavi@aibrief.dev"
    tz: str = Field(
        default="Asia/Kolkata",
        validation_alias=AliasChoices("NEWSLETTER_TZ", "TZ"),
    )

    database_url: str = "postgresql://newsletter_app:change-me@db:5432/newsletter"
    agent_database_url: str = "postgresql://newsletter_agent:change-me@db:5432/newsletter"

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: int = 180
    llm_max_retries: int = 3
    llm_max_tokens: int = 3072
    # Payload size knobs. Lower these for providers with a low tokens-per-minute
    # limit (for example Groq's free plan).
    llm_pick_limit: int = 120
    llm_candidate_summary_chars: int = 400
    research_excerpt_chars: int = 8000

    feeds: str = DEFAULT_FEEDS

    pipeline_hour: int = 5
    pipeline_minute: int = 30
    practice_mode: bool = True
    enable_scheduler: bool = True

    review_username: str = "vaishnavi"
    review_password: str = ""

    # Reader email sign-in and the MCP endpoint. Generate both with
    # `python -c "import secrets; print(secrets.token_hex(32))"`.
    session_secret: str = ""
    mcp_token: str = ""
    login_code_ttl_minutes: int = 10
    session_ttl_days: int = 30

    listmonk_url: str = "http://listmonk:9000"
    # Public URL of the listmonk instance, used for double opt-in links. It
    # defaults to LISTMONK_URL, which is already the public API URL in
    # production (Vercel calling Render).
    listmonk_public_url: str = ""
    listmonk_admin_user: str = ""
    listmonk_admin_password: str = ""
    listmonk_api_user: str = ""
    listmonk_api_token: str = ""
    listmonk_list_id: int | None = None
    # Messenger registered in listmonk for app-delivered campaigns. Production
    # uses a custom HTTP messenger backed by this app; the default is
    # listmonk's built-in SMTP emailer for local development.
    listmonk_messenger: str = "email"
    # Send the double opt-in confirmation from this app (Vercel/Gmail) instead
    # of listmonk's built-in SMTP. Keep false until listmonk's automatic opt-in
    # email is disabled with app.send_optin_confirmation=false.
    send_optin_via_app: bool = False

    # HTTP Basic credentials that listmonk uses to call POST /api/messenger.
    # Never commit real values. If either is empty the endpoint returns 503.
    messenger_username: str = ""
    messenger_password: str = ""
    # A conservative Gmail/Workspace quota guard, checked against the
    # messenger_sends table over a rolling 24 hours.
    messenger_daily_limit: int = 400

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

    @property
    def listmonk_root(self) -> str:
        return (self.listmonk_public_url or self.listmonk_url).rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
