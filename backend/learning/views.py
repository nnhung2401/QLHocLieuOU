from hashlib import sha256

from django.db import DatabaseError, transaction

from django.db.models import F, OuterRef, Prefetch, Q, Subquery
from django.http import Http404
from rest_framework import mixins
from rest_framework.pagination import PageNumberPagination
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import generics, parsers, permissions, renderers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotAuthenticated, PermissionDenied, ValidationError
from rest_framework.response import Response

from .material_files import cleanup, private_response
from .models import ClassMaterial, Enrollment, Level, Material, OnlineClass, Subject, Topic, User
from .oauth import revoke_all
from .permissions import ClassPermission, MaterialPermission, Owner
from .serializers import ClassSerializer, ClassWriteSerializer, RouteItemSerializer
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


class LibraryViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    lookup_value_regex = "[1-9][0-9]{0,17}"

    def dispatch(self, request, *args, **kwargs):
        if request.method not in ("POST", "PATCH", "PUT", "DELETE"):
            return super().dispatch(request, *args, **kwargs)
        try:
            with transaction.atomic():
                response = super().dispatch(request, *args, **kwargs)
                if response.status_code >= 400:
                    transaction.set_rollback(True)
                return response
        except Exception:
            cleanup(getattr(getattr(self, "saved_object", None), "new_files", []))
            raise

    def download(self, file):
        if not file:
            raise Http404
        try:
            return private_response(file, self.request.headers.get("Range"))
        except FileNotFoundError:
            raise Http404


def filters(params, names):
    if set(params) - set(names) or any(len(params.getlist(key)) != 1 for key in params):
        raise ValidationError("Bộ lọc không hợp lệ.")
    for key, value in params.items():
        if key.endswith("_id") or key == "page":
            if not value.isdecimal() or len(value) > 18 or int(value) < 1:
                raise ValidationError({key: "Mã hoặc số trang không hợp lệ."})
    if params.get("mine", "0") not in ("0", "1"):
        raise ValidationError({"mine": "Chỉ nhận 0 hoặc 1."})


class MaterialViewSet(LibraryViewSet):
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
        params = self.request.query_params
        listing = self.action == "list"
        filters(params, ["q", "subject_id", "topic_id", "level_id", "course_id", "source", "mine",
                         "page", "collection", "year_as_listed"] if listing else ["course_id"])
        links = ClassMaterial.objects.filter(active=True, course__active=True)
        if user.role == User.LECTURER:
            links = links.filter(course__teacher=user)
            personal = Q(owner=user)
        else:
            links = links.filter(course__enrollment__student=user, course__enrollment__status="ACTIVE")
            personal = Q(pk__isnull=True)
        if "course_id" in params:
            links = links.filter(course_id=params["course_id"])
            query = query.filter(pk__in=links.values("material_id"))
        else:
            allowed = Q(access="OPEN") | personal
            if listing:
                allowed |= Q(pk__in=links.values("material_id"))
            query = query.filter(allowed)
        if listing:
            if params.get("mine") == "1":
                query = query.filter(owner=user)
            if "source" in params:
                if params["source"] not in ("OU", "DEMO"):
                    raise ValidationError({"source": "Nguồn không hợp lệ."})
                query = query.filter(source=params["source"])
            else:
                query = query.filter(topic__isnull=False, level__isnull=False)
            term = " ".join(params.get("q", "").split())
            if term:
                query = query.filter(Q(title__icontains=term) | Q(source="OU") & (
                    Q(author__icontains=term) | Q(record_id__icontains=term) |
                    Q(subject_as_listed__icontains=term) | Q(description__icontains=term)))
            if "subject_id" in params:
                query = query.filter(topic__subject_id=params["subject_id"])
            for key in ["topic_id", "level_id", "collection", "year_as_listed"]:
                if key in params:
                    query = query.filter(**{key: params[key]})
        query = query.select_related("topic__subject", "level")
        if self.action in ("list", "retrieve"):
            query = query.prefetch_related(Prefetch("classmaterial_set", queryset=links.select_related("course"),
                                                    to_attr="visible_links"))
        return query.order_by("-id")

    def create(self, request):
        return self.write(request)

    def partial_update(self, request, pk=None):
        return self.write(request, self.get_object())

    def write(self, request, instance=None):
        serializer = self.get_serializer(instance, data=request.data, partial=instance is not None)
        serializer.is_valid(raise_exception=True)
        self.saved_object = serializer.material
        self.saved_object.save()
        data = MaterialSerializer(self.saved_object, context={"request": request}).data
        return Response(data, status=200 if instance else 201)

    def destroy(self, request, pk=None):
        obj = self.get_object()
        links = obj.classmaterial_set.filter(active=True)
        if links.exists():
            titles = links.filter(course__teacher=request.user).values_list("course__title", flat=True)
            return Response({"detail": "Hãy tháo học liệu khỏi các lộ trình trước khi gỡ.",
                             "classes": list(titles)}, status=409)
        obj.active = False
        obj.save(update_fields=["active", "updated_at"])
        return Response(status=204)

    @action(detail=True, methods=["get"])
    def content(self, request, pk=None):
        obj = self.get_object()
        if obj.external_url:
            return Response({"url": obj.external_url, "kind": "source" if obj.source == "OU" else "link"})
        return self.download(obj.file)

    @action(detail=True, methods=["get"])
    def cover(self, request, pk=None):
        return self.download(self.get_object().cover)


def route_version(course, links):
    state = [(link.material_id, link.position, link.required) for link in links if link.active]
    return '"' + sha256(str((course.pk, course.subject_id, str(course.fee), state)).encode()).hexdigest() + '"'


