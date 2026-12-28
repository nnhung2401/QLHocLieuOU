import threading
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    ClassMaterial,
    Enrollment,
    LearningPlan,
    Level,
    Material,
    Notification,
    OnlineClass,
    PlanItem,
    StudySession,
    Subject,
    Topic,
    User,
)
from .test_oauth import CLIENTS, Scenario, person

PLAN_SCOPES = "profile.read plan.read plan.sync notification.read notification.write"


class PlanModelTests(TransactionTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user("plan_teacher", role=User.LECTURER)
        self.student = User.objects.create_user("plan_student", role=User.STUDENT)
        self.subject = Subject.objects.create(name="Toán rời rạc")
        self.topic = Topic.objects.create(name="Đồ thị", subject=self.subject)
        self.level = Level.objects.create(name="Cơ bản")
        self.material = Material.objects.create(
            owner=self.teacher,
            title="Giáo trình đồ thị",
            topic=self.topic,
            level=self.level,
            type="TEXTBOOK",
            access="OPEN",
            external_url="https://example.invalid/graph",
        )
        self.course = OnlineClass.objects.create(
            subject=self.subject, teacher=self.teacher, title="Lớp đồ thị", fee=0
        )

    def test_single_active_plan_validation(self):
        plan1 = LearningPlan.objects.create(student=self.student, active=True)
        plan2 = LearningPlan(student=self.student, active=True)
        with self.assertRaises(ValidationError):
            plan2.clean()
        plan1.active = False
        plan1.save(update_fields=["active"])
        plan2.clean()
        plan2.save()
        self.assertTrue(plan2.active)

    def test_plan_item_constraints(self):
        plan = LearningPlan.objects.create(student=self.student, active=True)
        PlanItem.objects.create(plan=plan, position=1, kind="MATERIAL", material=self.material)
        PlanItem.objects.create(plan=plan, position=2, kind="COURSE", course=self.course)
        PlanItem.objects.create(plan=plan, position=3, kind="EXERCISE", exercise_text="Làm bài 1")
        PlanItem.objects.create(plan=plan, position=4, kind="EXERCISE", exercise_text="Làm bài 2")

        # N06: Position trùng hoặc <= 0
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=1, kind="EXERCISE", exercise_text="Trùng vị trí")
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=0, kind="EXERCISE", exercise_text="Vị trí 0")

        # N07: Sai loại đích
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=5, kind="MATERIAL", course=self.course)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=6, kind="COURSE", material=self.material)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=7, kind="EXERCISE", material=self.material, exercise_text="Sai")
        with self.assertRaises(ValidationError):
            PlanItem(plan=plan, position=8, kind="EXERCISE", exercise_text="   ").clean()

        # N08: Trùng học liệu hoặc lớp trong cùng plan
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=9, kind="MATERIAL", material=self.material)
        with self.assertRaises(IntegrityError):
            PlanItem.objects.create(plan=plan, position=10, kind="COURSE", course=self.course)

    def test_notification_constraints(self):
        plan1 = LearningPlan.objects.create(student=self.student, active=False)
        plan2 = LearningPlan.objects.create(student=self.student, active=True)
        Notification.objects.create(plan=plan1, milestone=25)
        Notification.objects.create(plan=plan2, milestone=25)
        with self.assertRaises(IntegrityError):
            Notification.objects.create(plan=plan2, milestone=25)
        for invalid in (0, 10, 30, 101):
            with self.assertRaises(IntegrityError):
                Notification.objects.create(plan=plan2, milestone=invalid)

    def test_migration_rollback_and_reapply_preserves_old_data(self):
        # Kiểm chứng rollback 0011 -> 0010 -> 0011 trên DB thử không làm mất dữ liệu nghiệp vụ cũ.
        old_material_id = self.material.pk
        old_course_id = self.course.pk
        call_command("migrate", "learning", "0010_consent", verbosity=0)
        self.assertTrue(Material.objects.filter(pk=old_material_id).exists())
        self.assertTrue(OnlineClass.objects.filter(pk=old_course_id).exists())
        call_command("migrate", "learning", "0011_learning_plan", verbosity=0)
        self.assertTrue(Material.objects.filter(pk=old_material_id).exists())
        self.assertTrue(OnlineClass.objects.filter(pk=old_course_id).exists())
        plan = LearningPlan.objects.create(student=self.student, active=True)
        self.assertEqual(LearningPlan.objects.filter(pk=plan.pk).count(), 1)


