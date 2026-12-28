from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.timezone import now as server_time
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import parsers, renderers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .models import ClassMaterial, Enrollment, LearningPlan, Notification, PlanItem, StudySession, User
from .permissions import DiscussionPermission
from .study import progress
from .views import AtomicViewSet, MaterialPagination, filters

MILESTONES = (25, 50, 75, 100)
MILESTONE_MESSAGES = {
    25: "Bạn đã hoàn thành 25% lộ trình học tập.",
    50: "Bạn đã hoàn thành một nửa lộ trình.",
    75: "Bạn sắp hoàn thành lộ trình học tập.",
    100: "Chúc mừng! Bạn đã hoàn thành lộ trình.",
}


def serialize_notification(obj):
    return {
        "id": obj.pk,
        "plan_id": obj.plan_id,
        "plan_active": obj.plan.active,
        "milestone": obj.milestone,
        "message": MILESTONE_MESSAGES[obj.milestone],
        "created_at": obj.created_at,
        "read_at": obj.read_at,
        "is_read": obj.read_at is not None,
    }


def evaluate_plan(plan, user):
    items = list(plan.items.select_related("material", "course").order_by("position"))
    total = len(items)
    if not total:
        return {"total": 0, "done": 0, "percent": 0, "items": []}

    material_ids = [i.material_id for i in items if i.kind == "MATERIAL" and i.material_id]
    course_ids = [i.course_id for i in items if i.kind == "COURSE" and i.course_id]

    # Xác định học liệu theo lớp còn quyền truy cập qua 1 truy vấn.
    allowed_class_links = {}
    if material_ids:
        for cid, mid in ClassMaterial.objects.filter(
            material_id__in=material_ids,
            active=True,
            course__active=True,
            course__enrollment__student=user,
            course__enrollment__status="ACTIVE",
        ).values_list("course_id", "material_id"):
            allowed_class_links.setdefault(mid, set()).add(cid)

    # Lấy tập phiên học đã hoàn thành cho các học liệu trong lộ trình.
    completed_open = set()
    completed_by_course = {}
    if material_ids:
        for mid, cid in StudySession.objects.filter(
            student=user,
            material_id__in=material_ids,
            completed_at__isnull=False,
        ).values_list("material_id", "enrollment__course_id"):
            completed_open.add(mid)
            if cid is not None:
                completed_by_course.setdefault(mid, set()).add(cid)

    # Tái sử dụng logic tiến độ lớp trong study.py cho toàn bộ lớp của lộ trình.
    course_state = {}
    if course_ids:
        entries = list(
            Enrollment.objects.filter(
                student=user,
                course_id__in=course_ids,
                status="ACTIVE",
                course__active=True,
            ).select_related("course")
        )
        for row in progress(entries, detail=False):
            course_state[row["course_id"]] = row

    done = 0
    rows = []
    for item in items:
        if item.kind == "MATERIAL":
            mat = item.material
            allowed_courses = allowed_class_links.get(item.material_id, set())
            if mat and mat.active and mat.access == "OPEN":
                accessible = True
                completed = item.material_id in completed_open
                course_ref = None
            elif mat and mat.active and allowed_courses:
                accessible = True
                completed = bool(allowed_courses & completed_by_course.get(item.material_id, set()))
                course_ref = min(allowed_courses)
            else:
                accessible = False
                completed = False
                course_ref = None
            rows.append({
                "id": item.pk,
                "position": item.position,
                "kind": item.kind,
                "title": mat.title if accessible else "Học liệu không còn quyền truy cập",
                "accessible": accessible,
                "completed": completed,
                "material_id": item.material_id if accessible else None,
                "course_id": course_ref if accessible else None,
            })
        elif item.kind == "COURSE":
            info = course_state.get(item.course_id)
            accessible = info is not None
            completed = bool(info and info["required"] > 0 and info["done"] == info["required"])
            rows.append({
                "id": item.pk,
                "position": item.position,
                "kind": item.kind,
                "title": item.course.title if accessible else "Lớp học không còn quyền truy cập",
                "accessible": accessible,
                "completed": completed,
                "material_id": None,
                "course_id": item.course_id if accessible else None,
            })
        else:
            accessible = True
            completed = bool(item.exercise_completed)
            rows.append({
                "id": item.pk,
                "position": item.position,
                "kind": item.kind,
                "title": item.exercise_text,
                "accessible": accessible,
                "completed": completed,
                "material_id": None,
                "course_id": None,
            })
        if completed:
            done += 1

    percent = round(100 * done / total, 2)
    return {"total": total, "done": done, "percent": percent, "items": rows}


class PlanViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]

    def get_permissions(self):
        scope = "plan.read" if self.action == "current" else "plan.sync"
        self.required_alternate_scopes = {self.request.method: [[scope]]}
        return super().get_permissions()

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.user.role != User.STUDENT:
            raise PermissionDenied()
        filters(request.query_params, [])

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    @action(detail=False, methods=["get"], url_path="plans/current")
    def current(self, request):
        plan = LearningPlan.objects.filter(student=request.user, active=True).order_by("-id").first()
        if not plan:
            return Response({"plan": None})
        summary = evaluate_plan(plan, request.user)
        return Response({
            "plan": {
                "id": plan.pk,
                "generated_at": plan.generated_at,
                "active": plan.active,
                **summary,
            }
        })

    @action(detail=False, methods=["post"], url_path="plans/(?P<pk>[1-9][0-9]{0,17})/sync")
    def sync(self, request, pk):
        if request.data != {}:
            raise ValidationError("Không nhận tiến độ tự khai từ thiết bị.")
        plan = get_object_or_404(LearningPlan.objects.select_for_update(), pk=pk, student=request.user)
        if not plan.active:
            return Response({"detail": "Không thể đồng bộ lộ trình đã cũ."}, status=409)
        summary = evaluate_plan(plan, request.user)
        total, done = summary["total"], summary["done"]
        created_rows = []
        if total > 0:
            for milestone in MILESTONES:
                # So sánh bằng số nguyên, không dùng phần trăm đã làm tròn.
                if 100 * done >= milestone * total:
                    obj, created = Notification.objects.get_or_create(plan=plan, milestone=milestone)
                    if created:
                        obj.plan = plan
                        created_rows.append(serialize_notification(obj))
        unread_count = Notification.objects.filter(plan__student=request.user, read_at__isnull=True).count()
        return Response({
            "plan_id": plan.pk,
            "total": total,
            "done": done,
            "percent": summary["percent"],
            "created": created_rows,
            "unread_count": unread_count,
        })


class NotificationViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    pagination_class = MaterialPagination
    http_method_names = ["get", "patch"]
    required_alternate_scopes = {
        "GET": [["notification.read"]],
        "PATCH": [["notification.write"]],
    }

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.user.role != User.STUDENT:
            raise PermissionDenied()
        filters(request.query_params, ["page"] if self.action == "list" else [])

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def list(self, request):
        qs = (
            Notification.objects.filter(plan__student=request.user)
            .select_related("plan")
            .order_by("-created_at", "-id")
        )
        unread_count = Notification.objects.filter(plan__student=request.user, read_at__isnull=True).count()
        page = self.paginate_queryset(qs)
        response = self.get_paginated_response([serialize_notification(obj) for obj in page])
        response.data["unread_count"] = unread_count
        return response

    def partial_update(self, request, pk=None):
        data = request.data
        if not isinstance(data, dict) or (data and data != {"read": True}):
            raise ValidationError("Chỉ hỗ trợ đánh dấu đã đọc.")
        obj = get_object_or_404(
            Notification.objects.select_for_update().select_related("plan"),
            pk=pk,
            plan__student=request.user,
        )
        if obj.read_at is None:
            obj.read_at = server_time()
            obj.save(update_fields=["read_at"])
        unread_count = Notification.objects.filter(plan__student=request.user, read_at__isnull=True).count()
        return Response({**serialize_notification(obj), "unread_count": unread_count})
