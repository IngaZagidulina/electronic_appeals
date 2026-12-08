from pathlib import Path
import os

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv


# ============================================================
# Base
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


# ============================================================
# Security
# ============================================================

def _env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {
        "true",
        "1",
        "yes",
        "on",
    }


def _env_list(name: str, default: str = "") -> list[str]:
    return [
        item.strip()
        for item in os.getenv(name, default).split(",")
        if item.strip()
    ]


# Режим отладки по умолчанию включён: технический пробник должен
# запускаться на любом компьютере без настройки. Для рабочего
# использования в .env указывается DEBUG=False.
DEBUG = _env_bool("DEBUG", "True")

# Секретный ключ берётся только из окружения. Встроенный ключ
# допускается исключительно в режиме отладки (пробный запуск); при
# DEBUG=False без SECRET_KEY приложение не запустится — так секрет
# рабочей установки никогда не оказывается в исходном коде.
SECRET_KEY = os.getenv("SECRET_KEY", "")

if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "django-insecure-local-probe-only"
    else:
        raise ImproperlyConfigured(
            "Задайте SECRET_KEY в .env: при DEBUG=False "
            "встроенный ключ не используется."
        )


ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    if host.strip()
]


# ============================================================
# Application definition
# ============================================================

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "appeals.apps.AppealsConfig",
]


# ============================================================
# Middleware
# ============================================================

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# ============================================================
# URLs
# ============================================================

ROOT_URLCONF = "appeals_project.urls"


# ============================================================
# Templates
# ============================================================

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            BASE_DIR / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
            ],
        },
    },
]


# ============================================================
# WSGI / ASGI
# ============================================================

WSGI_APPLICATION = "appeals_project.wsgi.application"
ASGI_APPLICATION = "appeals_project.asgi.application"


# ============================================================
# Database
# ============================================================

DB_ENGINE = os.getenv("DB_ENGINE", "sqlite").lower()


if DB_ENGINE == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "appeals_db"),
            "USER": os.getenv("DB_USER", "appeals_user"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "localhost"),
            "PORT": os.getenv("DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


# ============================================================
# Password validation
# ============================================================

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "UserAttributeSimilarityValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "MinimumLengthValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "CommonPasswordValidator"
        ),
    },
    {
        "NAME": (
            "django.contrib.auth.password_validation."
            "NumericPasswordValidator"
        ),
    },
]


# ============================================================
# Internationalization
# ============================================================

LANGUAGE_CODE = "ru"

LANGUAGES = [
    ("ru", "Русский"),
    ("en", "English"),
]

LOCALE_PATHS = [
    BASE_DIR / "locale",
]

TIME_ZONE = "Europe/Moscow"

USE_I18N = True
USE_TZ = True


# ============================================================
# Static files
# ============================================================

STATIC_URL = "/static/"

STATIC_ROOT = BASE_DIR / "staticfiles"


# ============================================================
# Media files
# ============================================================

MEDIA_URL = "/media/"

MEDIA_ROOT = BASE_DIR / "media"


# ============================================================
# Authentication
# ============================================================

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/appeals/"
LOGOUT_REDIRECT_URL = "/"


# ============================================================
# Email
# ============================================================

EMAIL_BACKEND_TYPE = os.getenv("EMAIL_BACKEND", "console").lower()

if EMAIL_BACKEND_TYPE == "smtp":
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"

    EMAIL_HOST = os.getenv("EMAIL_HOST", "")
    EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))

    EMAIL_USE_TLS = (
        os.getenv("EMAIL_USE_TLS", "True").lower()
        in {"true", "1", "yes", "on"}
    )

    EMAIL_USE_SSL = (
        os.getenv("EMAIL_USE_SSL", "False").lower()
        in {"true", "1", "yes", "on"}
    )

    EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
else:
    EMAIL_BACKEND = (
        "django.core.mail.backends.console.EmailBackend"
    )

# Без этой настройки Django не ограничивает время ожидания
# ответа от почтового сервера — при недоступном/неверно
# настроенном SMTP страница "зависает" на весь системный
# таймаут соединения (на Windows это может быть больше минуты).
# EMAIL_TIMEOUT ограничивает и подключение, и обмен данными,
# так что письмо либо уходит быстро, либо send_email_safe()
# быстро получает ошибку и страница отвечает пользователю.
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "10"))


DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL",
    "webmaster@localhost",
)

SERVER_EMAIL = os.getenv(
    "SERVER_EMAIL",
    DEFAULT_FROM_EMAIL,
)

