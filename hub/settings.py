"""Django settings for Python & Node Hub.

Most values can be overridden with HUB_ settings, read from the environment or from a `.env` file in the
project folder (see .env.example). A variable set in the environment wins over the same line in `.env`.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(path):
    """Read KEY=VALUE lines into os.environ (without overriding it). Blank lines and # comments are skipped;
    values may be wrapped in single or double quotes, and an `export ` prefix is allowed."""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


load_env_file(os.environ.get("HUB_ENV_FILE", BASE_DIR / ".env"))


def env(name, default=None):
    return os.environ.get(f"HUB_{name}", default)


def env_bool(name, default=False):
    val = env(name)
    if val is None:
        return default
    return val.lower() in ("1", "true", "yes", "on")


SECRET_KEY = env("SECRET_KEY", "dev-insecure-change-me-7c1f0e2b9a4d")
DEBUG = env_bool("DEBUG", True)
ALLOWED_HOSTS = [h.strip() for h in env("ALLOWED_HOSTS", "*").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in env("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# Public URL used to build absolute tarball links for npm (e.g. https://hub.example.com).
# When empty the request host is used.
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "").rstrip("/")
# Trust X-Forwarded-For when running behind a reverse proxy.
TRUST_X_FORWARDED_FOR = env_bool("TRUST_X_FORWARDED_FOR", False)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "accounts",
    "tokens",
    "audit",
    "registry",
    "forum",
    "console",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "core.middleware.SiteLanguageMiddleware",   # the language chosen at Admin -> Settings
    "core.middleware.ClientIPMiddleware",
    "core.middleware.IPBlockMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.SuspendedUserMiddleware",
    "core.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "hub.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site",
            ],
        },
    },
]

WSGI_APPLICATION = "hub.wsgi.application"

# MySQL 8.0.11+ (driver: mysqlclient). The database must use utf8mb4.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": env("DB_NAME", "pynodehub"),
        "USER": env("DB_USER", "pynodehub"),
        "PASSWORD": env("DB_PASSWORD", ""),
        "HOST": env("DB_HOST", "127.0.0.1"),
        "PORT": env("DB_PORT", "3306"),
        "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "charset": "utf8mb4",
            "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        },
        "TEST": {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"},
    }
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:home"
LOGOUT_REDIRECT_URL = "core:home"

# English and Russian. An administrator chooses the site's language at Admin -> Settings (SiteSettings.language);
# it applies to every visitor. Translations: locale/ru/LC_MESSAGES/django.po (manage.py makepo updates it; it is
# compiled at startup).
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("ru", "Русский")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = env("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Package files are stored here (FileSystemStorage).
MEDIA_ROOT = Path(env("STORAGE_DIR", str(BASE_DIR / "media")))
MEDIA_URL = "/media-not-served/"  # never served directly: downloads go through access checks

# Drop folder for server-side imports: copy package files (e.g. a hub-import bundle) here and import them
# from Admin -> Import packages or `manage.py import_packages` without uploading.
HUB_IMPORT_DIR = Path(env("IMPORT_DIR", str(BASE_DIR / "import")))

DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
# Without JavaScript, Admin -> Import packages sends every chosen file (and the import folder page every ticked
# item) in one request; Django's defaults (100 files, 1000 fields) are too low for that. The pages' scripts send
# large uploads in batches and the ticked items as one field, so these only matter as a fallback.
DATA_UPLOAD_MAX_NUMBER_FILES = int(env("UPLOAD_MAX_FILES", "1000"))
DATA_UPLOAD_MAX_NUMBER_FIELDS = int(env("UPLOAD_MAX_FIELDS", "10000"))
# npm publish sends the tarball base64-encoded in a JSON body.
NPM_MAX_PUBLISH_BYTES = int(env("NPM_MAX_PUBLISH_MB", "300")) * 1024 * 1024

# Imports from the server folder run in a background thread, and the job page shows their progress.
IMPORT_BACKGROUND = env_bool("IMPORT_BACKGROUND", True)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

MESSAGE_TAGS = {40: "error"}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
