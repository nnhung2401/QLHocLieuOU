import tempfile
import time
from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import AccessToken
from rest_framework.test import APIClient

from .admin import admin_site
from .models import (ClassMaterial, Enrollment, Feedback, Level, Topic, Material, OnlineClass, Quiz, QuizAttempt,
                     StudySession, Subject, User)
from .test_materials import fixture
from .test_oauth import CLIENTS, Scenario, person


@override_settings(OAUTH_CLIENTS=CLIENTS)
class StudyTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(PRIVATE_ROOT=self.enterContext(tempfile.TemporaryDirectory())))
        self.teacher = person(User.LECTURER)
        self.student = person()
        self.subject = Subject.objects.create(name="M")
        self.course = OnlineClass.objects.create(title="L", teacher=self.teacher, subject=self.subject)
        self.entry = Enrollment.objects.create(course=self.course, student=self.student, status="ACTIVE")
        self.sv = self.api(self.student, "material.read study.read study.write")
        self.gv = self.api(self.teacher, "progress.read feedback.write")
        self.topic = Topic.objects.create(name="T", subject=self.subject)
        self.level = Level.objects.create(name="L")
        self.material = self.link(1)
        self.url = f"/materials/{self.material.pk}/"
        self.start = self.url + "sessions/"
        self.detail = f"/enrollments/{self.entry.pk}/"
        self.feedback = self.detail + "feedback/"
        self.listing = f"/classes/{self.course.pk}/students/"
        self.home = "/users/dashboard/"
        self.body = dict(evaluation="Tiến bộ", suggestion="Ôn tập", send_ref="hello")

    def api(self, user, scope):
        token = self.issue(self.login(user), self.web, "profile.read " + scope)
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def link(self, position, required=True):
        obj = Material.objects.create(title=str(position), owner=self.teacher, type="VIDEO",
                                      topic=self.topic, level=self.level, file=fixture(".mp4"), access="OPEN")
        ClassMaterial.objects.create(course=self.course, material=obj, position=position, required=required)
        return obj

    def request_open(self, ref, personal=False):
        args = {} if personal else dict(course_id=self.course.pk)
        response = self.sv.get(self.url + "content/", args)
        response.close()
        return dict(open_ref=ref, proof=response["X-Study-Proof"], **args)

    def begin(self, ref, personal=False):
        response = self.sv.post(self.start, self.request_open(ref, personal), format="json")
        self.assertEqual(response.status_code, 201, response.content[:100])
        self.path = "/sessions/%s/" % response.json()["id"]
        return StudySession.objects.get(pk=response.json()["id"])

    def beat(self, sequence, action="beat"):
        return self.sv.patch(self.path, dict(action=action, sequence=sequence), format="json")

    def test_open(self):
        a = self.request_open("a")
        self.assertEqual(self.sv.post(self.start, dict(a, proof="bad"), format="json").status_code, 403)
        self.assertEqual(self.sv.post(self.start, dict(a, student_id=1), format="json").status_code, 400)
        self.assertFalse(StudySession.objects.exists())
        post = lambda: self.sv.post(self.start, a, format="json").status_code
        self.assertCountEqual(self.together(post, post), [201, 200])
        old = StudySession.objects.get()
        with patch("learning.study.server_time", return_value=old.started_at + timedelta(seconds=40)):
            new = self.begin("b", True)
        self.assertEqual(post(), 200)
        self.assertEqual(self.sv.post(self.start, dict(a, open_ref="b"), format="json").status_code, 409)
        self.path = f"/sessions/{old.pk}/"
        with patch("learning.study.server_time", return_value=old.started_at + timedelta(seconds=60)):
            self.assertEqual(self.beat(1).json()["active_seconds"], 0)
        self.assertEqual(StudySession.objects.get(ended_at=None), new)
        b, c = self.request_open("c"), self.request_open("d")
        self.together(*(lambda x=x: self.sv.post(self.start, x, format="json") for x in (b, c)))
        self.assertEqual(StudySession.objects.filter(ended_at=None).count(), 1)

    def test_intervals(self):
        for gap in (0, 1, 29, 30, 44, 45, 46):
            with self.subTest(seconds=gap):
                row = self.begin(str(gap))
                with patch("learning.study.server_time", return_value=row.started_at + timedelta(seconds=gap)):
                    result = self.beat(2).json()
                self.assertEqual(result["expired"], gap > 45)
                self.assertEqual(result["active_seconds"], gap if gap <= 45 else 0)
                for seq in (2, 1):
                    self.assertEqual(self.beat(seq).json()["active_seconds"], result["active_seconds"])
        self.begin("again")
        with CaptureQueriesContext(connection) as queries:
            start = time.perf_counter()
            response = self.beat(1)
        print("beat", len(queries), len(response.content), round(1000 * (time.perf_counter() - start), 2),
              round(sum(float(q["time"]) for q in queries if "FOR UPDATE" in q["sql"]) * 1000, 2))
        with CaptureQueriesContext(connection) as queries:
            start = time.perf_counter()
            response = self.beat(2, "stop")
        print("stop", len(queries), len(response.content), round(1000 * (time.perf_counter() - start), 2))
        self.assertTrue(response.json()["ended_at"])
        self.assertEqual(self.beat(-1).status_code, 400)
        self.assertEqual(self.sv.patch(self.path, {"seconds": 20}, format="json").status_code, 400)
        complete = lambda: self.sv.post(self.path + "complete/", {}, format="json").json()
        self.assertEqual(*self.together(complete, complete))
        self.assertEqual(complete()["percent"], 100)

    def test_progress(self):
        second = self.link(2)
        self.link(3, False)
        now = timezone.now()
        for i, (obj, seconds) in enumerate([(self.material, 600), (self.material, 900), (second, 300)]):
            StudySession.objects.create(student=self.student, enrollment=self.entry, material=obj, open_ref=str(i),
                                        started_at=now - timedelta(seconds=seconds), last_seen_at=now,
                                        active_seconds=seconds, ended_at=now, completed_at=now if not i else None)
        data = self.sv.get(self.home).json()
        self.assertEqual((data["opened"], data["completed"], data["seconds"]), (2, 1, 1800))
        self.assertIsNone(data["courses"][0]["materials"][2]["session_id"])
        read = lambda: self.gv.get(self.detail).json()
        self.assertEqual(read()["percent"], 50)
        self.link(4)
        self.assertEqual(read()["percent"], 33.33)
        course = OnlineClass.objects.create(title="K", teacher=self.teacher, subject=self.subject)
        entry = Enrollment.objects.create(student=self.student, course=course, status="ACTIVE")
        ClassMaterial.objects.create(course=course, material=self.material, position=1)
        StudySession.objects.create(student=self.student, enrollment=entry, material=self.material, open_ref="k",
                                    started_at=now - timedelta(seconds=30), last_seen_at=now, active_seconds=30)
        self.assertEqual(read()["seconds"], 1800)
        self.assertEqual(self.sv.get(self.home).json()["courses"][0]["percent"], 0)
        links = ClassMaterial.objects.filter(course=self.course)
        links.update(active=False)
        self.assertIsNone(read()["percent"])
        links.update(active=True)
        self.assertEqual(read()["done"], 1)
        for i in range(2):
            quiz = Quiz.objects.create(course=self.course, title=str(i), active=True)
            QuizAttempt.objects.create(quiz=quiz, enrollment=self.entry, submitted_at=now if i else None,
                                       total_score=0 if i else None)
        self.assertEqual([r["score"] for r in read()["scores"]], [0, None])
        self.course.active = False
        self.course.save()
        history = self.sv.get(self.home).json()["courses"][1]
        self.assertEqual(history["scores"], [{"title": "1", "score": 0}])
        self.assertFalse(history["materials"])
        self.assertEqual(self.gv.get(self.detail).status_code, 404)

    def test_rights(self):
        self.begin("first")
        self.assertEqual(self.api(person(), "study.write").patch(self.path, {}, format="json").status_code, 404)
        self.assertEqual(self.api(self.teacher, "study.read").get(self.home).status_code, 403)
        self.assertEqual(self.api(self.student, "profile.edit").get(self.home).status_code, 403)
        for table in [ClassMaterial, Material, OnlineClass, Enrollment]:
            with self.subTest(table=table.__name__):
                table.objects.update(**({"status": "PENDING"} if table == Enrollment else {"active": False}))
                self.assertEqual(self.beat(1).status_code, 404)
                self.assertEqual(self.sv.post(self.path + "complete/", {}, format="json").status_code, 404)
                table.objects.update(**({"status": "ACTIVE"} if table == Enrollment else {"active": True}))
        AccessToken.objects.update(expires=timezone.now())
        self.assertEqual(self.beat(2).status_code, 401)
        for model in (Feedback, StudySession):
            self.assertFalse(admin_site._registry[model].has_change_permission(None))

    def test_feedback(self):
        send = lambda: self.gv.post(self.feedback, self.body, format="json").status_code
        self.assertCountEqual(self.together(send, send), [200, 201])
        self.assertEqual(send(), 200)
        self.assertEqual(Feedback.objects.get().teacher, self.teacher)
        self.assertNotIn("send_ref", self.gv.get(self.detail).json()["feedback"][0])
        self.body["evaluation"] = "Khác"
        self.assertEqual(send(), 409)
        self.body.update(evaluation="Tiến bộ", send_ref="again")
        self.assertEqual(send(), 201)
        other = Enrollment.objects.create(course=self.course, student=person(), status="ACTIVE")
        self.assertEqual(self.gv.post(f"/enrollments/{other.id}/feedback/", self.body, format="json").status_code, 409)
        self.assertEqual(len(self.sv.get(self.home).json()["courses"][0]["feedback"]), 2)
        for bad in [" ", "x" * 4001, False]:
            self.body.update(suggestion=bad)
            self.assertEqual(send(), 400)
        stranger = self.api(person(User.LECTURER), "feedback.write progress.read")
        self.assertEqual(stranger.get(self.detail).status_code, 404)
        self.assertEqual(stranger.post(self.feedback, self.body, format="json").status_code, 404)
        self.assertEqual(self.api(person(), "study.read").get(self.home).json()["courses"], [])
        self.assertEqual(self.api(self.teacher, "progress.read").post(self.feedback, {}, format="json").status_code, 403)
        self.entry.status = "PENDING"
        self.entry.save()
        self.assertEqual(send(), 404)

    def test_rollback(self):
        row = self.begin("a")
        data = self.request_open("new")
        with patch("learning.study.StudySerializer.save", side_effect=ValueError), self.assertRaises(ValueError):
            self.sv.post(self.start, data, format="json")
        row.refresh_from_db()
        self.assertIsNone(row.ended_at)

    def test_query_count(self):
        counts = []
        for n in (1, 20):
            if n > 1:
                for i in range(19):
                    u = User.objects.create(username=f"sv{i}", role=User.STUDENT)
                    Enrollment.objects.create(student=u, course=self.course, status="ACTIVE")
            with CaptureQueriesContext(connection) as queries:
                start = time.perf_counter()
                response = self.gv.get(self.listing)
            print("students", n, len(queries), len(response.content), round(1000 * (time.perf_counter() - start), 2))
            self.assertEqual(len(response.json()["results"]), n)
            counts.append(len(queries))
        self.assertEqual(*counts)
        now = timezone.now()
        StudySession.objects.bulk_create([
            StudySession(student=self.student, enrollment=self.entry, material=self.material, open_ref=str(i),
                         started_at=now, last_seen_at=now, ended_at=now) for i in range(1000)])
        for api, path in [(self.sv, self.home), (self.gv, self.detail)]:
            with CaptureQueriesContext(connection) as queries:
                start = time.perf_counter()
                response = api.get(path)
            print("summary", path, len(queries), len(response.content), round(1000 * (time.perf_counter() - start), 2))
            self.assertEqual(response.status_code, 200)

    def test_class_to_feedback(self):
        gv = self.api(self.teacher, "class.read class.write material.read material.write quiz.read quiz.write "
                                    "progress.read feedback.write")
        sv = self.api(self.student, "class.read class.enroll material.read study.read study.write quiz.attempt")
        path = "/classes/"
        course = gv.post(path, dict(title="Lớp mới", fee=0, subject_id=self.subject.pk), format="json")
        self.assertEqual(course.status_code, 201)
        key = course.json()["id"]
        path += f"{key}/"
        doc = gv.post("/materials/", dict(title="Bài", type="VIDEO", access="CLASS", topic_id=self.topic.pk,
                                         level_id=self.level.pk, file=fixture(".mp4")), format="multipart")
        self.assertEqual(doc.status_code, 201, doc.content[:160])
        link = dict(material_id=doc.json()["id"], required=True)
        self.assertEqual(gv.put(path + "materials/", [link], format="json",
                                HTTP_IF_MATCH=gv.get(path)["ETag"]).status_code, 200)
        self.assertEqual(sv.post(path + "enroll/").status_code, 201)
        url = "/materials/%s/" % link["material_id"]
        response = sv.get(url + "content/", {"course_id": key}, HTTP_RANGE="bytes=0-99")
        response.close()
        self.assertEqual(response.status_code, 206)
        data = dict(course_id=key, proof=response["X-Study-Proof"], open_ref="chain")
        session = sv.post(url + "sessions/", data, format="json").json()["id"]
        endpoint = f"/sessions/{session}/"
        start = StudySession.objects.get(pk=session).started_at
        with patch("learning.study.server_time", return_value=start + timedelta(seconds=30)):
            result = sv.patch(endpoint, dict(action="beat", sequence=1), format="json")
        self.assertEqual(result.json()["active_seconds"], 30)
        self.assertEqual(sv.post(endpoint + "complete/", {}, format="json").json()["percent"], 100)
        question = dict(topic_id=self.topic.pk, position=1, prompt="Hỏi",
                        choices=[dict(text="A", is_correct=True), dict(text="B", is_correct=False)])
        quiz = gv.post(path + "quizzes/", dict(title="Q", questions=[question]), format="json")
        quiz_path = "/quizzes/%s/" % quiz.json()["id"]
        self.assertEqual(gv.patch(quiz_path, dict(active=True), format="json").status_code, 200)
        attempt = sv.post(quiz_path + "attempts/", {}, format="json").json()
        submit = "/attempts/%s/submit/" % attempt["id"]
        self.assertEqual(sv.post(submit, dict(version=0, answers=[]), format="json").status_code, 200)
        home = sv.get(self.home).json()["courses"][0]
        self.assertEqual(home["scores"][0]["score"], 0)
        member = gv.get(path + "students/").json()["results"][0]
        self.assertEqual(member["seconds"], 30)
        detail = "/enrollments/%s/" % member["id"]
        self.assertEqual(gv.get(detail).json()["scores"], home["scores"])
        self.assertEqual(gv.post(detail + "feedback/", self.body, format="json").status_code, 201)
        self.assertEqual(sv.get(self.home).json()["courses"][0]["feedback"][0]["suggestion"], "Ôn tập")

    def test_fraction(self):
        row = self.begin("fraction")
        for i, seconds in enumerate([0.3, 0.8, 1.2, 31.9, 62.4, 92.8, 138], 1):
            with patch("learning.study.server_time", return_value=row.started_at + timedelta(seconds=seconds)):
                response = self.beat(i).json()
            self.assertEqual(response["active_seconds"], min(92, int(seconds)))
        self.assertTrue(response["expired"])
