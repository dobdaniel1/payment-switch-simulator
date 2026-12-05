import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./switch.db")
    pan_hash_key: str = os.getenv("PAN_HASH_KEY", "dev-only-key")
    enable_admin: bool = os.getenv("ENABLE_ADMIN", "true").lower() == "true"
    # A terminal waits a few seconds at most; answer before it gives up.
    request_timeout: float = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "4"))


settings = Settings()
