from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256

from django.core.signing import TimestampSigner
from django.db import DatabaseError, transaction

from django.db.models import prefetch_related_objects, F, OuterRef, Prefetch, Q, Subquery
from django.utils import timezone
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import mixins
from rest_framework.pagination import PageNumberPagination
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import generics, parsers, permissions, renderers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, NotAuthenticated, PermissionDenied, ValidationError
from rest_framework.response import Response

from .material_files import cleanup, private_response
from .models import Quiz, QuizAnswer, QuizAttempt
from .serializers import AttemptSerializer, QuizSerializer, ResultSerializer
from .models import Conversation, ForumPost, MaterialPost, Message
from .models import ClassMaterial, Enrollment, Level, Material, OnlineClass, Subject, Topic, User
from .oauth import revoke_all
from .permissions import DiscussionPermission, ClassPermission, MaterialPermission, Owner
from .serializers import ConversationSerializer, ForumSerializer, MessageSerializer, PostSerializer
from .serializers import ClassSerializer, ClassWriteSerializer, RouteItemSerializer
from .serializers import CatalogSerializer, MaterialSerializer, MaterialWriteSerializer
from .serializers import common, PasswordSerializer, ProfileSerializer, UserSerializer, discard_upload, remove_previous, upload_avatar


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

    def finalize_response(self, request, response, *args, **kwargs):
        if request.method == "POST" and response.status_code in (201, 204):
            password = request.data.get("new_password") or request.data["password"]
            if password.lower().strip() in common.passwords:
                response["X-Password-Warning"] = "common"
        return super().finalize_response(request, response, *args, **kwargs)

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


class AtomicViewSet(viewsets.GenericViewSet):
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


class LibraryViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, AtomicViewSet):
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
        response = self.download(obj.file)
        if (request.user.role == User.STUDENT and "study.write" in request.auth.scope.split()
                and response.status_code in (200, 206)):
            course = request.query_params.get("course_id") or 0
            response["X-Study-Proof"] = TimestampSigner(salt="learning.content").sign(
                f"{request.user.pk}:{obj.pk}:{course}:{obj.updated_at.timestamp()}")
        return response

    @action(detail=True, methods=["get"])
    def cover(self, request, pk=None):
        return self.download(self.get_object().cover)

    @action(detail=True, methods=["get"])
    def related(self, request, pk=None):
        if request.user.role != User.STUDENT:
            raise PermissionDenied()
        source = self.get_object()
        if not source.topic_id or not source.topic.active or not source.topic.subject.active:
            response = Response([])
            response["Cache-Control"] = "private, no-store"
            return response
        allowed_links = ClassMaterial.objects.filter(
            active=True,
            course__active=True,
            course__enrollment__student=request.user,
            course__enrollment__status="ACTIVE",
        )
        candidates = (
            Material.objects.filter(
                active=True,
                topic__isnull=False,
                topic__active=True,
                topic__subject__active=True,
            )
            .exclude(pk=source.pk)
            .filter(Q(access="OPEN") | Q(pk__in=allowed_links.values("material_id")))
        )
        # Nhóm 1: cùng chủ đề, ID giảm dần, tối đa 5.
        group1 = list(
            candidates.filter(topic_id=source.topic_id)
            .select_related("topic__subject", "level")
            .distinct()
            .order_by("-id")[:5]
        )
        # Nhóm 2: nếu chưa đủ 5, bù cùng môn khác chủ đề, ID giảm dần.
        remaining = 5 - len(group1)
        group2 = []
        if remaining > 0:
            picked_ids = [m.pk for m in group1]
            group2 = list(
                candidates.filter(topic__subject_id=source.topic.subject_id)
                .exclude(topic_id=source.topic_id)
                .exclude(pk__in=picked_ids)
                .select_related("topic__subject", "level")
                .distinct()
                .order_by("-id")[:remaining]
            )
        items = group1 + group2
        if items:
            prefetch_related_objects(
                items,
                Prefetch("classmaterial_set", queryset=allowed_links.select_related("course"), to_attr="visible_links"),
            )
        response = Response(MaterialSerializer(items, many=True, context={"request": request}).data)
        response["Cache-Control"] = "private, no-store"
        return response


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
        if data["status"] and request.user.role == User.STUDENT:
            entry = course.enrollment_set.get(student=request.user)
            data["enrollment_id"] = entry.pk
            if course.fee:
                from .payments import configured
                data["payment_available"] = bool(configured())
            if "payment.read" in request.auth.scope.split():
                data["payment_id"] = entry.payment_set.order_by("-id").values_list("id", flat=True).first()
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


class DiscussionViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination
    required_alternate_scopes = {
        "GET": [["discussion.read"]], "POST": [["discussion.write"]],
        "PATCH": [["discussion.write"]], "DELETE": [["discussion.write"]]
    }

    def page(self, rows, serializer, parent=None):
        context = self.get_serializer_context()
        data = serializer(self.paginate_queryset(rows), many=True, context=context)
        response = self.get_paginated_response(data.data)
        if parent:
            response.data["parent"] = serializer(parent, context=context).data
        return response

    def result(self, serializer, obj, status=201):
        return Response(serializer(obj, context=self.get_serializer_context()).data, status=status)

    def body(self, *names):
        data = self.request.data
        if not isinstance(data, dict) or not data or set(data) - set(names):
            raise ValidationError("Thiếu hoặc thừa trường.")
        for key, value in data.items():
            if key.endswith("_id"):
                if type(value) is not int or not 0 < value < 10**18:
                    raise ValidationError("Mã không hợp lệ.")
            elif key != "enrollment_ids" and (not isinstance(value, str) or not value.strip()):
                raise ValidationError("Nội dung phải là văn bản không trống.")
        return data

    def course(self, pk):
        query = OnlineClass.objects.filter(active=True)
        if self.request.method != "GET":
            query = query.select_for_update()
        user = self.request.user
        if user.role == User.LECTURER:
            query = query.filter(teacher=user)
        else:
            query = query.filter(enrollment__student=user, enrollment__status="ACTIVE")
        return get_object_or_404(query, pk=pk)

    @action(detail=False, methods=["get", "post"], url_path="classes/(?P<pk>[1-9][0-9]{0,17})/conversations")
    def conversations(self, request, pk):
        course = self.course(pk)
        students = Enrollment.objects.filter(course=course, status="ACTIVE", student__is_active=True,
                                             student__role=User.STUDENT).select_related("student")
        rooms = Conversation.objects.filter(course=course, active=True, members=request.user)
        if request.method == "GET":
            filters(request.query_params, ["members", "page"])
            if "members" in request.query_params:
                if request.user != course.teacher or request.query_params["members"] != "1":
                    raise PermissionDenied()
                return self.get_paginated_response([
                    {"id": e.pk, "name": e.student.get_full_name() or e.student.username}
                    for e in self.paginate_queryset(students.order_by("id"))])
            return self.page(rooms.prefetch_related("members").order_by("-id"), ConversationSerializer)

        teacher = course.teacher
        if not teacher.is_active or teacher.role != User.LECTURER:
            raise PermissionDenied()
        if isinstance(request.data, dict) and request.data.get("kind") == "DIRECT":
            if request.user == teacher:
                data = self.body("kind", "enrollment_id")
                student = get_object_or_404(students, pk=data.get("enrollment_id")).student
            else:
                self.body("kind")
                student = request.user
            room = rooms.filter(kind="DIRECT").filter(members=student if request.user == teacher else teacher).first()
            if room:
                return self.result(ConversationSerializer, room, 200)
            room = Conversation.objects.create(course=course, kind="DIRECT")
            room.members.add(teacher, student)
        else:
            if request.user != teacher:
                raise PermissionDenied()
            data = self.body("kind", "title", "enrollment_ids")
            ids = data.get("enrollment_ids")
            title = data.get("title", "").strip()
            if data.get("kind") != "GROUP" or not title or len(title) > 150 or not isinstance(ids, list) or not ids:
                raise ValidationError("Nhập tên nhóm và chọn sinh viên.")
            if any(type(i) is not int or not 0 < i < 10**18 for i in ids):
                raise ValidationError("Mã ghi danh không hợp lệ.")
            members = list(students.filter(pk__in=ids).values_list("student_id", flat=True))
            if len(members) != len(ids) or course.conversation_set.filter(title=title, kind="GROUP").exists():
                raise ValidationError("Kiểm tra tên nhóm và thành viên.")
            room = Conversation.objects.create(course=course, title=title, kind="GROUP")
            room.members.add(teacher, *members)
        return self.result(ConversationSerializer, room)

    def room(self, pk):
        room = get_object_or_404(Conversation, members=self.request.user, pk=pk, active=True)
        self.course(room.course_id)
        if self.request.method != "GET":
            return get_object_or_404(Conversation.objects.select_for_update(), pk=pk, active=True)
        return room

    @action(detail=False, methods=["get", "post"], url_path="conversations/(?P<pk>[1-9][0-9]{0,17})/messages")
    def messages(self, request, pk):
        room = self.room(pk)
        if request.method == "GET":
            params = request.query_params
            filters(params, ["after_id", "before_id", "page"])
            rows = room.message_set.select_related("sender")
            if "after_id" in params:
                if "before_id" in params:
                    raise ValidationError("Chỉ nhận một hướng tải.")
                rows = rows.filter(id__gt=params["after_id"]).order_by("id")
            else:
                if "before_id" in params:
                    rows = rows.filter(id__lt=params["before_id"])
                rows = rows.order_by("-id")
            return self.page(rows, MessageSerializer)
        serializer = MessageSerializer(data=self.body("content", "send_ref"))
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        message, created = Message.objects.get_or_create(room=room, sender=request.user, send_ref=data["send_ref"],
                                                         defaults={"content": data["content"]})
        if message.content != data["content"] or not message.active:
            return Response({"detail": "Mã gửi đã được sử dụng."}, status=409)
        return self.result(MessageSerializer, message, 201 if created else 200)

    @action(detail=False, methods=["delete"], url_path="messages/(?P<pk>[1-9][0-9]{0,17})")
    def remove_message(self, request, pk):
        row = get_object_or_404(Message, pk=pk, sender=request.user, active=True)
        self.room(row.room_id)
        row.active = False
        row.save(update_fields=["active"])
        return Response(status=204)

    @action(detail=False, methods=["get", "post"], url_path="classes/(?P<pk>[1-9][0-9]{0,17})/forum")
    def forum(self, request, pk):
        course = self.course(pk)
        rows = ForumPost.objects.filter(course=course)
        if request.method == "GET":
            filters(request.query_params, ["parent_id", "page"])
            parent = request.query_params.get("parent_id")
            if parent:
                parent = get_object_or_404(rows, pk=parent, parent=None)
            return self.page(rows.filter(parent=parent).select_related("author").order_by("-id"), ForumSerializer, parent)
        data = self.body("parent_id", "content", "title")
        parent = None
        if "parent_id" in data:
            parent = get_object_or_404(rows.select_for_update(), pk=data["parent_id"], active=True, parent=None)
            if "title" in data:
                raise ValidationError("Phản hồi không có tiêu đề.")
        elif "title" not in data:
            raise ValidationError("Nhập tiêu đề.")
        serializer = ForumSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save(course=course, author=request.user, parent=parent)
        return self.result(ForumSerializer, obj)

    @action(detail=False, methods=["patch", "delete"], url_path="forum/(?P<pk>[1-9][0-9]{0,17})")
    def edit_forum(self, request, pk):
        row = get_object_or_404(ForumPost, pk=pk, author=request.user, active=True)
        self.course(row.course_id)
        row = get_object_or_404(ForumPost.objects.select_for_update(), pk=pk, active=True)
        if request.method == "DELETE":
            row.active = False
            row.save(update_fields=["active"])
            return Response(status=204)
        data = self.body("content") if row.parent_id else self.body("content", "title")
        serializer = ForumSerializer(row, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        return self.result(ForumSerializer, serializer.save(), 200)

    def material(self, pk, course_id):
        rows = Material.objects.filter(active=True)
        if course_id:
            course = self.course(course_id)
            links = ClassMaterial.objects.filter(course=course, active=True)
            rows = rows.filter(pk__in=links.values("material_id"))
        else:
            rows = rows.filter(access="OPEN")
        if self.request.method != "GET":
            rows = rows.select_for_update()
        return get_object_or_404(rows, pk=pk)

    def check_anchor(self, material, anchor):
        if material.type == "VIDEO":
            valid = anchor.isdecimal() and len(anchor) <= 9
        elif material.external_url:
            valid = bool(anchor.strip())
        else:
            valid = anchor.isdecimal() and len(anchor) <= 9 and int(anchor) > 0
        if not valid:
            raise ValidationError("Kiểm tra trang từ 1, giây từ 0 hoặc nhãn mục của liên kết.")

    @action(detail=False, methods=["get", "post"], url_path="materials/(?P<pk>[1-9][0-9]{0,17})/posts")
    def posts(self, request, pk):
        if request.method == "GET":
            params = request.query_params
            filters(params, ["course_id", "parent_id", "kind", "page"])
            course_id = params.get("course_id")
            material = self.material(pk, course_id)
            rows = MaterialPost.objects.filter(material=material, course_id=course_id)
            rows = rows.filter(Q(author=request.user) | Q(visibility="CLASS" if course_id else "MATERIAL"))
            parent = None
            if "parent_id" in params:
                parent = get_object_or_404(rows, pk=params["parent_id"], kind="QUESTION")
                rows = rows.filter(parent=parent)
            else:
                kind = params.get("kind", "COMMENT")
                if kind not in ("NOTE", "QUESTION", "COMMENT"):
                    raise ValidationError("Loại bài không hợp lệ.")
                rows = rows.filter(kind=kind, parent=None)
                if kind != "QUESTION":
                    rows = rows.filter(active=True)
            return self.page(rows.select_related("author").order_by("-id"), PostSerializer, parent)

        data = self.body("kind", "content", "course_id", "anchor", "parent_id", "visibility")
        course_id = data.get("course_id")
        material = self.material(pk, course_id)
        serializer = PostSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        kind = data.get("kind")
        parent = None
        visibility = "CLASS" if course_id else "MATERIAL"
        anchor = data.get("anchor", "").strip()
        if kind == "ANSWER":
            if request.user.role != User.LECTURER or not course_id and material.owner_id != request.user.pk:
                raise PermissionDenied()
            parent = get_object_or_404(MaterialPost.objects.select_for_update(), pk=data.get("parent_id"),
                                       material=material, course_id=course_id, kind="QUESTION", active=True)
            if "anchor" in data:
                raise ValidationError("Câu trả lời dùng mốc câu hỏi.")
            anchor = parent.anchor
        elif "parent_id" in data:
            raise ValidationError("Chỉ câu trả lời có bài cha.")
        elif kind in ("NOTE", "QUESTION"):
            if request.user.role != User.STUDENT:
                raise PermissionDenied()
            self.check_anchor(material, anchor)
            if kind == "NOTE":
                visibility = "PRIVATE"
        elif anchor:
            self.check_anchor(material, anchor)
        if data.get("visibility", visibility) != visibility:
            raise ValidationError("Phạm vi không phù hợp.")
        obj = serializer.save(author=request.user, material=material, course_id=course_id, parent=parent,
                              anchor=anchor, visibility=visibility)
        return self.result(PostSerializer, obj)

    @action(detail=False, methods=["patch", "delete"], url_path="posts/(?P<pk>[1-9][0-9]{0,17})")
    def edit_post(self, request, pk):
        row = get_object_or_404(MaterialPost, pk=pk, author=request.user, active=True)
        data = {} if request.method == "DELETE" else self.body("content", "anchor", "visibility", "course_id")
        if "course_id" in data:
            self.material(row.material_id, None)
        course_id = data.get("course_id", row.course_id)
        if "course_id" in data and (row.course_id or row.kind != "NOTE" or data.get("visibility") != "CLASS"):
            raise ValidationError("Không được chuyển lớp.")
        material = self.material(row.material_id, course_id)
        row = get_object_or_404(MaterialPost.objects.select_for_update(), pk=pk, active=True,
                                author=request.user, course_id=row.course_id)
        if request.method == "DELETE":
            row.active = False
            row.save(update_fields=["active"])
            return Response(status=204)
        if "visibility" in data and (row.kind != "NOTE" or data["visibility"] not in ("PRIVATE", "CLASS")
                                     or not course_id):
            raise ValidationError("Chỉ chia sẻ ghi chú trong lớp hợp lệ.")
        if "anchor" in data:
            if row.kind == "ANSWER" or row.kind == "QUESTION" and row.materialpost_set.exists():
                raise ValidationError("Không đổi mốc đã có trả lời.")
            self.check_anchor(material, data["anchor"].strip())
        serializer = PostSerializer(row, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        return self.result(PostSerializer, serializer.save(course_id=course_id), 200)


class QuizViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination

    def get_permissions(self):
        method = self.request.method
        if self.action in ("start", "attempt", "draft", "submit") or (
                self.action == "quizzes" and method == "GET" and
                getattr(self.request.user, "role", None) == User.STUDENT):
            scope = "quiz.attempt"
        else:
            scope = "quiz.read" if method == "GET" else "quiz.write"
        self.required_alternate_scopes = {method: [[scope]]}
        return super().get_permissions()

    def course(self, pk):
        user = self.request.user
        rows = OnlineClass.objects.filter(active=True)
        if self.request.method != "GET":
            rows = rows.select_for_update()
        if user.role == User.LECTURER:
            return get_object_or_404(rows, pk=pk, teacher=user)
        return get_object_or_404(rows, pk=pk, enrollment__student=user, enrollment__status="ACTIVE")

    @action(detail=False, methods=["get", "post"], url_path="classes/(?P<pk>[1-9][0-9]{0,17})/quizzes")
    def quizzes(self, request, pk):
        course = self.course(pk)
        teacher = request.user.role == User.LECTURER
        if request.method == "POST":
            if not teacher:
                raise PermissionDenied()
            return self.save_quiz(course)
        rows = Quiz.objects.filter(course=course)
        if not teacher:
            rows = rows.filter(Q(active=True) | Q(attempts__enrollment__student=request.user)).distinct()
        page = self.paginate_queryset(rows.order_by("-id"))
        attempts = QuizAttempt.objects.filter(quiz__in=page)
        if teacher:
            current = set(attempts.values_list("quiz_id", flat=True).distinct())
        else:
            current = {a.quiz_id: a for a in attempts.filter(enrollment__student=request.user)}
        result = []
        for quiz in page:
            item = dict(id=quiz.pk, title=quiz.title, description=quiz.description, active=quiz.active)
            if teacher:
                item["locked"] = quiz.pk in current
            elif quiz.pk in current:
                item.update(attempt_id=current[quiz.pk].pk, submitted=bool(current[quiz.pk].submitted_at))
            result.append(item)
        response = self.get_paginated_response(result)
        response["Cache-Control"] = "private, no-store"
        return response

    def save_quiz(self, course, quiz=None):
        patch = self.request.method == "PATCH"
        data = self.request.data
        allowed = {"title", "description", "active"} if patch else {"title", "description", "questions"}
        if not isinstance(data, dict) or not data or set(data) - allowed:
            raise ValidationError("Kiểm tra các trường của đề.")
        locked = quiz is not None and quiz.attempts.exists()
        if locked and (not patch or set(data) != {"active"} or data["active"] is not False):
            return Response({"detail": "Đã có lượt làm. Chỉ được ngừng đề."}, status=409)
        if "active" in data:
            if type(data["active"]) is not bool:
                raise ValidationError("Trạng thái không hợp lệ.")
            if data["active"]:
                self.check_questions(quiz, course)
            quiz.active = data["active"]
        serializer = QuizSerializer(quiz, data=data, partial=patch, context={"course": course})
        serializer.is_valid(raise_exception=True)
        saved = serializer.save()
        return self.quiz_detail(saved.pk, 201 if quiz is None else 200)

    def quiz_detail(self, pk, status=200):
        quiz = Quiz.objects.prefetch_related("questions__choices").get(pk=pk)
        quiz.locked = quiz.attempts.exists()
        return Response(QuizSerializer(quiz).data, status=status)

    def check_questions(self, quiz, course):
        rows = list(quiz.questions.select_related("topic").prefetch_related("choices"))
        if not rows:
            raise ValidationError("Đề chưa có câu hỏi.")
        for q in rows:
            choices = list(q.choices.all())
            texts = {" ".join(c.text.split()).casefold() for c in choices}
            if (not q.topic.active or q.topic.subject_id != course.subject_id or not q.prompt.strip()
                    or len(choices) < 2 or "" in texts or len(texts) != len(choices)
                    or sum(c.is_correct for c in choices) != 1):
                raise ValidationError("Đề chưa đủ điều kiện làm bài.")

    @action(detail=False, methods=["get", "put", "patch"], url_path="quizzes/(?P<pk>[1-9][0-9]{0,17})")
    def manage(self, request, pk):
        if request.user.role != User.LECTURER:
            raise PermissionDenied()
        course = self.course(get_object_or_404(Quiz, pk=pk).course_id)
        if request.method == "GET":
            return self.quiz_detail(pk)
        return self.save_quiz(course, get_object_or_404(Quiz.objects.select_for_update(), pk=pk))

    @action(detail=False, methods=["post"], url_path="quizzes/(?P<pk>[1-9][0-9]{0,17})/attempts")
    def start(self, request, pk):
        if request.user.role != User.STUDENT:
            raise PermissionDenied()
        course = self.course(get_object_or_404(Quiz, pk=pk).course_id)
        quiz = get_object_or_404(Quiz.objects.select_for_update(), pk=pk)
        enrollment = get_object_or_404(Enrollment, course=course, student=request.user, status="ACTIVE")
        attempt = quiz.attempts.filter(enrollment=enrollment).first()
        if attempt:
            return self.show(attempt)
        if not quiz.active:
            raise Http404
        self.check_questions(quiz, course)
        return self.show(QuizAttempt.objects.create(quiz=quiz, enrollment=enrollment), 201)

    def owned(self, pk):
        if self.request.user.role != User.STUDENT:
            raise PermissionDenied()
        rows = QuizAttempt.objects.select_related("quiz").filter(
            enrollment__student=self.request.user, enrollment__status="ACTIVE",
            enrollment__course=F("quiz__course"))
        if self.request.method == "GET":
            # S07 giữ lịch sử điểm của chính sinh viên khi lớp ngừng.
            rows = rows.filter(Q(quiz__course__active=True) | Q(submitted_at__isnull=False))
        else:
            rows = rows.select_for_update().filter(quiz__course__active=True)
        return get_object_or_404(rows, pk=pk)

    def show(self, attempt, status=200):
        if not attempt.submitted_at:
            prefetch_related_objects([attempt], "quiz__questions__choices")
        serializer = ResultSerializer if attempt.submitted_at else AttemptSerializer
        return Response(serializer(attempt).data, status=status, headers={"Cache-Control": "private, no-store"})

    @action(detail=False, url_path="attempts/(?P<pk>[1-9][0-9]{0,17})")
    def attempt(self, request, pk):
        return self.show(self.owned(pk))

    @action(detail=False, methods=["patch"], url_path="attempts/(?P<pk>[1-9][0-9]{0,17})/draft")
    def draft(self, request, pk):
        return self.record(self.owned(pk), False)

    @action(detail=False, methods=["post"], url_path="attempts/(?P<pk>[1-9][0-9]{0,17})/submit")
    def submit(self, request, pk):
        return self.record(self.owned(pk), True)

    def record(self, attempt, submit):
        if attempt.submitted_at:
            if submit:
                return self.show(attempt)
            return Response({"detail": "Bài đã nộp."}, status=409)
        data = self.request.data
        if (not isinstance(data, dict) or set(data) != {"version", "answers"}
                or type(data["version"]) is not int or not isinstance(data["answers"], list)):
            raise ValidationError("Thiếu phiên bản hoặc danh sách lựa chọn.")
        if data["version"] != attempt.version:
            return Response({"detail": "Bài đã thay đổi. Hãy tải lại."}, status=409)
        questions = {q.pk: q for q in attempt.quiz.questions.prefetch_related("choices")}
        if not questions:
            raise ValidationError("Đề chưa có câu hỏi.")
        selected = {}
        for row in data["answers"]:
            if not isinstance(row, dict) or set(row) - {"question_id", "choice_id"}:
                raise ValidationError("Dữ liệu không hợp lệ.")
            q, c = row.get("question_id"), row.get("choice_id")
            if type(q) is not int or q not in questions or q in selected:
                raise ValidationError("Câu hỏi không hợp lệ hoặc bị lặp.")
            if c is not None and (type(c) is not int or c not in {o.pk for o in questions[q].choices.all()}):
                raise ValidationError("Lựa chọn không thuộc câu hỏi.")
            selected[q] = c

        # Nháp chỉ cập nhật câu được gửi. Khi nộp, câu thiếu tính là bỏ trống.
        answers = []
        correct = 0
        for key, question in questions.items():
            if submit or key in selected:
                choice = selected.get(key)
                answers.append(QuizAnswer(attempt=attempt, question=question, choice_id=choice))
                if submit and any(c.pk == choice and c.is_correct for c in question.choices.all()):
                    correct += 1
        QuizAnswer.objects.bulk_create(answers, update_conflicts=True, update_fields=["choice"])
        attempt.version += 1
        if submit:
            attempt.total_score = (Decimal(10 * correct) / len(questions)).quantize(Decimal("0.01"), ROUND_HALF_UP)
            attempt.submitted_at = timezone.now()
        attempt.save(update_fields=["version", "total_score", "submitted_at"])
        if submit:
            return self.show(attempt)
        return Response({"version": attempt.version})
