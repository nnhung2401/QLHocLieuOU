from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import oauth, views

router = DefaultRouter()
router.include_format_suffixes = False
router.register("users", views.UserViewSet)

urlpatterns = [
    path("", include(router.urls)),
    path("accounts/login/", oauth.sign_in, name="login"),
    path("accounts/logout/", oauth.sign_out, name="logout"),
    path("accounts/logout/confirm/", oauth.confirm_logout),
    path("o/authorize/", oauth.Authorize.as_view()),
    path("o/token/", oauth.token),
    path("o/revoke_token/", oauth.revoke),
]
