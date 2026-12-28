from django.db import DatabaseError, transaction
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import generics, parsers, permissions, renderers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotAuthenticated, PermissionDenied
from rest_framework.response import Response

from .models import User
from .oauth import revoke_all
from .permissions import Owner
from .serializers import PasswordSerializer, ProfileSerializer, UserSerializer, discard_upload, upload_avatar


class UserViewSet(viewsets.ViewSet, generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    parser_classes = [parsers.MultiPartParser, parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    http_method_names = ["get", "patch", "post", "options"]
    required_alternate_scopes = {
        "GET": [["profile.read"]],
        "PATCH": [["profile.edit"]],
        "POST": [["password.change"]],
    }

    def get_permissions(self):
        if self.action in ("create", "metadata"):
            return [permissions.AllowAny()]
        if self.action in ("current_user", "change_password"):
            header = self.request.headers.get("Authorization", "")
            if "access_token" in self.request.query_params or not header.lower().startswith("bearer "):
                raise NotAuthenticated()
            return [Owner()]
        self.http_method_not_allowed(self.request)

    def dispatch(self, request, *args, **kwargs):
        # Giữ khóa User từ lúc kiểm quyền đến khi đổi mật khẩu xong.
        if self.action_map.get(request.method.lower()) == "change_password":
            with transaction.atomic():
                return super().dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def check_permissions(self, request):
        if self.action == "current_user" and request.method == "PATCH":
            with transaction.atomic():
                return super().check_permissions(request)
        return super().check_permissions(request)

    @action(methods=["get", "patch"], detail=False, url_path="current-user",
            http_method_names=["get", "patch", "options"],
            authentication_classes=[OAuth2Authentication], serializer_class=ProfileSerializer)
    def current_user(self, request):
        if request.method == "GET":
            return Response(self.get_serializer(request.user).data)

        serializer = self.get_serializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data
        if "avatar" in changes:
            changes["avatar"] = upload_avatar(changes["avatar"])

        # Sau khi tải ảnh, kiểm lại Bearer và khóa đúng chủ trước khi ghi.
        try:
            with transaction.atomic():
                auth = request.successful_authenticator.authenticate(request)
                if not auth:
                    raise NotAuthenticated()
                user, token = auth
                if (user.pk != request.user.pk or token.pk != request.auth.pk
                        or token.application_id != request.auth.application_id):
                    raise PermissionDenied()
                role = request.user.role
                request.auth = token
                super().check_permissions(request)
                if request.user.role != role:
                    raise PermissionDenied()
                for field, value in changes.items():
                    setattr(request.user, field, value)
                request.user.save(update_fields=changes.keys())
        except (DatabaseError, APIException) as exc:
            if "avatar" in changes:
                discard_upload(changes["avatar"])
            if isinstance(exc, DatabaseError):
                raise APIException("Chưa thể lưu hồ sơ. Vui lòng thử lại.") from None
            raise
        return Response(status=204)

    @action(methods=["post"], detail=False, url_path="change-password",
            authentication_classes=[OAuth2Authentication], parser_classes=[parsers.JSONParser],
            serializer_class=PasswordSerializer)
    @transaction.atomic
    def change_password(self, request):
        # Hoàn tác cả hai bước trước khi DRF chuyển ngoại lệ thành phản hồi.
        user = request.user
        serializer = self.get_serializer(user, data=request.data)
        serializer.is_valid(raise_exception=True)
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])
        revoke_all(user)
        return Response(status=204)
