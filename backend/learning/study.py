from django.core.signing import BadSignature, TimestampSigner
from django.db.models import Count, F, Max, Min, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils.timezone import now as server_time
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import parsers, renderers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .models import ClassMaterial, Enrollment, Feedback, Material, OnlineClass, Quiz, QuizAttempt, StudySession, User
from .oauth import is_web
from .permissions import DiscussionPermission
from .serializers import FeedbackSerializer, StudySerializer
from .views import AtomicViewSet, MaterialPagination, filters


def route_items(course_ids):
    return ClassMaterial.objects.filter(course_id__in=course_ids, active=True, material__active=True,
                                        course__active=True).select_related("material").order_by("position")


def progress(entries, detail=True):
    # Tách các tập 1:N để không nhân tổng giây theo số điểm hoặc nhận xét.
    result = {}
    for entry in entries:
        result[entry.pk] = dict(id=entry.pk, course_id=entry.course_id, title=entry.course.title,
                                active=entry.course.active, seconds=0, required=0, done=0, scores=[])
        if detail:
            result[entry.pk].update(materials=[], feedback=[])
    if not result:
        return []
    course_ids = {e.course_id for e in entries}
    routes = {}
    for link in route_items(course_ids):
        routes.setdefault(link.course_id, []).append(link)
    opened = {}
    sessions = StudySession.objects.filter(enrollment_id__in=result, student=F("enrollment__student"))
    for item in sessions.values("enrollment_id", "material_id").annotate(
            last=Max("id"), completed=Min("completed_at"), seconds=Sum("active_seconds")):
        opened[item["enrollment_id"], item["material_id"]] = item
        result[item["enrollment_id"]]["seconds"] += item["seconds"]
    scores = {}
    for attempt in QuizAttempt.objects.filter(enrollment_id__in=result, submitted_at__isnull=False,
                                               quiz__course=F("enrollment__course")).select_related("quiz"):
        scores[attempt.enrollment_id, attempt.quiz_id] = attempt.total_score
        result[attempt.enrollment_id]["scores"].append(dict(title=attempt.quiz.title, score=attempt.total_score))
    quizzes = {}
    if detail:
        for quiz in Quiz.objects.filter(course_id__in=course_ids, course__active=True, active=True).order_by("id"):
            quizzes.setdefault(quiz.course_id, []).append(quiz)
        for row in Feedback.objects.filter(enrollment_id__in=result, enrollment__course__active=True).order_by("-id"):
            result[row.enrollment_id]["feedback"].append(FeedbackSerializer(row).data)
    for entry in entries:
        row = result[entry.pk]
        if not entry.course.active:
            row.pop("seconds")
            continue
        for link in routes.get(entry.course_id, []):
            info = opened.get((entry.pk, link.material_id), {})
            completed = bool(info.get("completed"))
            if link.required:
                row["required"] += 1
                row["done"] += int(completed)
            if detail:
                row["materials"].append(dict(id=link.material_id, title=link.material.title, required=link.required,
                                             position=link.position, session_id=info.get("last"), completed=completed))
        row["percent"] = round(100 * row["done"] / row["required"], 2) if row["required"] else None
        if detail:
            for quiz in quizzes.get(entry.course_id, []):
                if (entry.pk, quiz.pk) not in scores:
                    row["scores"].append(dict(title=quiz.title, score=None))
    return list(result.values())


class StudyViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination

    def get_permissions(self):
        if self.action in ("students", "student", "feedback"):
            scope = "feedback.write" if self.action == "feedback" else "progress.read"
        else:
            scope = "study.read" if self.action == "dashboard" else "study.write"
        self.required_alternate_scopes = {self.request.method: [[scope]]}
        return super().get_permissions()

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        teacher = self.action in ("students", "student", "feedback")
        if request.user.role != (User.LECTURER if teacher else User.STUDENT):
            raise PermissionDenied()
        filters(request.query_params, ["page"] if self.action == "students" else [])

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def check_material(self, material_id, course_id):
        entry = None
        rows = Material.objects.filter(active=True).exclude(file="")
        if course_id is None:
            rows = rows.filter(access="OPEN")
        else:
            get_object_or_404(OnlineClass.objects.select_for_update(), pk=course_id, active=True)
            entry = get_object_or_404(Enrollment.objects.select_for_update(), student=self.request.user,
                                      course_id=course_id, status="ACTIVE")
            get_object_or_404(ClassMaterial.objects.select_for_update(), course_id=course_id,
                              material_id=material_id, active=True)
        return get_object_or_404(rows.select_for_update(), pk=material_id), entry

    @action(detail=False, methods=["post"], url_path="materials/(?P<pk>[1-9][0-9]{0,17})/sessions")
    def start(self, request, pk):
        data = request.data
        if not isinstance(data, dict) or set(data) - {"open_ref", "course_id", "proof"}:
            raise ValidationError("Dữ liệu mở không hợp lệ.")
        course = data.get("course_id")
        if course is not None and (type(course) is not int or not 0 < course < 10**18):
            raise ValidationError("Mã lớp không hợp lệ.")
        material, entry = self.check_material(pk, course)
        serializer = StudySerializer(data=data)
        serializer.is_valid(raise_exception=True)
        ref = serializer.validated_data["open_ref"]
        sessions = StudySession.objects.filter(student=request.user)
        previous = sessions.filter(open_ref=ref).first()
        if previous:
            if previous.material_id != material.pk or previous.enrollment != entry:
                return Response({"detail": "Mã mở đã được sử dụng."}, status=409)
            return Response(StudySerializer(previous).data)
        try:
            signed = TimestampSigner(salt="learning.content").unsign(str(data.get("proof", "")), max_age=3600)
        except BadSignature:
            raise PermissionDenied()
        if signed != f"{request.user.pk}:{material.pk}:{course or 0}:{material.updated_at.timestamp()}":
            raise PermissionDenied()
        sessions.filter(ended_at=None).update(ended_at=F("last_seen_at"))
        now = server_time()
        row = serializer.save(student=request.user, enrollment=entry, material=material,
                              started_at=now, last_seen_at=now, ended_at=None if (is_web(request.auth.application) and
                              material.file.name.lower().endswith(".mp4")) else now)
        return Response(StudySerializer(row).data, status=201)

    def owned(self, pk):
        row = get_object_or_404(StudySession.objects.select_related("enrollment"), student=self.request.user, pk=pk)
        _, entry = self.check_material(row.material_id, row.enrollment.course_id if row.enrollment_id else None)
        if row.enrollment != entry:
            raise PermissionDenied()
        return get_object_or_404(StudySession.objects.select_for_update(), student=self.request.user, pk=pk)

    @action(detail=False, methods=["patch"], url_path="sessions/(?P<pk>[1-9][0-9]{0,17})")
    def heartbeat(self, request, pk):
        row = self.owned(pk)
        data = request.data
        if (not isinstance(data, dict) or set(data) != {"action", "sequence"} or
                data["action"] not in ("beat", "stop") or type(data["sequence"]) is not int or
                not 0 < data["sequence"] < 2**31):
            raise ValidationError("Nhịp không hợp lệ.")
        expired = False
        if not row.ended_at and data["sequence"] > row.last_sequence:
            now = server_time()
            gap = (now - row.last_seen_at).total_seconds()
            expired = gap > 45
            if 0 < gap <= 45:
                row.active_seconds = int((now - row.started_at).total_seconds())
                row.last_seen_at = now
            if expired or data["action"] == "stop":
                row.ended_at = row.last_seen_at
            row.last_sequence = data["sequence"]
            row.save(update_fields=["last_sequence", "active_seconds", "last_seen_at", "ended_at"])
        return Response({**StudySerializer(row).data, "expired": expired})

    @action(detail=False, methods=["post"], url_path="sessions/(?P<pk>[1-9][0-9]{0,17})/complete")
    def complete(self, request, pk):
        if request.data != {}:
            raise ValidationError("Không nhận dữ liệu tự khai.")
        row = self.owned(pk)
        previous = StudySession.objects.filter(student=request.user, enrollment=row.enrollment,
                                               material=row.material, completed_at__isnull=False).first()
        if not previous:
            row.completed_at = server_time()
            row.save(update_fields=["completed_at"])
        percent = progress([row.enrollment], False)[0]["percent"] if row.enrollment_id else None
        return Response({"completed_at": (previous or row).completed_at, "percent": percent})

    @action(detail=False, url_path="users/dashboard")
    def dashboard(self, request):
        rows = StudySession.objects.filter(student=request.user)
        data = rows.aggregate(opened=Count("material_id", distinct=True),
                              completed=Count("material_id", distinct=True, filter=Q(completed_at__isnull=False)),
                              seconds=Sum("active_seconds", default=0))
        entries = Enrollment.objects.filter(student=request.user, status="ACTIVE").select_related("course").order_by("-id")
        data["courses"] = progress(entries)
        data["personal"] = list(rows.filter(enrollment=None, material__active=True, material__access="OPEN")
                                .values("material_id", "material__title").annotate(session_id=Max("id"),
                                completed_at=Min("completed_at")).order_by("-session_id"))
        return Response(data)

    def students_in_class(self):
        return Enrollment.objects.filter(course__teacher=self.request.user, course__active=True,
                                         status="ACTIVE", student__is_active=True, student__role=User.STUDENT)

    @action(detail=False, url_path="classes/(?P<pk>[1-9][0-9]{0,17})/students")
    def students(self, request, pk):
        get_object_or_404(OnlineClass, pk=pk, teacher=request.user, active=True)
        rows = self.students_in_class().filter(course_id=pk).select_related("student", "course").order_by("id")
        entries = self.paginate_queryset(rows)
        items = progress(entries, False)
        for row, entry in zip(items, entries):
            row["name"] = entry.student.get_full_name() or entry.student.username
        return self.get_paginated_response(items)

    @action(detail=False, url_path="enrollments/(?P<pk>[1-9][0-9]{0,17})")
    def student(self, request, pk):
        entry = get_object_or_404(self.students_in_class().select_related("course", "student"), pk=pk)
        data = progress([entry])[0]
        data["name"] = entry.student.get_full_name() or entry.student.username
        return Response(data)

    @action(detail=False, methods=["post"], url_path="enrollments/(?P<pk>[1-9][0-9]{0,17})/feedback")
    def feedback(self, request, pk):
        entry = get_object_or_404(self.students_in_class().select_for_update(), pk=pk)
        serializer = FeedbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        obj, created = Feedback.objects.get_or_create(teacher=request.user, send_ref=data["send_ref"],
                                                       defaults={**data, "enrollment": entry})
        if obj.enrollment_id != entry.id or obj.evaluation != data["evaluation"] or obj.suggestion != data["suggestion"]:
            return Response({"detail": "Mã gửi đã được dùng cho nhận xét khác."}, status=409)
        return Response(FeedbackSerializer(obj).data, status=201 if created else 200)

