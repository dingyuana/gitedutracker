from __future__ import annotations
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict

_settings: Optional[Settings] = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # GitHub
    github_token: str = ""
    # LLM
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_context_max_chars: int = 12000
    # SMTP
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_from: str = ""
    # 批量发信间隔（秒），避免服务商按连接/频率限流（QQ 个人邮箱需 ≥1s）
    smtp_send_interval: float = 2.0
    # Admin
    admin_password: str = ""
    # 会话 cookie 签名密钥（留空则从 ADMIN_PASSWORD 派生；显式配置后轮换可失效全部会话）
    secret_key: str = ""
    # Scheduler
    auto_run_time: str = ""
    # DB
    database_url: str = "sqlite:///./data/github_tracker.db"
    # TZ
    tz: str = "Asia/Shanghai"

    @property
    def require_auth(self) -> bool:
        return bool(self.admin_password.strip())


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
