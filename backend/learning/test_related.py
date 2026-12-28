from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    Choice,
    ClassMaterial,
    Enrollment,
    Level,
    Material,
    OnlineClass,
    Quiz,
    QuizAnswer,
    QuizAttempt,
    QuizQuestion,
    StudySession,
    Subject,
    Topic,
    User,
)
from .test_oauth import CLIENTS, Scenario, person

READ = "profile.read material.read"


@override_settings(OAUTH_CLIENTS=CLIENTS)
class RelatedMaterialTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = person(User.LECTURER)
        self.student = person(User.STUDENT)
        self.admin = User.objects.create_superuser("reladmin")
        self.subject1 = Subject.objects.create(name="Lập trình")
        self.subject2 = Subject.objects.create(name="Cơ sở dữ liệu")
        self.topic1 = Topic.objects.create(name="Django", subject=self.subject1)
        self.topic2 = Topic.objects.create(name="React Native", subject=self.subject1)
        self.topic_other = Topic.objects.create(name="SQL", subject=self.subject2)
        self.level1 = Level.objects.create(name="Cơ bản")
        self.level2 = Level.objects.create(name="Nâng cao")

        self.student_token = self.issue(self.login(self.student), self.web, READ)
        self.api = self.client_for(self.student_token)

    def client_for(self, token):
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def make_material(self, title, topic=None, access="OPEN", active=True, level=None):
        return Material.objects.create(
            owner=self.teacher,
            title=title,
            topic=topic,
            level=level or self.level1,
            type="LECTURE",
            access=access,
            active=active,
            external_url="https://example.invalid/" + title.replace(" ", "-"),
        )

    def test_auth_scope_and_roles(self):
        m1 = self.make_material("M1", self.topic1)
        # R01: Chưa đăng nhập
        self.assertEqual(APIClient().get(f"/materials/{m1.pk}/related/").status_code, 401)
        # R02: Thiếu material.read
        no_scope = self.issue(self.login(self.student), self.web, "profile.read")
        self.assertEqual(self.client_for(no_scope).get(f"/materials/{m1.pk}/related/").status_code, 403)
        # R03: Sai vai trò (Giảng viên bị chặn theo đặc tả UC03.03)
        lecturer_token = self.issue(self.login(self.teacher), self.web, READ)
        self.assertEqual(self.client_for(lecturer_token).get(f"/materials/{m1.pk}/related/").status_code, 403)

    def test_ranking_limit_and_filtering(self):
        # Fixture chuẩn: M1 nguồn, M2 cùng topic, M3 cùng subject khác topic, M4 private không quyền, M5 đã gỡ
        m1 = self.make_material("M1", self.topic1)
        m2a = self.make_material("M2a", self.topic1)
        m2b = self.make_material("M2b", self.topic1, level=self.level2)
        m3a = self.make_material("M3a", self.topic2)
        m3b = self.make_material("M3b", self.topic2)
        m4 = self.make_material("M4 private", self.topic1, access="CLASS")
        m5 = self.make_material("M5 inactive", self.topic1, active=False)
        self.make_material("Other subject", self.topic_other)

        res = self.api.get(f"/materials/{m1.pk}/related/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res["Cache-Control"])
        ids = [item["id"] for item in res.json()]
        # R04, R05, R06, R07, R08, R10, R13, R14: Nhóm 1 (m2b, m2a) trước Nhóm 2 (m3b, m3a), loại m1, m4, m5
        self.assertEqual(ids, [m2b.pk, m2a.pk, m3b.pk, m3a.pk])
        # R20: Không lộ đường dẫn file, external_url, token hay dữ liệu nội bộ
        for item in res.json():
            self.assertNotIn("external_url", item)
            self.assertNotIn("file", item)
            self.assertNotIn("cover", item)
        # R21: Không phát sinh StudySession
        self.assertEqual(StudySession.objects.count(), 0)

        # R09: Hơn 5 kết quả -> cắt đúng 5
        extra1 = self.make_material("Extra1", self.topic1)
        extra2 = self.make_material("Extra2", self.topic1)
        extra3 = self.make_material("Extra3", self.topic1)
        extra4 = self.make_material("Extra4", self.topic1)
        res2 = self.api.get(f"/materials/{m1.pk}/related/")
        self.assertEqual([i["id"] for i in res2.json()], [extra4.pk, extra3.pk, extra2.pk, extra1.pk, m2b.pk])

    def test_empty_and_missing_classification(self):
        # R12: Không có kết quả nào khác
        solo = self.make_material("Solo", self.topic_other)
        self.assertEqual(self.api.get(f"/materials/{solo.pk}/related/").json(), [])
        # R11: Thiếu phân loại (topic=None, source=OU)
        unclassified = Material.objects.create(
            owner=self.teacher, title="OU Unclassified", type="DOCUMENT", access="OPEN",
            source="OU", record_id="OU-001", external_url="https://example.invalid/ou",
        )
        self.assertEqual(self.api.get(f"/materials/{unclassified.pk}/related/").json(), [])

    def test_class_permissions_multi_class_and_revocation(self):
        c_active = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Active", fee=0)
        c_active2 = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Active 2", fee=0)
        c_free_un = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Free Chưa Vào", fee=0)
        c_paid_pending = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Phí Pending", fee=100000)
        c_closed = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Đã Ngừng", fee=0, active=False)

        e1 = Enrollment.objects.create(student=self.student, course=c_active, status="ACTIVE")
        Enrollment.objects.create(student=self.student, course=c_active2, status="ACTIVE")
        Enrollment.objects.create(student=self.student, course=c_paid_pending, status="PENDING")
        Enrollment.objects.create(student=self.student, course=c_closed, status="ACTIVE")

        m_src_priv = self.make_material("Src Private", self.topic1, access="CLASS")
        ClassMaterial.objects.create(course=c_active, material=m_src_priv, position=1)

        m_multi = self.make_material("Multi Class", self.topic1, access="CLASS")
        ClassMaterial.objects.create(course=c_active, material=m_multi, position=2)
        ClassMaterial.objects.create(course=c_active2, material=m_multi, position=1)
        ClassMaterial.objects.create(course=c_free_un, material=m_multi, position=1)

        m_un_only = self.make_material("Unenrolled Free", self.topic1, access="CLASS")
        ClassMaterial.objects.create(course=c_free_un, material=m_un_only, position=2)

        m_pending_only = self.make_material("Pending Paid", self.topic1, access="CLASS")
        ClassMaterial.objects.create(course=c_paid_pending, material=m_pending_only, position=1)

        m_closed_only = self.make_material("Closed Class", self.topic1, access="CLASS")
        ClassMaterial.objects.create(course=c_closed, material=m_closed_only, position=1)

        # Nguồn private không truyền course_id -> 404
        self.assertEqual(self.api.get(f"/materials/{m_src_priv.pk}/related/").status_code, 404)
        # Nguồn private truyền đúng course_id -> 200
        res = self.api.get(f"/materials/{m_src_priv.pk}/related/", {"course_id": c_active.pk})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        # R15, R16, R17: Chỉ có m_multi (không trùng!), loại m_un_only, m_pending_only, m_closed_only
        self.assertEqual([i["id"] for i in data], [m_multi.pk])
        # Chỉ trả các lớp sinh viên có quyền (không lộ c_free_un)
        self.assertEqual({c["id"] for c in data[0]["courses"]}, {c_active.pk, c_active2.pk})

        # R18 & R19: Thu hồi ghi danh lớp nguồn -> mất quyền xem nguồn và mất quyền mở lại học liệu gợi ý
        e1.status = "PENDING"
        e1.save(update_fields=["status"])
        self.assertEqual(self.api.get(f"/materials/{m_src_priv.pk}/related/", {"course_id": c_active.pk}).status_code, 404)
        # Nhưng mở m_multi với c_active2 vẫn được, còn với c_active thì bị chặn 404
        self.assertEqual(self.api.get(f"/materials/{m_multi.pk}/", {"course_id": c_active.pk}).status_code, 404)
        self.assertEqual(self.api.get(f"/materials/{m_multi.pk}/", {"course_id": c_active2.pk}).status_code, 200)

    def test_quiz_score_does_not_affect_ranking_and_query_count(self):
        # R22: Điểm quiz không thay đổi xếp hạng T14
        course = OnlineClass.objects.create(subject=self.subject1, teacher=self.teacher, title="Lớp Quiz", fee=0)
        enrollment = Enrollment.objects.create(student=self.student, course=course, status="ACTIVE")
        quiz = Quiz.objects.create(course=course, title="Đề 1", active=True)
        q = QuizQuestion.objects.create(quiz=quiz, topic=self.topic2, position=1, prompt="Câu 1?")
        c1 = Choice.objects.create(question=q, text="Đúng", is_correct=True)
        c2 = Choice.objects.create(question=q, text="Sai", is_correct=False)
        attempt = QuizAttempt.objects.create(
            quiz=quiz, enrollment=enrollment, submitted_at=timezone.now(), total_score=0
        )
        QuizAnswer.objects.create(attempt=attempt, question=q, choice=c2)

        m1 = self.make_material("M1", self.topic1)
        m_same_topic = self.make_material("Same Topic", self.topic1)
        m_weak_topic = self.make_material("Weak Topic", self.topic2)
        res = self.api.get(f"/materials/{m1.pk}/related/")
        self.assertEqual([i["id"] for i in res.json()], [m_same_topic.pk, m_weak_topic.pk])

        # R25: Số truy vấn không tăng theo số lượng học liệu (so 5 mục vs 50 mục)
        for i in range(45):
            self.make_material(f"Bulk {i}", self.topic1 if i % 2 == 0 else self.topic2)
        with CaptureQueriesContext(connection) as q_bulk:
            res_bulk = self.api.get(f"/materials/{m1.pk}/related/")
        self.assertEqual(res_bulk.status_code, 200)
        self.assertEqual(len(res_bulk.json()), 5)
        # Số lượng query chỉ gồm auth + object + group1 (+ group2 nếu thiếu) + prefetch, không N+1
        self.assertLessEqual(len(q_bulk), 12)
