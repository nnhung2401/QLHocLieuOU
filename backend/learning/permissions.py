from django.db import transaction
from django.utils import timezone
from oauth2_provider.contrib.rest_framework import TokenMatchesOASRequirements
from oauth2_provider.models import AccessToken, RefreshToken

from .models import LoginLink, User
from .oauth import is_web, lock_user, permitted, valid


class Owner(TokenMatchesOASRequirements):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        current = request.user
        if request.method != "GET":
            if not transaction.get_connection().in_atomic_block:
                return False
            current = lock_user(current.pk)
            request.user = current
        access = AccessToken.objects.select_related('application').filter(
            pk=request.auth.pk, user=current, expires__gt=timezone.now()).first()
        if not access or not permitted(access.application):
            return False
        if request.query_params.get('id', str(current.pk)) != str(current.pk):
            return False
        roots = LoginLink.objects.filter(user=current, application=access.application)
        web = is_web(access.application)
        if web:
            root = roots.filter(links__access=access).first()
        else:
            refresh = RefreshToken.objects.filter(access_token=access, revoked=None, user=current, application=access.application).first()
            if not refresh or not refresh.token_family:
                return False
            root = roots.filter(links__family=refresh.token_family).first()
        return valid(root, current, web)


class DiscussionPermission(Owner):
    def has_permission(self, request, view):
        if "access_token" in request.query_params or not request.headers.get("Authorization", "").lower().startswith("bearer "):
            return False
        return super().has_permission(request, view) and request.user.role in (User.STUDENT, User.LECTURER)


class MaterialPermission(DiscussionPermission):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and (
            request.method == "GET" or request.user.role == User.LECTURER)

    def has_object_permission(self, request, view, obj):
        # GET lấy đúng đối tượng từ tập đã lọc theo cả ngữ cảnh lớp.
        return (request.method == "GET" or
                request.user.role == User.LECTURER and obj.owner_id == request.user.pk)


class ClassPermission(Owner):
    def has_permission(self, request, view):
        if "access_token" in request.query_params or not request.headers.get("Authorization", "").lower().startswith("bearer "):
            return False
        if not super().has_permission(request, view):
            return False
        if view.action == "enroll":
            return request.user.role == User.STUDENT
        return request.method == "GET" or request.user.role == User.LECTURER

    def has_object_permission(self, request, view, obj):
        return request.method == "GET" or view.action == "enroll" or obj.teacher_id == request.user.pk
