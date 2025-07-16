import os

from .base import *
from corsheaders.defaults import default_headers  # type: ignore

CORS_ALLOW_HEADERS = (
    *default_headers,
    "SHERPA-API-KEY",
)
DEBUG = False

CORS_ALLOW_ALL_ORIGINS = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["SHERPA_DB_NAME"],
        "USER": os.environ["SHERPA_DB_USER"],
        "PASSWORD": os.environ["SHERPA_DB_PASSWORD"],
        "HOST": os.environ["SHERPA_DB_HOST"],
        "PORT": os.environ["SHERPA_DB_PORT"],
    },
}

ALLOWED_HOSTS = [
    "api.sherpa.chibuzor.dev",
]

CSRF_TRUSTED_ORIGINS = [
    "https://api.sherpa.chibuzor.dev",
]

STATIC_ROOT = "/var/www/api.sherpa.chibuzor.dev/static/"
MEDIA_ROOT = "/var/www/api.sherpa.chibuzor.dev/media/"