# Подпись по умолчанию в конце письма-ответа заявителю. Сотрудник
# может изменить её прямо в "развёрнутом" окне ответа (ReplyForm.
# signature, appeals/forms.py) — это значение используется только
# как исходное содержимое поля и как запасной вариант, если поле
# оставили пустым.
#
# .env — обычный текстовый файл: если в нём написать перенос
# строки прямо внутри значения, python-dotenv прочитает только
# первую строку. Поэтому перенос строки в .env(.example) задаётся
# двумя символами "\n", а здесь мы сами заменяем их на настоящий
# перевод строки. Если переменная не задана в .env вообще —
# используется значение по умолчанию ниже, где перевод строки
# уже самый обычный (питоновский литерал).
DEFAULT_REPLY_SIGNATURE = os.getenv(
    "DEFAULT_REPLY_SIGNATURE",
    "С уважением,\nФакультет университета.",
).replace("\\n", "\n")


# ============================================================
# Upload settings
# ============================================================

MAX_UPLOAD_SIZE = int(
    os.getenv(
        "MAX_UPLOAD_SIZE",
        "5242880",
    )
)

ALLOWED_FILE_EXTENSIONS = [
    extension.strip().lower().lstrip(".")
    for extension in os.getenv(
        "ALLOWED_FILE_EXTENSIONS",
        "pdf,doc,docx,txt,jpg,jpeg,png",
    ).split(",")
    if extension.strip()
]


# ============================================================
# Правила обработки обращений (настраиваются без изменения кода)
# ============================================================

# Срок рассмотрения обращения, дней (ч. 1 ст. 12 59-ФЗ — 30 дней).
APPEAL_DUE_DAYS = int(os.getenv("APPEAL_DUE_DAYS", "30"))

# Признак повторного обращения (ч. 5 ст. 11 59-ФЗ): не меньше
# REPEATED_MIN_ANSWERED предыдущих обращений того же заявителя по
# тому же вопросу, на которые уже дан ответ, за REPEATED_WINDOW_DAYS
# дней. Сходство текстов — коэффициент SequenceMatcher (0..1).
REPEATED_WINDOW_DAYS = int(os.getenv("REPEATED_WINDOW_DAYS", "90"))
REPEATED_MIN_ANSWERED = int(os.getenv("REPEATED_MIN_ANSWERED", "2"))
REPEATED_TEXT_SIMILARITY = float(
    os.getenv("REPEATED_TEXT_SIMILARITY", "0.6")
)

# Дословный повтор текста от того же заявителя в течение этого
# количества часов отклоняется формой как случайная повторная отправка.
DUPLICATE_WINDOW_HOURS = int(os.getenv("DUPLICATE_WINDOW_HOURS", "24"))

# Дополнительные слова для словаря ненормативной лексики (через запятую).
PROFANITY_EXTRA_WORDS = _env_list("PROFANITY_EXTRA_WORDS")

# Ограничение частоты: не более APPEAL_RATE_LIMIT обращений (и проверок
# статуса) с одного IP-адреса за APPEAL_RATE_WINDOW_SECONDS секунд.
# 0 — ограничение отключено.
APPEAL_RATE_LIMIT = int(os.getenv("APPEAL_RATE_LIMIT", "5"))
APPEAL_RATE_WINDOW_SECONDS = int(
    os.getenv("APPEAL_RATE_WINDOW_SECONDS", "600")
)

# Учитывать заголовок X-Forwarded-For (только если приложение работает
# за собственным обратным прокси организации).
TRUST_X_FORWARDED_FOR = _env_bool("TRUST_X_FORWARDED_FOR", "False")

# Ссылка на политику обработки персональных данных организации
# (показывается рядом с отметкой о согласии в форме обращения).
PERSONAL_DATA_POLICY_URL = os.getenv("PERSONAL_DATA_POLICY_URL", "")


# ============================================================
# Default primary key
# ============================================================

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# ============================================================
# Security settings for production
# ============================================================

if not DEBUG:
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    SECURE_REFERRER_POLICY = "same-origin"

# При работе по HTTPS (рабочая установка) cookie сессии и CSRF
# передаются только по защищённому соединению.
USE_HTTPS = _env_bool("USE_HTTPS", "False")

if USE_HTTPS:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = _env_bool("SECURE_SSL_REDIRECT", "True")
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "3600"))
    SECURE_PROXY_SSL_HEADER = (
        ("HTTP_X_FORWARDED_PROTO", "https")
        if TRUST_X_FORWARDED_FOR
        else None
    )