class ClassViewSet(LibraryViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [ClassPermission]
    parser_classes = [parsers.MultiPartParser, parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination
    http_method_names = ["get", "post", "patch", "put"]
    required_alternate_scopes = {
        "GET": [["class.read"]], "POST": [["class.write"]],
        "PATCH": [["class.write"]], "PUT": [["class.write"]],
    }

    def get_serializer_class(self):
        if self.action in ("create", "partial_update"):
            return ClassWriteSerializer
        return ClassSerializer

    def get_queryset(self):
        user = self.request.user
        query = OnlineClass.objects.all()
        if self.request.method != "GET":
            query = query.select_for_update()
            if self.action == "enroll":
                return query.filter(active=True)
            return query.filter(teacher=user)
        params = self.request.query_params
        filters(params, ["mine", "page"] if self.action == "list" else [])
        query = query.select_related("subject", "teacher")
        if user.role == User.LECTURER:
            query = query.filter(teacher=user)
        else:
            enrolled = Enrollment.objects.filter(course_id=OuterRef("pk"), student=user)
            query = query.filter(active=True).annotate(status=Subquery(enrolled.values("status")))
            if params.get("mine") == "1":
                query = query.filter(status__isnull=False)
        return query.order_by("-id")

    def create(self, request):
        return self.write(request)

    def partial_update(self, request, pk=None):
        return self.write(request, self.get_object())

    def write(self, request, instance=None):
        serializer = self.get_serializer(instance, data=request.data, partial=instance is not None)
        serializer.is_valid(raise_exception=True)
        self.saved_object = serializer.course
        self.saved_object.save()
        return Response(ClassSerializer(self.saved_object, context={"request": request}).data,
                        status=200 if instance else 201)

    @action(detail=True, methods=["get"])
    def cover(self, request, pk=None):
        return self.download(self.get_object().cover)

    def retrieve(self, request, pk=None):
        course = self.get_object()
        data = self.get_serializer(course).data
        response = Response(data)
        if data["editable"] or data["status"] == "ACTIVE":
            links = list(course.classmaterial_set.filter(active=True).select_related("material").order_by("position"))
            data["materials"] = [{"material_id": row.material_id, "title": row.material.title,
                                  "required": row.required, "source": row.material.source}
                                 for row in links if row.material.active]
            if data["editable"]:
                response["ETag"] = route_version(course, links)
        return response

    @action(detail=True, methods=["post"], required_alternate_scopes={"POST": [["class.enroll"]]})
    def enroll(self, request, pk=None):
        course = self.get_object()
        if request.data or request.query_params:
            raise ValidationError("Không gửi tài khoản, học phí hoặc trạng thái khi ghi danh.")
        row, created = Enrollment.objects.get_or_create(
            course=course, student=request.user, defaults={"status": "PENDING" if course.fee else "ACTIVE"})
        return Response({"id": row.pk, "status": row.status, "fee": str(course.fee)}, status=201 if created else 200)

    @action(detail=True, methods=["put"], parser_classes=[parsers.JSONParser])
    def materials(self, request, pk=None):
        course = self.get_object()
        before = request.headers.get("If-Match")
        if not before:
            return Response({"detail": "Cần tải lộ trình trước khi lưu."}, status=428)
        links = list(course.classmaterial_set.select_for_update().order_by("position"))
        if before != route_version(course, links):
            return Response({"detail": "Lộ trình đã thay đổi. Hãy tải lại trước khi sửa."}, status=412)
        serializer = RouteItemSerializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        items = serializer.validated_data
        ids = [item["material_id"] for item in items]
        if len(set(ids)) != len(ids):
            raise ValidationError("Học liệu bị trùng.")
        current = {row.material_id: row for row in links}
        selected = Material.objects.select_for_update().filter(pk__in=set(ids) | set(current)).order_by("pk")
        materials = {obj.pk: obj for obj in selected}
        valid_topics = set(Topic.objects.filter(subject=course.subject, active=True).values_list("pk", flat=True))
        restricted = []
        for item in items:
            obj = materials.get(item["material_id"])
            if (not obj or not obj.active or obj.topic_id not in valid_topics or not obj.level_id
                    or obj.source == "OU" and item["required"]):
                raise ValidationError("Học liệu không hợp lệ, khác môn hoặc bản thư mục được đặt bắt buộc.")
            if obj.access == "CLASS":
                if obj.owner_id != request.user.pk or not obj.file:
                    raise PermissionDenied()
                restricted.append(obj.pk)
        others = ClassMaterial.objects.filter(material_id__in=restricted, active=True).exclude(course=course)
        if not course.fee:
            others = others.filter(course__fee__gt=0)
        if others.exists():
            raise ValidationError("Tài liệu hạn chế của lớp có phí chỉ được gắn một lớp.")
        # Dời cả dãy ra ngoài vùng đích trước khi đổi chỗ hai mục.
        offset = max([row.position for row in links] + [0]) + len(items) + len(links)
        course.classmaterial_set.update(position=F("position") + offset)
        ordered = []
        for index, item in enumerate(items, 1):
            key = item["material_id"]
            link = current.pop(key, None) or ClassMaterial(course=course, material_id=key)
            link.position = index
            link.active = True
            link.required = item["required"]
            link.save()
            ordered.append(link)
        for index, link in enumerate(current.values(), len(items) + 1):
            link.active = False
            link.position = index
            link.save(update_fields=["position", "active"])
        response = Response(items)
        response["ETag"] = route_version(course, ordered)
        return response
