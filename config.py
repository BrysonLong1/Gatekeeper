# config.py
from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv

# ------------------------
# Load environment (.env)
# ------------------------
PROJECT_ROOT = Path(__file__).resolve().parent
env_file = PROJECT_ROOT / ".env"
if env_file.exists():
    load_dotenv(env_file)

# ------------------------
# App / Flask
# ------------------------
FLASK_ENV = os.getenv("FLASK_ENV", "production").lower()
PORT = int(os.getenv("PORT", "8080"))
DEBUG = FLASK_ENV != "production"

# ------------------------
# Database
# ------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set. Put it in .env or your environment."
    )

# ------------------------
# Redis (queue, rate limits)
# ------------------------
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# ------------------------
# Auth (webhook security)
# ------------------------
# If HMAC_SECRET is set, webhook requests must be signed with HMAC.
HMAC_SECRET = os.getenv("HMAC_SECRET", "").strip()

# Allowlisted app keys (X-App-Key)
APP_KEYS: dict[str, str] = {}
_default_app_key = os.getenv("APP_KEY", "").strip()
if _default_app_key:
    APP_KEYS[_default_app_key] = "TeamEventLock iOS"

# ------------------------
# Outbound: Meta CAPI
# ------------------------
META_TOKEN = os.getenv("META_TOKEN", "").strip()
META_PIXEL_ID = os.getenv("META_PIXEL_ID", "").strip()
META_API_VERSION = os.getenv("META_API_VERSION", "v20.0").strip()

# ------------------------
# Outbound: GA4 (optional)
# ------------------------
GA4_MEASUREMENT_ID = os.getenv("GA4_MEASUREMENT_ID", "").strip()
GA4_API_SECRET = os.getenv("GA4_API_SECRET", "").strip()

# ------------------------
# Build metadata (optional, for /healthz)
# ------------------------
GIT_SHA = os.getenv("GIT_SHA", "unknown")
BUILD_TIME = os.getenv("BUILD_TIME", "unknown")
