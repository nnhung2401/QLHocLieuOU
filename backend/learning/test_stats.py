import csv
import io
from datetime import datetime, timedelta

from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import (Enrollment, Material, OnlineClass, Payment, PaymentEvent,
                     StudySession, Subject, Level, Topic, User)
from .stats import download

START = timezone.make_aware(datetime(2024, 2, 1))
LAST = timezone.make_aware(datetime(2024, 3, 1)) - timedelta(microseconds=1)
PERIOD = {"start": "2024-02-01", "end": "2024-02-29"}
URL = "/admin/stats/"


def payment(entry, amount, status="SUCCESS", method="ATM", created=START, paid=START, review=False):
    order = Payment.objects.create(enrollment=entry, amount=amount, method=method, status=status,
                                   order_ref="S" + str(Payment.objects.count()), needs_review=review,
                                   paid_at=paid if status == "SUCCESS" else None)
    Payment.objects.filter(pk=order.pk).update(created_at=created)
    return order


def sample():
    admin = User.objects.create_superuser("manager")
    teacher = User.objects.create_user("teacher", role=User.LECTURER)
    a, b, c = [User.objects.create_user(name) for name in "ABC"]
    subject = Subject.objects.create(name="Toán")
    entries = []
    for i, student in enumerate([a, a, a, b, c]):
        course = OnlineClass.objects.create(subject=subject, teacher=teacher, title=f"Lớp {i}",
                                            fee=[100000, 70000, 90000, 150000, 0][i])
        entries.append(Enrollment.objects.create(student=student, course=course,
                       status="PENDING" if i in (1, 2) else "ACTIVE"))
    Enrollment.objects.filter(pk__in=[x.pk for x in entries]).update(registered_at=START)
    payment(entries[0], 100000)
    payment(entries[1], 70000, "FAILED")
    payment(entries[2], 90000, "PENDING", "")
    payment(entries[3], 150000, created=LAST, paid=LAST)
    material = Material.objects.create(owner=teacher, title="Bài 1", type="LECTURE", access="OPEN",
                                       topic=Topic.objects.create(name="T", subject=subject),
                                       level=Level.objects.create(name="L"), external_url="https://example.invalid/lesson")
    for i, entry in enumerate([entries[0], entries[4], None]):
        StudySession.objects.create(student=entry.student if entry else c, material=material,
            open_ref=str(i), enrollment=entry, started_at=LAST, ended_at=LAST+timedelta(seconds=100),
            last_seen_at=LAST+timedelta(seconds=100), active_seconds=[60, 30, 0][i])
    return admin, teacher, entries


class ReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.teacher, cls.entries = sample()

    def setUp(self):
        self.client.force_login(self.admin)

    def get(self, table="orders", export=False, **params):
        return self.client.get(URL + ("export/" if export else ""), {**PERIOD, "table": table, **params})

    def test_permissions(self):
        staff = User.objects.create_user("staff", role=User.ADMIN, is_staff=True)
        for user in (None, self.teacher, self.entries[0].student, staff):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for export in (False, True):
                with CaptureQueriesContext(connection) as queries:
                    response = self.get(export=export)
                self.assertIn(response.status_code, (302, 403))
                self.assertFalse(any("learning_payment" in q["sql"] for q in queries))
        staff.user_permissions.set(Permission.objects.filter(content_type__app_label="learning",
            codename__in=["view_" + name for name in ("user", "payment", "enrollment", "studysession",
                                                       "onlineclass", "material")]))
        for export in (False, True):
            response = self.get(export=export)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(self.client.get("/admin/"), URL)
        User.objects.filter(pk=staff.pk).update(is_active=False)
        for export in (False, True):
            self.assertEqual(self.get(export=export).status_code, 302)

    def test_dates(self):
        for args in [dict(start="2024-03-01"), dict(start="2023-02-01"), dict(end="2024-02-30"),
                     dict(end="29/02/2024"), dict(course=-1), dict(student=self.teacher.pk),
                     dict(method="=1"), dict(by="x"), dict(group="x"), dict(page=2), dict(x=1)]:
            self.assertEqual(self.get(**args).status_code, 400)
        self.assertEqual(self.client.get(URL+"?table=orders&table=study").status_code, 400)
        self.assertEqual(self.client.post(URL).status_code, 405)
        self.assertEqual(self.get(start="2023-03-01").status_code, 200)
        self.assertEqual(self.get(end="2024-02-28").context["totals"]["n"], 3)
        self.assertEqual(self.get(start="2024-02-29").context["totals"]["n"], 1)
        self.assertEqual(self.get(start="2025-01-01", end="2025-01-31").context["rows"], [])
        payment(self.entries[1], 77, "CANCELLED", created=timezone.make_aware(datetime(2025, 1, 1)))
        self.assertEqual(self.get(start="2024-12-01", end="2024-12-31").context["rows"], [])
        self.assertEqual(self.get(start="2025-01-01", end="2025-01-31").context["rows"][0][3], "Đã hủy")

    def test_s08(self):
        ctx = self.get().context
        self.assertEqual(ctx["totals"]["n"], 4)
        self.assertEqual(ctx["groups"], dict(total=3, zero=1, one=1, many=1))
        self.assertEqual({r[3] for r in ctx["rows"]}, {"Thành công", "Thất bại", "Chờ xác minh"})
        ctx = self.get("receipts", period="month").context
        self.assertEqual(ctx["rows"], [["02/2024", "Tất cả", "Tất cả", "ATM", 2, 250000, "100.00", "Có", 0, 0]])
        self.assertEqual(ctx["chart"]["values"], [250000])
        self.assertEqual(ctx["chart"]["hits"], [2])
        self.assertEqual(ctx["chart"]["unit"], "VND")
        self.assertEqual(ctx["chart"]["labels"], ["02/2024"])
        self.assertEqual(ctx["totals"]["money"], 250000)
        entry = self.entries[0]
        ctx = self.get(by="group", group="many", student=entry.student_id,
                       course=entry.course_id, method="ATM").context
        self.assertEqual(ctx["rows"][0][1], "Nhiều đơn")
        self.assertEqual(ctx["totals"]["n"], 1)
        self.assertEqual(self.get(by="student", group="one").context["rows"][0][3], self.entries[3].student_id)
        self.assertEqual(self.get("orders", course=self.entries[4].course_id).context["rows"], [])

    def test_cross_month_and_ties(self):
        entry = self.entries[4]
        for method in ("QR", "QR", ""):
            order = payment(entry, 100000, method=method, created=START-timedelta(seconds=1))
            for outcome in ("APPLIED", "REPEAT"):
                PaymentEvent.objects.create(payment=order, amount=100000, result="00", outcome=outcome)
        payment(entry, 70000, method="QR", review=True, created=START-timedelta(days=1))
        ctx = self.get("receipts").context
        self.assertEqual(ctx["totals"], dict(n=5, money=550000, review=1, pending=70000, unknown=1))
        self.assertEqual(sum(ctx["chart"]["values"]), 550000)
        self.assertEqual(sum(ctx["chart"]["review"]), 70000)
        self.assertEqual(ctx["leaders"], ["ATM", "QR"])
        self.assertEqual(ctx["known"], 4)
        self.assertEqual(self.get().context["totals"]["n"], 4)
        self.assertEqual(self.get("receipts", group="zero", method="-").context["leaders"], [])
        self.assertEqual(self.get("receipts", group="zero").context["totals"]["n"], 3)

    def test_usage(self):
        ctx = self.get("study", method="NOTUSED").context
        self.assertEqual(ctx["totals"], dict(n=3, people=2, materials=1, seconds=90))
        self.assertNotIn("method=", ctx["query"])
        self.assertEqual(ctx["chart"]["unit"], "phút")
        self.assertEqual(ctx["chart"]["values"], [1.5])
        self.assertEqual(self.get("study", method="=1").status_code, 200)
        self.assertEqual(self.get("enroll", method="ATM").context["totals"], dict(n=5, people=3))
        self.assertNotIn("method=", self.get("enroll", method="ATM").context["query"])
        self.assertEqual(sum(r[6] for r in ctx["rows"]), 2)
        self.assertEqual({r[3] for r in ctx["rows"]}, {"Độc lập", "Theo lớp"})
        self.assertEqual(self.get("study", group="zero").context["totals"]["n"], 2)
        self.assertEqual(self.get("enroll").context["totals"], dict(n=5, people=3))
        self.assertEqual(self.get("study", course=self.entries[0].course_id).context["totals"]["seconds"], 60)
        self.assertEqual(self.get("study", start="2024-03-01", end="2024-03-01").context["rows"], [])

    def test_csv(self):
        for table in ("orders", "receipts", "enroll", "study"):
            ctx = self.get(table).context
            raw = self.get(table, export=True).content
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(list(csv.reader(io.StringIO(raw.decode("utf-8-sig")))),
                             [ctx["columns"]] + [list(map(str, r)) for r in ctx["rows"]])
            empty = self.get(table, export=True, start="2024-01-01", end="2024-01-31")
            self.assertEqual(len(empty.content.splitlines()), 1)
            for field in ("order_ref", "provider_ref", "password", "email", "access_token", "manager"):
                self.assertNotIn(field.encode(), raw)
        cells = ["Đề, \"A\"\nB", " =1", "\t+2", "\r\n-2", "\ufeff@a"]
        out = download(["Mẫu"], [cells]).content.decode("utf-8-sig")
        self.assertEqual(list(csv.reader(io.StringIO(out)))[1], cells[:1]+["'"+s for s in cells[1:]])

    def test_pages(self):
        entry = self.entries[0]
        for i in range(20):
            payment(entry, 10, "FAILED", method=f"M{i:02}")
            if i in (17, 18, 19):
                args = dict(course=entry.course_id, start="2024-02-01", end="2024-02-02")
                ctx = self.get(**args).context
                self.assertEqual(ctx["page"].paginator.count, i+2)
                self.assertEqual(len(ctx["rows"]), min(20, i+2))
                if i == 19:
                    page2 = self.get(page=2, **args).context
                    self.assertEqual(len(page2["rows"]), 1)
                    self.assertEqual(page2["chart"], ctx["chart"])
                    self.assertEqual(page2["totals"], ctx["totals"])
                    self.assertEqual(ctx["chart"]["values"], [21])
                    self.assertEqual(ctx["chart"]["labels"], ["01/02/2024"])
                    self.assertEqual(len(self.get(export=True, **args).content.splitlines()), 22)
                    self.assertIn("course=", ctx["query"])

    def test_lookup_and_history(self):
        lookup_url = URL + "lookup/"
        User.objects.filter(pk=self.entries[0].student_id).update(
            first_name="Đức", last_name="Nguyễn", email="secret@example.invalid"
        )
        inactive = User.objects.create_user("oldsv", first_name="An", last_name="Trần", is_active=False)
        closed_course = OnlineClass.objects.create(
            subject=self.entries[0].course.subject, teacher=self.teacher, title="Lớp cũ 2024", fee=0, active=False
        )
        res = self.client.get(lookup_url, {"kind": "student", "q": "Nguyễn Đức"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res["Cache-Control"])
        items = res.json()["results"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], self.entries[0].student_id)
        self.assertNotIn("secret@example.invalid", str(items))
        res_inactive = self.client.get(lookup_url, {"kind": "student", "q": str(inactive.pk)})
        self.assertIn("[Ngừng]", res_inactive.json()["results"][0]["label"])
        res_course = self.client.get(lookup_url, {"kind": "course", "q": "Lớp cũ"})
        self.assertEqual(res_course.json()["results"][0]["id"], closed_course.pk)
        self.assertIn("[Ngừng]", res_course.json()["results"][0]["label"])
        self.assertEqual(self.client.get(lookup_url, {"kind": "other"}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(lookup_url, {"kind": "student", "q": "A"}).status_code, 302)
        self.client.force_login(self.entries[0].student)
        self.assertEqual(self.client.get(lookup_url, {"kind": "student", "q": "A"}).status_code, 302)

    def test_limit(self):
        entry = self.entries[0]
        Payment.objects.bulk_create([
            Payment(enrollment=entry, order_ref=f"bulk{i}", amount=1, status="FAILED", method=f"M{i}")
            for i in range(10001)
        ], batch_size=500)
        orders = Payment.objects.filter(order_ref__startswith="bulk")
        orders.update(created_at=START - timedelta(days=1))
        filters = {"start": "2024-01-31", "end": "2024-01-31"}
        self.assertContains(self.get(export=True, **filters), "10.000", status_code=400)
        for i in (10000, 9999):
            orders.filter(order_ref=f"bulk{i}").update(created_at=START)
            response = self.get(export=True, **filters)
            self.assertEqual(len(response.content.splitlines()), i+1)
            self.assertEqual(self.get(page=500, **filters).context["page"].paginator.count, i)