@override_settings(OAUTH_CLIENTS=CLIENTS)
class PlanAndNotificationAPITests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = person(User.LECTURER)
        self.student = person(User.STUDENT)
        self.other = person(User.STUDENT)
        self.subject = Subject.objects.create(name="Công nghệ lập trình")
        self.topic = Topic.objects.create(name="Django REST", subject=self.subject)
        self.level = Level.objects.create(name="Trung bình")
        self.token = self.issue(self.login(self.student), self.web, PLAN_SCOPES)
        self.api = self.client_for(self.token)

    def client_for(self, token):
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def make_material(self, title, access="OPEN", active=True):
        return Material.objects.create(
            owner=self.teacher,
            title=title,
            topic=self.topic,
            level=self.level,
            type="LECTURE",
            access=access,
            active=active,
            external_url="https://example.invalid/" + title.replace(" ", "-"),
        )

    def complete_material(self, student, material, enrollment=None, ref="r1"):
        now = timezone.now()
        return StudySession.objects.create(
            student=student,
            material=material,
            enrollment=enrollment,
            open_ref=ref,
            started_at=now,
            last_seen_at=now,
            ended_at=now,
            active_seconds=30,
            completed_at=now,
        )

    def test_auth_scopes_roles_and_empty_states(self):
        # N01: Chưa đăng nhập
        anon = APIClient()
        self.assertEqual(anon.get("/plans/current/").status_code, 401)
        self.assertEqual(anon.get("/notifications/").status_code, 401)

        # N02: Thiếu từng scope
        plan = LearningPlan.objects.create(student=self.student, active=True)
        notif = Notification.objects.create(plan=plan, milestone=25)
        only_profile = self.client_for(self.issue(self.login(self.student), self.web, "profile.read"))
        self.assertEqual(only_profile.get("/plans/current/").status_code, 403)
        self.assertEqual(only_profile.post(f"/plans/{plan.pk}/sync/", {}, format="json").status_code, 403)
        self.assertEqual(only_profile.get("/notifications/").status_code, 403)
        self.assertEqual(only_profile.patch(f"/notifications/{notif.pk}/", {}, format="json").status_code, 403)

        # Sai vai trò (Giảng viên bị chặn)
        lec_api = self.client_for(self.issue(self.login(self.teacher), self.web, PLAN_SCOPES))
        self.assertEqual(lec_api.get("/plans/current/").status_code, 403)
        self.assertEqual(lec_api.get("/notifications/").status_code, 403)

        # N03: Chưa có plan hiện hành -> 200 {"plan": null}, không tự tạo
        other_api = self.client_for(self.issue(self.login(self.other), self.web, PLAN_SCOPES))
        res_none = other_api.get("/plans/current/")
        self.assertEqual(res_none.status_code, 200)
        self.assertEqual(res_none.json(), {"plan": None})
        self.assertEqual(LearningPlan.objects.filter(student=self.other).count(), 0)

        # N04: Plan rỗng -> sync không tạo thông báo
        empty_plan = LearningPlan.objects.create(student=self.other, active=True)
        res_empty = other_api.post(f"/plans/{empty_plan.pk}/sync/", {}, format="json")
        self.assertEqual(res_empty.status_code, 200)
        self.assertEqual(res_empty.json()["created"], [])
        self.assertEqual(Notification.objects.filter(plan=empty_plan).count(), 0)

    def test_s08_b09_business_fixture_and_milestones(self):
        # Fixture S08/B09: Học liệu M1, Lớp L (2 mục bắt buộc), Bài tập E
        m1 = self.make_material("M1")
        m3 = self.make_material("M3")
        c_m1 = self.make_material("L-M1")
        c_m2 = self.make_material("L-M2")
        course = OnlineClass.objects.create(subject=self.subject, teacher=self.teacher, title="Lớp L", fee=0)
        ClassMaterial.objects.create(course=course, material=c_m1, position=1, required=True)
        ClassMaterial.objects.create(course=course, material=c_m2, position=2, required=True)
        entry = Enrollment.objects.create(student=self.student, course=course, status="ACTIVE")

        plan = LearningPlan.objects.create(student=self.student, active=True)
        PlanItem.objects.create(plan=plan, position=1, kind="MATERIAL", material=m1)
        PlanItem.objects.create(plan=plan, position=2, kind="COURSE", course=course)
        ex_item = PlanItem.objects.create(plan=plan, position=3, kind="EXERCISE", exercise_text="Bài tập E")

        # N09 + N39: 0/3 và GET không tạo thông báo
        self.assertEqual(self.api.get("/plans/current/").json()["plan"]["done"], 0)
        self.assertEqual(Notification.objects.filter(plan=plan).count(), 0)
        self.assertEqual(self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json").json()["created"], [])

        # Bước 1: M1 hoàn thành, L đạt 50% (1/2 bắt buộc), E chưa xong -> 1/3 tạo mốc 25%
        self.complete_material(self.student, m1, ref="s1")
        self.complete_material(self.student, c_m1, enrollment=entry, ref="s2")
        res1 = self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json")
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.json()["done"], 1)
        self.assertEqual([n["milestone"] for n in res1.json()["created"]], [25])
        self.assertEqual(list(Notification.objects.filter(plan=plan).values_list("milestone", flat=True)), [25])

        # N17: Đồng bộ lặp không tạo thêm
        res1_repeat = self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json")
        self.assertEqual(res1_repeat.json()["created"], [])

        # Bước 2: E hoàn thành -> 2/3 tạo thêm mốc 50%
        ex_item.exercise_completed = True
        ex_item.save(update_fields=["exercise_completed"])
        res2 = self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json")
        self.assertEqual(res2.json()["done"], 2)
        self.assertEqual([n["milestone"] for n in res2.json()["created"]], [50])

        # Bước 3: Thêm M3 rồi bỏ E bằng fixture -> 1/3, không tạo lại mốc cũ (N16)
        ex_item.delete()
        PlanItem.objects.create(plan=plan, position=4, kind="MATERIAL", material=m3)
        res3 = self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json")
        self.assertEqual(res3.json()["done"], 1)
        self.assertEqual(res3.json()["created"], [])

        # Bước 4: L xong (2/2) và M3 xong -> 3/3 tạo thêm 75% và 100% cùng lúc (N15)
        self.complete_material(self.student, c_m2, enrollment=entry, ref="s3")
        self.complete_material(self.student, m3, ref="s4")
        res4 = self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json")
        self.assertEqual(res4.json()["done"], 3)
        self.assertEqual([n["milestone"] for n in res4.json()["created"]], [75, 100])
        self.assertEqual(
            sorted(Notification.objects.filter(plan=plan).values_list("milestone", flat=True)),
            [25, 50, 75, 100],
        )

        # Từ chối client tự khai tiến độ
        self.assertEqual(self.api.post(f"/plans/{plan.pk}/sync/", {"percent": 100}, format="json").status_code, 400)

    def test_integer_threshold_revoked_access_and_empty_required_course(self):
        # N10: Ngay dưới 25% (1/5 = 20%) không tạo 25%
        plan = LearningPlan.objects.create(student=self.student, active=True)
        for i in range(1, 6):
            PlanItem.objects.create(
                plan=plan, position=i, kind="EXERCISE", exercise_text=f"E{i}", exercise_completed=(i == 1)
            )
        self.assertEqual(self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json").json()["created"], [])

        # Lớp không có học liệu bắt buộc không tự tính hoàn thành; mục mất quyền che chi tiết và vẫn nằm mẫu số (N24, N25)
        plan.active = False
        plan.save(update_fields=["active"])
        c_empty = OnlineClass.objects.create(subject=self.subject, teacher=self.teacher, title="Lớp Rỗng", fee=0)
        Enrollment.objects.create(student=self.student, course=c_empty, status="ACTIVE")
        m_priv = self.make_material("Tài liệu mật", access="CLASS")
        m_inactive = self.make_material("Tài liệu gỡ", access="OPEN", active=False)

        plan2 = LearningPlan.objects.create(student=self.student, active=True)
        PlanItem.objects.create(plan=plan2, position=1, kind="COURSE", course=c_empty)
        PlanItem.objects.create(plan=plan2, position=2, kind="MATERIAL", material=m_priv)
        PlanItem.objects.create(plan=plan2, position=3, kind="MATERIAL", material=m_inactive)
        PlanItem.objects.create(plan=plan2, position=4, kind="EXERCISE", exercise_text="Done", exercise_completed=True)

        data = self.api.get("/plans/current/").json()["plan"]
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["done"], 1)
        # Kiểm tra mục mất quyền / gỡ bị che tiêu đề và ID
        hidden = [i for i in data["items"] if i["kind"] == "MATERIAL"]
        self.assertTrue(all(not i["accessible"] and not i["completed"] and i["material_id"] is None for i in hidden))
        self.assertNotIn("Tài liệu mật", str(data))
        self.assertNotIn("Tài liệu gỡ", str(data))
        # Lớp rỗng không tính hoàn thành
        course_item = [i for i in data["items"] if i["kind"] == "COURSE"][0]
        self.assertTrue(course_item["accessible"])
        self.assertFalse(course_item["completed"])

        # N26: Cấm sync lộ trình cũ
        self.assertEqual(self.api.post(f"/plans/{plan.pk}/sync/", {}, format="json").status_code, 409)

    def test_notifications_history_pagination_read_once_and_isolation(self):
        # N27, N28, N29, N30, N31, N33, N34, N35
        old_plan = LearningPlan.objects.create(student=self.student, active=False)
        cur_plan = LearningPlan.objects.create(student=self.student, active=True)
        other_plan = LearningPlan.objects.create(student=self.other, active=True)
        other_notif = Notification.objects.create(plan=other_plan, milestone=25)

        # Tạo 21 thông báo across nhiều plan cũ để test biên 20/21 và unread_count nhiều trang
        created = []
        base_time = timezone.now()
        for idx in range(5):
            p = LearningPlan.objects.create(student=self.student, active=False)
            for ms in (25, 50, 75, 100):
                n = Notification.objects.create(plan=p, milestone=ms)
                Notification.objects.filter(pk=n.pk).update(created_at=base_time)
                created.append(n)
        n21 = Notification.objects.create(plan=cur_plan, milestone=25)
        Notification.objects.filter(pk=n21.pk).update(created_at=base_time + timedelta(seconds=1))

        page1 = self.api.get("/notifications/").json()
        self.assertEqual(page1["count"], 21)
        self.assertEqual(len(page1["results"]), 20)
        self.assertEqual(page1["unread_count"], 21)
        # Mới nhất trước và có nhãn plan_active phân biệt lộ trình hiện hành/cũ
        self.assertEqual(page1["results"][0]["id"], n21.pk)
        self.assertTrue(page1["results"][0]["plan_active"])
        self.assertFalse(page1["results"][1]["plan_active"])
        # Cùng created_at thì sắp theo -id (N33)
        self.assertGreater(page1["results"][1]["id"], page1["results"][2]["id"])

        page2 = self.api.get("/notifications/", {"page": 2}).json()
        self.assertEqual(len(page2["results"]), 1)
        self.assertEqual(page2["unread_count"], 21)

        # N30 & N31: PATCH đọc lần đầu và lặp giữ nguyên read_at
        r1 = self.api.patch(f"/notifications/{n21.pk}/", {"read": True}, format="json")
        self.assertEqual(r1.status_code, 200)
        first_read_at = r1.json()["read_at"]
        self.assertIsNotNone(first_read_at)
        self.assertEqual(r1.json()["unread_count"], 20)
        r2 = self.api.patch(f"/notifications/{n21.pk}/", {}, format="json")
        self.assertEqual(r2.json()["read_at"], first_read_at)
        # Chống sửa trường cấm
        self.assertEqual(self.api.patch(f"/notifications/{n21.pk}/", {"milestone": 100}, format="json").status_code, 400)

        # N28 & N29: Sinh viên khác không thấy và không PATCH chéo được
        self.assertEqual(self.api.patch(f"/notifications/{other_notif.pk}/", {}, format="json").status_code, 404)
        other_api = self.client_for(self.issue(self.login(self.other), self.web, PLAN_SCOPES))
        self.assertEqual(other_api.get("/notifications/").json()["count"], 1)

        # N20: Rollback khi lỗi DB giữa chừng
        old_plan.active = False
        PlanItem.objects.create(plan=cur_plan, position=1, kind="EXERCISE", exercise_text="E", exercise_completed=True)
        with patch("learning.plans.Notification.objects.get_or_create", side_effect=DatabaseError("simulated")):
            with self.assertRaises(DatabaseError):
                self.api.post(f"/plans/{cur_plan.pk}/sync/", {}, format="json")
        self.assertEqual(Notification.objects.filter(plan=cur_plan).count(), 1)

    def test_real_concurrency_sync_and_patch(self):
        # N18 & N32: Chạy 2 thread thật với kết nối DB độc lập qua Barrier
        plan = LearningPlan.objects.create(student=self.student, active=True)
        PlanItem.objects.create(plan=plan, position=1, kind="EXERCISE", exercise_text="Done", exercise_completed=True)

        barrier = threading.Barrier(2)
        sync_results = []

        def do_sync():
            close_old_connections()
            try:
                client = self.client_for(self.token)
                barrier.wait(timeout=5)
                res = client.post(f"/plans/{plan.pk}/sync/", {}, format="json")
                sync_results.append((res.status_code, len(res.json().get("created", []))))
            finally:
                connection.close()

        threads = [threading.Thread(target=do_sync), threading.Thread(target=do_sync)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual([s for s, _ in sync_results], [200, 200])
        self.assertEqual(sum(c for _, c in sync_results), 4)
        self.assertEqual(Notification.objects.filter(plan=plan).count(), 4)

        target_notif = Notification.objects.filter(plan=plan, milestone=25).first()
        patch_barrier = threading.Barrier(2)
        read_times = []

        def do_patch():
            close_old_connections()
            try:
                client = self.client_for(self.token)
                patch_barrier.wait(timeout=5)
                res = client.patch(f"/notifications/{target_notif.pk}/", {"read": True}, format="json")
                read_times.append((res.status_code, res.json().get("read_at")))
            finally:
                connection.close()

        threads2 = [threading.Thread(target=do_patch), threading.Thread(target=do_patch)]
        for t in threads2:
            t.start()
        for t in threads2:
            t.join(timeout=15)

        self.assertEqual([s for s, _ in read_times], [200, 200])
        self.assertEqual(read_times[0][1], read_times[1][1])
        self.assertIsNotNone(read_times[0][1])

    def test_no_n_plus_one_on_large_plan(self):
        plan = LearningPlan.objects.create(student=self.student, active=True)
        for i in range(1, 51):
            m = self.make_material(f"BulkM{i}")
            PlanItem.objects.create(plan=plan, position=i, kind="MATERIAL", material=m)
        with CaptureQueriesContext(connection) as queries:
            res = self.api.get("/plans/current/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["plan"]["total"], 50)
        self.assertLessEqual(len(queries), 15)
