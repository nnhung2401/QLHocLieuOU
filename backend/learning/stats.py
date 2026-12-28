import csv
import re
from datetime import datetime, time, timedelta

from django import forms
from django.core.paginator import EmptyPage, Paginator
from django.db.models import Case, Count, DateField, F, Q, Sum, Value, When
from django.db.models.functions import Cast, TruncMonth
from django.http import HttpResponse, JsonResponse
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import Enrollment, OnlineClass, Payment, StudySession, User

LIMIT = 10000
GROUPS = {"zero": "0 đơn", "one": "1 đơn", "many": "Nhiều đơn"}
TABLES = {"orders": "Đơn tạo", "receipts": "Khoản thu", "enroll": "Ghi danh", "study": "Phiên học"}
COLUMNS = {
    "orders": ["Trạng thái", "Phương thức", "Số đơn"],
    "receipts": ["Phương thức", "Lượt thu", "VND", "Tỷ lệ (%)", "Dẫn đầu kỳ", "Cần đối soát", "VND đối soát"],
    "enroll": ["Trạng thái", "Ghi danh", "Sinh viên"],
    "study": ["Phạm vi", "Lượt mở", "Sinh viên", "Học liệu", "Giây", "Giờ"],
}


class Filters(forms.Form):
    table = forms.ChoiceField(label="Báo cáo", choices=TABLES)
    start = forms.DateField(label="Từ ngày", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    end = forms.DateField(label="Đến ngày", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    period = forms.ChoiceField(label="Kỳ", choices={"day": "Ngày", "month": "Tháng"})
    by = forms.ChoiceField(label="Chi tiết", choices={"all": "Theo kỳ", "student": "Theo sinh viên", "group": "Theo nhóm"})
    group = forms.ChoiceField(label="Nhóm", choices={"": "Mọi nhóm", **GROUPS}, required=False)
    student = forms.IntegerField(label="Mã sinh viên", required=False, min_value=1, max_value=2**63-1)
    course = forms.IntegerField(label="Mã lớp", required=False, min_value=1, max_value=2**63-1)
    method = forms.CharField(label="Phương thức (chỉ thanh toán)", max_length=20, required=False)
    page = forms.IntegerField(required=False, min_value=1, max_value=10**8, widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        for key in ("course", "student", "page"):
            value = self.data.get(key)
            if value and not re.fullmatch("[0-9]{1,19}", value):
                self.add_error(key, "Nhập số nguyên dương.")
        for key in ("start", "end"):
            if key in data and data[key].isoformat() != self.data[key]:
                self.add_error(key, "Ngày không hợp lệ.")
        a, b = data.get("start"), data.get("end")
        if a and b and (a > b or (b.year-a.year)*12+b.month-a.month >= 12 or a.year < 1001 or b.year >= 9999):
            raise forms.ValidationError("Chọn ngày tăng dần, tối đa 12 tháng lịch trong năm 1001–9998.")
        for key, model, criteria in [("student", User, {"role": User.STUDENT}), ("course", OnlineClass, {})]:
            if data.get(key) and not model.objects.filter(pk=data[key], **criteria).exists():
                self.add_error(key, "Mã không tồn tại.")
        if data.get("table") not in ("orders", "receipts"):
            data["method"] = ""
        elif data.get("method") and not re.fullmatch(r"[A-Za-z0-9_-]+", data["method"]):
            self.add_error("method", "Nhập mã phương thức hoặc dấu - cho Chưa rõ.")
        return data


def student_label(user):
    full = f"{user.last_name} {user.first_name}".strip()
    name = f"{full} ({user.username})" if full else user.username
    suffix = " [Ngừng]" if not user.is_active else ""
    return f"#{user.pk} · {name}{suffix}"


def course_label(course):
    suffix = " [Ngừng]" if not course.active else ""
    return f"#{course.pk} · {course.title}{suffix}"


def lookup(request):
    kind = request.GET.get("kind", "")
    q = (request.GET.get("q") or "").strip()[:100]
    if kind not in ("student", "course"):
        return JsonResponse({"results": []}, status=400)
    if kind == "student":
        qs = User.objects.filter(role=User.STUDENT).only("id", "username", "first_name", "last_name", "is_active")
        if q:
            parts = q.split()
            if len(parts) > 1:
                cond = Q()
                for part in parts:
                    cond &= (Q(first_name__icontains=part) | Q(last_name__icontains=part) | Q(username__icontains=part))
            else:
                cond = Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q)
                if re.fullmatch("[0-9]{1,19}", q):
                    cond |= Q(pk=int(q))
            qs = qs.filter(cond)
        items = [{"id": u.pk, "label": student_label(u)} for u in qs.order_by("id")[:20]]
    else:
        qs = OnlineClass.objects.only("id", "title", "active")
        if q:
            cond = Q(title__icontains=q)
            if re.fullmatch("[0-9]{1,19}", q):
                cond |= Q(pk=int(q))
            qs = qs.filter(cond)
        items = [{"id": c.pk, "label": course_label(c)} for c in qs.order_by("-id")[:20]]
    response = JsonResponse({"results": items})
    response["Cache-Control"] = "private, no-store"
    return response


def safe_cell(value):
    if isinstance(value, str) and re.match(r"^[\s\x00-\x1f\x7f\ufeff]*[=+@-]", value):
        return "'" + value
    return value


def download(columns, rows):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="bao-cao.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(map(safe_cell, row))
    return response


def statistics(data):
    start = timezone.make_aware(datetime.combine(data["start"], time.min))
    end = timezone.make_aware(datetime.combine(data["end"] + timedelta(days=1), time.min))
    table = data["table"]
    payments = Payment.objects.all()
    orders = payments.filter(created_at__gte=start, created_at__lt=end)
    counts = orders.values("enrollment__student_id").annotate(n=Count("pk"))
    one = counts.filter(n=1).values("enrollment__student_id")
    many = counts.filter(n__gt=1).values("enrollment__student_id")
    students = User.objects.filter(role=User.STUDENT, is_active=True)
    groups = students.aggregate(total=Count("pk"), one=Count("pk", filter=Q(pk__in=one)),
                                many=Count("pk", filter=Q(pk__in=many)))
    groups["zero"] = groups["total"] - groups["one"] - groups["many"]
    student = "student_id"
    course = "enrollment__course_id"
    ranking = {}
    if table in ("orders", "receipts"):
        student = "enrollment__student_id"
        if table == "orders":
            qs, stamp = orders, "created_at"
        else:
            qs, stamp = payments.filter(status="SUCCESS", paid_at__gte=start, paid_at__lt=end), "paid_at"
        if data["method"]:
            qs = qs.filter(method="" if data["method"] == "-" else data["method"])
    elif table == "enroll":
        stamp, course = "registered_at", "course_id"
        qs = Enrollment.objects.filter(registered_at__gte=start, registered_at__lt=end)
    else:
        stamp = "started_at"
        qs = StudySession.objects.filter(started_at__gte=start, started_at__lt=end)

    for key, field in [("student", student), ("course", course)]:
        if data.get(key):
            qs = qs.filter(**{field: data[key]})
    # Nhóm dựa trên mọi đơn trong kỳ, trước khi lọc lớp hay phương thức.
    if data["group"] or data["by"] == "group":
        qs = qs.annotate(bucket=Case(
            When(**{student+"__in": one}, then=Value("one")),
            When(**{student+"__in": many}, then=Value("many")), default=Value("zero")))
        if data["group"]:
            qs = qs.filter(bucket=data["group"])

    # MySQL lưu UTC. Dịch sang giờ Việt Nam trước khi lấy ngày, không cần bảng múi giờ MySQL.
    period = Cast(F(stamp) + timedelta(hours=7), DateField())
    if data["period"] == "month":
        period = TruncMonth(period)
    dims = ["period"]
    if data["by"] == "group":
        dims.append("bucket")
    if data["by"] == "student":
        dims.append(student)
    metrics = {"n": Count("pk")}
    if table == "orders":
        dims += ["status", "method"]
    elif table == "receipts":
        dims.append("method")
        ok = Q(needs_review=False)
        metrics = dict(n=Count("pk", filter=ok), money=Sum("amount", filter=ok, default=0),
                       review=Count("pk", filter=~ok), pending=Sum("amount", filter=~ok, default=0))
        ranking = dict(qs.filter(ok).exclude(method="").values("method").annotate(
            hits=Count("pk")).values_list("method", "hits"))
    else:
        metrics["people"] = Count("student_id", distinct=True)
        if table == "study":
            qs = qs.annotate(mode=Case(When(enrollment=None, then=Value("Độc lập")), default=Value("Theo lớp")))
            dims.append("mode")
            metrics.update(materials=Count("material_id", distinct=True), seconds=Sum("active_seconds", default=0))
        else:
            dims.append("status")
    totals = qs.aggregate(**metrics)
    if table == "receipts":
        totals["unknown"] = qs.filter(method="", needs_review=False).count()
    annotated = qs.annotate(period=period)
    rows = annotated.values(*dims).annotate(**metrics).order_by(*dims)
    # Tổng hợp biểu đồ theo toàn bộ kỳ sau lọc, tách khỏi phân trang bảng.
    if table == "receipts":
        series = list(annotated.values("period").annotate(
            value=Sum("amount", filter=ok, default=0),
            review=Sum("amount", filter=~ok, default=0),
            hits=Count("pk", filter=ok),
        ).order_by("period"))
    elif table == "study":
        series = list(annotated.values("period").annotate(
            value=Sum("active_seconds", default=0),
            hits=Count("pk"),
        ).order_by("period"))
    else:
        series = list(annotated.values("period").annotate(value=Count("pk")).order_by("period"))
    return rows, totals, groups, ranking, student, series


def report(request, site, export):
    today = timezone.localdate()
    params = request.GET.copy()
    for key, field in [("from", "start"), ("to", "end"), ("course_id", "course"), ("student_id", "student")]:
        if key in params:
            params.setlist(field, params.getlist(field) + params.pop(key))
    for key, value in dict(start=today.replace(day=1), end=today, table="orders", period="day", by="all").items():
        if key not in params:
            params[key] = str(value)
    form = Filters(params)
    ctx = {**site.each_context(request), "title": "Thống kê học liệu", "form": form}
    if form.is_valid():
        if any(k not in form.fields or len(params.getlist(k)) != 1 for k in params):
            form.add_error(None, "Tham số lạ hoặc bị lặp.")
        else:
            try:
                return results(request, ctx, params, form.cleaned_data, export)
            except EmptyPage:
                form.add_error(None, "Trang không tồn tại.")
    return TemplateResponse(request, "admin/stats.html", ctx, status=400)


def results(request, ctx, params, data, export):
    rows, totals, groups, ranking, student, series = statistics(data)
    table = data["table"]
    params.pop("page", None)
    if table not in ("orders", "receipts"):
        params.pop("method", None)
    if export:
        rows = list(rows[:LIMIT+1])
        if len(rows) > LIMIT:
            ctx["form"].add_error(None, "Vượt 10.000 dòng. Hãy thu hẹp kỳ hoặc lọc lớp.")
            return TemplateResponse(request, "admin/stats.html", ctx, status=400)
    else:
        page = Paginator(rows, 20).page(data.get("page") or 1)
        rows = page.object_list
    known = sum(ranking.values())
    best = max(ranking.values(), default=0)
    leaders = sorted(k for k, n in ranking.items() if n == best)
    columns = ["Kỳ", "Nhóm", "Mã lớp"] + (["Mã SV"] if data["by"] == "student" else []) + COLUMNS[table]
    date_fmt = "%d/%m/%Y" if data["period"] == "day" else "%m/%Y"
    output = []
    for r in rows:
        date = r["period"].strftime(date_fmt)
        row = [date, GROUPS.get(r.get("bucket", data["group"]), "Tất cả"), data["course"] or "Tất cả"]
        if data["by"] == "student":
            row.append(r[student])
        method = r.get("method") or "Chưa rõ"
        if table == "orders":
            row.extend([Payment.STATUS[r["status"]], method, r["n"]])
        elif table == "receipts":
            share = f'{100*r["n"]/known:.2f}' if known and r["method"] else ""
            row.extend([method, r["n"], int(r["money"]), share, "Có" if r["method"] in leaders and r["n"] else "",
                        r["review"], int(r["pending"])])
        elif table == "study":
            row.extend([r["mode"], r["n"], r["people"], r["materials"], r["seconds"], f'{r["seconds"]/3600:.2f}'])
        else:
            row.extend(["Được học" if r["status"] == "ACTIVE" else "Chờ thanh toán", r["n"], r["people"]])
        output.append(row)
    if export:
        return download(columns, output)
    chart_labels = [s["period"].strftime(date_fmt) for s in series]
    if table == "receipts":
        chart = {
            "labels": chart_labels,
            "values": [int(s["value"]) for s in series],
            "review": [int(s["review"]) for s in series],
            "hits": [s["hits"] for s in series],
            "title": "Khoản thu hợp lệ theo kỳ",
            "unit": "VND",
            "kind": "receipts",
        }
    elif table == "study":
        chart = {
            "labels": chart_labels,
            "values": [round(s["value"] / 60, 2) for s in series],
            "hits": [s["hits"] for s in series],
            "title": "Thời gian học hợp lệ theo kỳ",
            "unit": "phút",
            "kind": "study",
        }
    elif table == "enroll":
        chart = {
            "labels": chart_labels,
            "values": [s["value"] for s in series],
            "title": "Lượt ghi danh theo kỳ",
            "unit": "lượt",
            "kind": "enroll",
        }
    else:
        chart = {
            "labels": chart_labels,
            "values": [s["value"] for s in series],
            "title": "Số đơn tạo theo kỳ",
            "unit": "đơn",
            "kind": "orders",
        }
    selected_student = student_label(User.objects.only("id", "username", "first_name", "last_name", "is_active").get(pk=data["student"])) if data.get("student") else ""
    selected_course = course_label(OnlineClass.objects.only("id", "title", "active").get(pk=data["course"])) if data.get("course") else ""
    ctx.update(page=page, query=params.urlencode(), columns=columns, rows=output, totals=totals, groups=groups,
               leaders=leaders, known=known, table=table, chart=chart,
               selected_student=selected_student, selected_course=selected_course)
    return TemplateResponse(request, "admin/stats.html", ctx)

