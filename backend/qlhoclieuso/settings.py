import os

import pymysql
from django.core.exceptions import ImproperlyConfigured

pymysql.install_as_MySQLdb()


def required_env(name):
    value = os.environ.get(name)
    if not value or not value.strip():
        raise ImproperlyConfigured(f"Thiếu biến môi trường {name}")
    return value


SECRET_KEY = required_env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
public_host = os.getenv("PUBLIC_HOST")
if public_host:
    if "*" in public_host or public_host.startswith("."):
        raise ImproperlyConfigured("Tên miền không hợp lệ.")
    ALLOWED_HOSTS = [public_host]
    CSRF_TRUSTED_ORIGINS = ["https://" + public_host]
    SECURE_SSL_REDIRECT = True
    # Chỉ bật sau proxy tin cậy có ghi đè header này.
    if os.getenv("TRUST_HTTPS_PROXY") == "1":
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "oauth2_provider",
    "learning",
]

AUTH_USER_MODEL = "learning.User"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "qlhoclieuso.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(os.path.dirname(__file__), "..", "learning", "templates")],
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

WSGI_APPLICATION = "qlhoclieuso.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": required_env("DB_NAME"),
        "USER": required_env("DB_USER"),
        "PASSWORD": required_env("DB_PASSWORD"),
        "HOST": required_env("DB_HOST"),
        "PORT": required_env("DB_PORT"),
        "OPTIONS": {
            "charset": "utf8mb4",
            "ssl_ca": required_env("DB_SSL_CA"),
            "ssl_verify_cert": True,
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "learning.validators.PasswordPolicy"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "vi"
TIME_ZONE = "Asia/Ho_Chi_Minh"
USE_I18N = True
USE_TZ = True
PRIVATE_ROOT = os.getenv("PRIVATE_ROOT", os.path.expanduser("~/qlhs-private"))
STATIC_URL = "/static/"
STATIC_ROOT = os.getenv("STATIC_ROOT")


SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
OAUTH_CLIENTS = {
    "web": (os.getenv("OAUTH_WEB_CLIENT_ID"), os.getenv("OAUTH_WEB_REDIRECT_URI")),
    "android": (os.getenv("OAUTH_ANDROID_CLIENT_ID"), os.getenv("OAUTH_ANDROID_REDIRECT_URI")),
}

OAUTH2_PROVIDER_APPLICATION_MODEL = "oauth2_provider.Application"
OAUTH2_PROVIDER_GRANT_MODEL = "oauth2_provider.Grant"
OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL = "oauth2_provider.AccessToken"
OAUTH2_PROVIDER = {
    "PKCE_REQUIRED": True,
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "ALLOWED_REDIRECT_URI_SCHEMES": ["https"] if public_host else ["http", "https"],
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": bool(public_host),
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "ACCESS_TOKEN_EXPIRE_SECONDS": 1800,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 603000,  # Tính từ hạn access, tổng cộng 7 ngày.
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "REFRESH_TOKEN_GRACE_PERIOD_SECONDS": 0,
    "SCOPES": {
        "plan.read": "Xem lộ trình học tập hiện hành",
        "plan.sync": "Đồng bộ tiến độ lộ trình và thông báo",
        "notification.read": "Xem danh sách thông báo tiến độ",
        "notification.write": "Đánh dấu đã đọc thông báo",
        "payment.read": "Xem thanh toán của mình",
        "payment.write": "Khởi tạo thanh toán học phí",
        "study.read": "Xem quá trình học của mình",
        "study.write": "Ghi nhận phiên học và xác nhận hoàn thành",
        "progress.read": "Theo dõi tiến độ lớp phụ trách",
        "feedback.write": "Nhận xét sinh viên trong lớp phụ trách",
        "quiz.read": "Xem đề kiểm tra phụ trách",
        "quiz.write": "Quản lý đề kiểm tra phụ trách",
        "quiz.attempt": "Làm bài và xem kết quả của mình",
        "discussion.read": "Đọc trao đổi và ghi chú được phép",
        "discussion.write": "Viết và quản lý trao đổi của mình",
        "class.read": "Xem lớp học",
        "class.write": "Quản lý lớp và lộ trình của tôi",
        "class.enroll": "Ghi danh lớp học",
        "material.read": "Xem học liệu",
        "material.write": "Tạo, sửa và gỡ học liệu của tôi",
        "profile.read": "Xem thông tin cá nhân",
        "profile.edit": "Sửa thông tin cá nhân",
        "password.change": "Đổi mật khẩu",
    },
    "DEFAULT_SCOPES": ["profile.read"],
}

VNPAY_PAYMENT_URL = os.getenv("EXPO_PUBLIC_VNPAY_PAYMENT_URL", "")
VNPAY_TMN_CODE = os.getenv("VNPAY_TMN_CODE", "")
VNPAY_HASH_SECRET = os.getenv("VNPAY_HASH_SECRET", "")
VNPAY_RETURN_URL = os.getenv("VNPAY_RETURN_URL", "")
