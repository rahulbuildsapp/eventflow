"""Local development settings: no Docker, Redis, Postgres or SMTP required.

Usage:
    python manage.py runserver --settings=rsvp.settings_local

It runs on SQLite, an in-process (locmem) cache, database-backed sessions,
console email and eager Celery. The bulk-data playground keeps its own
``rsvp.settings_bulk``; this module is only for normal day-to-day development.
"""

import os


def _load_dotenv(path: str) -> None:
    """Load ``.env`` before seeding defaults.

    python-decouple checks ``os.environ`` before the ``.env`` file, so values
    already present in the environment must win; we only fill in the gaps.
    """
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_load_dotenv(os.path.join(BASE_DIR, ".env"))

# rsvp.settings calls config() without defaults for these keys. Seed harmless
# development values so the project also starts with no .env at all.
_DEFAULTS = {
    "SECRET_KEY": "django-insecure-local-dev-only-change-me",
    "DEBUG": "True",
    "ALLOWED_HOSTS": "localhost 127.0.0.1",
    "STRIPE_SECRET_KEY": "sk_test_placeholder",
    "STRIPE_PUBLISHABLE_KEY": "pk_test_placeholder",
    "STRIPE_WEBHOOK_SECRET_KEY": "whsec_placeholder",
    "SITE_URL": "http://localhost:8000",
    "EMAIL_ACCOUNT": "dev@example.invalid",
    "EMAIL_PASSWORD": "dev-placeholder",
    "CORS_ORIGIN_WHITELIST": "http://localhost:8000 http://localhost:3000 http://localhost:5173",
    "CELERY_BROKER_URL": "memory://",
    "CELERY_RESULT_BACKEND": "cache+memory://",
    "REDIS_URL": "locmem://",
}
for _key, _value in _DEFAULTS.items():
    os.environ.setdefault(_key, _value)

from rsvp.settings import *  # noqa: E402,F401,F403

# --- Database ---------------------------------------------------------------
# Normal local dev uses SQLite. The test suite and bulk playground use their
# own settings modules because row-locking needs real PostgreSQL.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

# --- Services that would otherwise need Docker ------------------------------
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "eventflow-local",
    }
}
SESSION_ENGINE = "django.contrib.sessions.backends.db"

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

DEBUG = True
