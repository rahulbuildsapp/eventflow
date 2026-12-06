"""Test settings.

The test suite needs a real PostgreSQL database because the payment flow relies
on ``SELECT ... FOR UPDATE`` and concurrent transactions, which SQLite does not
support. Point these environment variables at any disposable Postgres instance
(the bundled ``bulk/pg.sh`` cluster works out of the box):

    POSTGRES_TEST_HOST=/abs/path/to/bulk/pgdata
    POSTGRES_TEST_PORT=55432
    POSTGRES_TEST_USER=rahul
    POSTGRES_TEST_DB=eventflow_bulk
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")

_DEFAULTS = {
    "SECRET_KEY": "django-insecure-test-only",
    "DEBUG": "False",
    "ALLOWED_HOSTS": "localhost 127.0.0.1 testserver",
    "STRIPE_SECRET_KEY": "sk_test_placeholder",
    "STRIPE_PUBLISHABLE_KEY": "pk_test_placeholder",
    "STRIPE_WEBHOOK_SECRET_KEY": "whsec_placeholder",
    "SITE_URL": "http://localhost:8000",
    "EMAIL_ACCOUNT": "test@example.invalid",
    "EMAIL_PASSWORD": "test-placeholder",
    "CORS_ORIGIN_WHITELIST": "http://localhost:8000",
    "CELERY_BROKER_URL": "memory://",
    "CELERY_RESULT_BACKEND": "cache+memory://",
    "REDIS_URL": "locmem://",
}
for _key, _value in _DEFAULTS.items():
    os.environ.setdefault(_key, _value)

from .settings import *  # noqa: E402,F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_TEST_DB", "eventflow_bulk"),
        "USER": os.environ.get("POSTGRES_TEST_USER", "rahul"),
        "PASSWORD": os.environ.get("POSTGRES_TEST_PASSWORD", ""),
        "HOST": os.environ.get(
            "POSTGRES_TEST_HOST", str(BASE_DIR / "bulk" / "pgdata")
        ),
        "PORT": os.environ.get("POSTGRES_TEST_PORT", "55432"),
        "TEST": {
            "NAME": os.environ.get("POSTGRES_TEST_NAME", "test_eventflow"),
        },
    }
}

# Keep tests fast and offline.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "eventflow-tests",
    }
}
SESSION_ENGINE = "django.contrib.sessions.backends.db"
