"""Skill 控制台服务端配置。仅内网使用，未启用鉴权。"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# 生产请通过环境变量注入一个随机长字符串
SECRET_KEY = os.environ.get("SKILLCTRL_SECRET_KEY", "dev-only-intranet-secret-change-me")
DEBUG = os.environ.get("SKILLCTRL_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("SKILLCTRL_ALLOWED_HOSTS", "*").split(",")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATA_DIR = BASE_DIR / "data"
if not DATA_DIR.exists():
    DATA_DIR.mkdir(parents=True)

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "skillctrl.sqlite3",
        "OPTIONS": {"timeout": 20},
    }
}

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = os.environ.get("SKILLCTRL_TZ", "Asia/Shanghai")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# whitenoise 提供静态文件（DEBUG=0 下 runserver/gunicorn 均生效）
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------- Skill 控制台自定义配置 ----------
# 全局最大并发执行数（跨 Runner）
MAX_CONCURRENT_RUNS = int(os.environ.get("SKILLCTRL_MAX_CONCURRENT", "4"))
# 调度循环轮询间隔（秒）
SCHEDULER_TICK = float(os.environ.get("SKILLCTRL_TICK", "2"))
# Runner 心跳超时（秒），超过视为离线
RUNNER_HEARTBEAT_TIMEOUT = int(os.environ.get("SKILLCTRL_HEARTBEAT_TIMEOUT", "60"))
# 失败重试基础退避（秒），实际退避 = base * 2^retry
RETRY_BASE_DELAY = int(os.environ.get("SKILLCTRL_RETRY_BASE", "30"))
# 密钥存储：优先读环境变量，变量名由 ApiProfile.api_key_env 指定
