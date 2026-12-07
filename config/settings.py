from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    gemini_max_rpm: int = 12
    gemini_request_delay_seconds: float = 4.0
    hf_token: str = ""
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    database_path: str = "data/jobs.db"
    country_salaries_path: str = "data/country_salaries.json"
    job_applications_path: str = "data/job_applications.json"
    log_level: str = "INFO"

    # Optional LinkedIn session cookie (li_at) for authenticated post access
    linkedin_li_at: str = ""

    # Comma-separated list of company names to ignore during scraping and applying
    company_blacklist: str = ""

    # Wuzzuf Account Credentials (for automated job application)
    wuzzuf_email: str = ""
    wuzzuf_username: str = ""
    wuzzuf_password: str = ""

    # SMTP / Email Application Settings (LinkedIn Recruiter Posts)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_from_name: str = "Adel Salah"
    smtp_use_tls: bool = True
    email_dry_run: bool = True  # SAFETY DEFAULT: True prevents real email dispatch
    candidate_cv_path: str = ""

    # Base directory of the project
    base_dir: Path = Path(__file__).resolve().parent.parent

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parent.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def absolute_db_path(self) -> Path:
        return self.base_dir / self.database_path

    @property
    def blacklisted_companies(self) -> list[str]:
        return [c.strip().lower() for c in self.company_blacklist.split(",") if c.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
