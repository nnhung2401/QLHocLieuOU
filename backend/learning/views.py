from django.db import DatabaseError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils.cache import patch_cache_control
from rest_framework import mixins
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import generics, parsers, permissions, renderers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotAuthenticated, PermissionDenied
from rest_framework.response import Response

from .material_files import cleanup
from .models import Level, Material, Subject, Topic, User
from .oauth import revoke_all
from .permissions import MaterialPermission, Owner
from .serializers import CatalogSerializer, MaterialSerializer, MaterialWriteSerializer
from .serializers import PasswordSerializer, ProfileSerializer, UserSerializer, discard_upload, remove_previous, upload_avatar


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
                previous = request.user.avatar
                for field, value in changes.items():
                    setattr(request.user, field, value)
                request.user.save(update_fields=changes.keys())
                if "avatar" in changes:
                    transaction.on_commit(lambda: remove_previous(previous), robust=True)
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


class CatalogViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = CatalogSerializer
    authentication_classes = [OAuth2Authentication]
    permission_classes = [MaterialPermission]
    renderer_classes = [renderers.JSONRenderer]
    required_alternate_scopes = {"GET": [["material.read"]]}
    http_method_names = ["get"]


class SubjectViewSet(CatalogViewSet):
    queryset = Subject.objects.filter(active=True).order_by("name")


class LevelViewSet(CatalogViewSet):
    queryset = Level.objects.filter(active=True).order_by("name")


class TopicViewSet(CatalogViewSet):
    def get_queryset(self):
        key = self.request.query_params.get("subject_id", "")
        if not key.isdecimal() or len(key) > 18 or not Subject.objects.filter(pk=key, active=True).exists():
            raise ValidationError({"subject_id": "Chọn môn học hợp lệ."})
        return Topic.objects.filter(subject_id=key, active=True).order_by("name")


class MaterialPagination(PageNumberPagination):
    page_size = 20


class MaterialViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [MaterialPermission]
    parser_classes = [parsers.MultiPartParser, parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination
    http_method_names = ["get", "post", "patch", "delete"]
    required_alternate_scopes = {
        "GET": [["material.read"]], "POST": [["material.write"]],
        "PATCH": [["material.write"]], "DELETE": [["material.write"]],
    }

    def get_serializer_class(self):
        if self.action in ("create", "partial_update"):
            return MaterialWriteSerializer
        return MaterialSerializer

    def get_queryset(self):
        user = self.request.user
        query = Material.objects.filter(active=True)
        if self.request.method != "GET":
            return query.select_for_update().filter(owner=user)
        allowed = Q(access="OPEN")
        if user.role == User.LECTURER:
            allowed |= Q(owner=user)
        query = query.filter(allowed).select_related("topic__subject", "level")
        if self.action == "list":
            if self.request.query_params.get("mine") == "1":
                query = query.filter(owner=user)
            if self.request.query_params.get("source") == "OU":
                query = query.filter(source="OU")
            else:
                query = query.filter(topic__isnull=False, level__isnull=False)
        return query.order_by("-id")

    def create(self, request):
        return self.write(request)

    def partial_update(self, request, pk=None):
        return self.write(request, self.get_object())

    def write(self, request, instance=None):
        serializer = self.get_serializer(instance, data=request.data, partial=instance is not None)
        serializer.is_valid(raise_exception=True)
        self.material = serializer.material
        self.material.save()
        data = MaterialSerializer(self.material, context={"request": request}).data
        return Response(data, status=200 if instance else 201)

    def destroy(self, request, pk=None):
        obj = self.get_object()
        obj.active = False
        obj.save(update_fields=["active", "updated_at"])
        return Response(status=204)

    def dispatch(self, request, *args, **kwargs):
        if request.method not in ("POST", "PATCH", "DELETE"):
            return super().dispatch(request, *args, **kwargs)
        try:
            with transaction.atomic():
                response = super().dispatch(request, *args, **kwargs)
                if response.status_code >= 400:
                    transaction.set_rollback(True)
                return response
        except Exception:
            cleanup(getattr(getattr(self, "material", None), "new_files", []))
            raise

    @action(detail=True, methods=["get"])
    def content(self, request, pk=None):
        obj = self.get_object()
        if obj.external_url:
            return Response({"url": obj.external_url, "kind": "source" if obj.source == "OU" else "link"})
        return self.download(obj.file)

    @action(detail=True, methods=["get"])
    def cover(self, request, pk=None):
        return self.download(self.get_object().cover)

    def download(self, file):
        if not file:
            raise Http404
        try:
            response = FileResponse(file.open("rb"), as_attachment=True,
                                    filename="hoc-lieu." + file.name.rsplit(".", 1)[-1])
        except FileNotFoundError:
            raise Http404
        patch_cache_control(response, private=True, no_store=True)
        return response
