import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./switch.db")
    pan_hash_key: str = os.getenv("PAN_HASH_KEY", "dev-only-key")
    # Empty disables every operator endpoint. Set a long random value outside local runs.
    operator_key: str = os.getenv("OPERATOR_KEY", "")
    enable_admin: bool = os.getenv("ENABLE_ADMIN", "true").lower() == "true"
    # A terminal waits a few seconds at most; answer before it gives up.
    request_timeout: float = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "4"))
    max_body_bytes: int = int(os.getenv("MAX_BODY_BYTES", str(1024 * 1024)))


settings = Settings()
