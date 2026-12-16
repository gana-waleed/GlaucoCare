"""Settings, read from environment variables named GLAUCOCARE_* or from a .env file."""
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

API_VERSION = "0.1.3"
API_PREFIX = "/api/v1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="GLAUCOCARE_", extra="ignore")

    database_url: str = "sqlite:///./data/dev.db"
    jwt_secret: str                      # no default on purpose: the app must not start with a known secret
    access_ttl_seconds: int = 900        # 15 minutes
    refresh_ttl_days: int = 30
    link_code_ttl_hours: int = 24
    # Attempt limits inside one window. Sign-in: per email and caller address, and a looser one
    # per email whatever the address. Link codes: per account and per address. Registration: per address.
    max_failures: int = 5
    max_failures_per_email: int = 20
    max_link_attempts_per_ip: int = 20
    max_registrations_per_ip: int = 10
    failure_window_seconds: int = 900
    max_json_kb: int = 256               # largest request body on every route except the image upload

    # ----- images and the model -----
    storage_dir: str = "./data/storage"
    model_dir: str = "./models/efficientnet_b0_chaksu_disc-1.0.0"
    max_upload_mb: int = 15
    min_image_side: int = 512
    max_image_pixels: int = 30_000_000   # refuse "decompression bombs": small files that unpack to huge images
    max_parallel_decodes: int = 2        # a decoded 30-megapixel image is about 90 MB; cap how many at once
    file_url_ttl_seconds: int = 3600     # how long a signed image link works
    # The worker takes queued analyses and runs the model. In development it runs as a thread
    # inside the API process. In production set this to false and run `python -m app.services.worker`
    # as its own process, so a slow model never slows the API down.
    inline_worker: bool = True
    worker_poll_seconds: float = 0.5
    job_stale_seconds: int = 300         # a job stuck in "processing" this long is taken back
    job_max_attempts: int = 3

    @field_validator("jwt_secret")
    @classmethod
    def _long_enough(cls, v):
        if len(v) < 32:
            raise ValueError("GLAUCOCARE_JWT_SECRET must be at least 32 characters")
        return v
