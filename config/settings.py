"""Django settings for CritiQ."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me-in-.env")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "appraisal.apps.AppraisalConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every page requires a signed-in user except the sign-in pages themselves.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "appraisal.context.app_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DJANGO_DB_PATH") or BASE_DIR / "db.sqlite3",
        # Background analysis threads write while the UI reads.
        "OPTIONS": {"timeout": 30, "transaction_mode": "IMMEDIATE"},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = os.environ.get("TIME_ZONE", "Africa/Cairo")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = Path(os.environ.get("DJANGO_MEDIA_ROOT") or BASE_DIR / "media")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
X_FRAME_OPTIONS = "SAMEORIGIN"  # the evidence viewer embeds the uploaded PDF
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "workspace"
LOGOUT_REDIRECT_URL = "login"
# Sign-in lasts 12 hours by default and ends when the browser is closed.
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_HOURS", "12")) * 3600
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
# Turn on when the application is served over HTTPS.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = env_bool("COOKIE_SECURE", False)

# Publication size limit in MB; 0 means no limit.
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "0"))
# Limits form fields only, not uploaded files.
DATA_UPLOAD_MAX_MEMORY_SIZE = 30 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# --- Critical appraisal configuration --------------------------------------
CASP_PDF_DIR = BASE_DIR / "data" / "casp_pdfs"
CASP_JSON_DIR = BASE_DIR / "data" / "casp_json"

# "ollama" runs a local model; "openai" and "claude" use a cloud API.
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "ollama").strip().lower()
if LLM_PROVIDER not in ("ollama", "openai", "claude"):
    raise RuntimeError("LLM_PROVIDER must be 'ollama', 'openai' or 'claude'.")
_OLLAMA = LLM_PROVIDER == "ollama"

APPRAISAL = {
    "PROVIDER": LLM_PROVIDER,
    # Model used by the appraisal agent.
    "MODEL": {"ollama": os.environ.get("OLLAMA_MODEL", "llama3.2"),
              "openai": os.environ.get("OPENAI_MODEL", "gpt-5.5"),
              "claude": os.environ.get("APPRAISAL_MODEL", "claude-opus-5-5")}[LLM_PROVIDER],
    # --- OpenAI ---
    "OPENAI_BASE_URL": os.environ.get("OPENAI_BASE_URL", ""),
    "OPENAI_TIMEOUT": int(os.environ.get("OPENAI_TIMEOUT", "900")),
    # --- Ollama ---
    "OLLAMA_URL": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
    # Context window in tokens. Ollama's own default is far too small for a paper;
    # a publication that does not fit is refused, never silently truncated.
    "OLLAMA_NUM_CTX": int(os.environ.get("OLLAMA_NUM_CTX", "16384")),
    "OLLAMA_NUM_PREDICT": int(os.environ.get("OLLAMA_NUM_PREDICT", "6000")),
    "OLLAMA_TIMEOUT": int(os.environ.get("OLLAMA_TIMEOUT", "3600")),
    "OLLAMA_KEEP_ALIVE": os.environ.get("OLLAMA_KEEP_ALIVE", "30m"),
    # --- Cloud models --- reasoning effort: low | medium | high | xhigh | max
    "EFFORT": os.environ.get("APPRAISAL_EFFORT", "high"),
    "DEEP_EFFORT": os.environ.get("APPRAISAL_DEEP_EFFORT", "xhigh"),
    # Cloud models: send the original PDF alongside the extracted text so tables
    # and figures are read visually. Evidence quotes are still verified against the text.
    "ATTACH_PDF": env_bool("APPRAISAL_ATTACH_PDF", True) and not _OLLAMA,
    "ATTACH_PDF_MAX_MB": 24,
    "ATTACH_PDF_MAX_PAGES": 300,
    # Claude only: "default" re-runs a request on a fallback model if the primary
    # model's safety classifier declines it; "off" disables this.
    "REFUSAL_FALLBACK": os.environ.get("APPRAISAL_REFUSAL_FALLBACK", "default"),
    # Below this classifier confidence the user must confirm the study design.
    "DESIGN_CONFIDENCE_THRESHOLD": float(os.environ.get("DESIGN_CONFIDENCE_THRESHOLD", "0.75")),
    # A local model answers one request at a time.
    "PARALLEL_CALLS": int(os.environ.get("APPRAISAL_PARALLEL_CALLS", "1" if _OLLAMA else "3")),
    # Dotted path of the callable that performs structured LLM calls.
    "LLM_BACKEND": os.environ.get("APPRAISAL_LLM_BACKEND", {
        "ollama": "appraisal.services.llm_ollama.call_json",
        "openai": "appraisal.services.llm_openai.call_json",
        "claude": "appraisal.services.llm.call_json"}[LLM_PROVIDER]),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"appraisal": {"handlers": ["console"], "level": "INFO"}},
}
