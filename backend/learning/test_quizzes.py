import json
import time
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from .admin import admin_site
from .models import Choice, Enrollment, OnlineClass, Quiz, QuizAnswer, QuizAttempt, Subject, Topic, User
from .test_oauth import CLIENTS, Scenario, person


@override_settings(OAUTH_CLIENTS=CLIENTS)
class QuizTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = person(User.LECTURER)
        self.student = person()
        self.course = OnlineClass.objects.create(title="Lớp", teacher=self.teacher, subject=Subject.objects.create(name="M"))
        self.topics = [Topic.objects.create(name=name, subject=self.course.subject) for name in ["I", "II"]]
        self.enrollment = Enrollment.objects.create(student=self.student, course=self.course, status="ACTIVE")
        self.url = f"/classes/{self.course.pk}/quizzes/"
        self.gv = self.api(self.teacher, "quiz.read quiz.write")
        self.sv = self.api(self.student)

    def api(self, user, scope="quiz.attempt"):
        token = self.issue(self.login(user), self.web, "profile.read " + scope)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return client

    def call(self, method, url, body=None, status=200):
        response = method(url, body, format="json")
        self.assertEqual(response.status_code, status, response.content[:120])
        self.assertNotIn(b"is_correct", response.content)
        return response.json()

    def paper(self, n=2):
        return {"title": "Kiểm tra", "questions": [
            {"topic_id": self.topics[i // 5 % 2].id, "prompt": f"Câu {i + 1}", "position": i + 1,
             "choices": [{"text": "A", "is_correct": i % 2 == 0}, {"text": "B", "is_correct": i % 2 == 1}]}
            for i in range(n)]}

    def create(self, n=2):
        row = self.call(self.gv.post, self.url, self.paper(n), 201)
        self.assertFalse(row["active"])
        self.quiz = f"/quizzes/{row['id']}/"
        self.start = self.quiz + "attempts/"
        self.call(self.gv.patch, self.quiz, {"active": True})

    def begin(self, n=2):
        self.create(n)
        row = self.call(self.sv.post, self.start, {}, 201)
        self.path = f"/attempts/{row['id']}/"
        self.submit = self.path + "submit/"
        self.draft = self.path + "draft/"
        self.answers = [{"question_id": q["id"], "choice_id": q["choices"][i % 2]["id"]}
                        for i, q in enumerate(row["questions"])]
        return dict(version=0, answers=self.answers)

    def test_management(self):
        self.create()
        self.call(self.gv.patch, self.quiz, {"title": "Mới"})
        self.assertEqual(Choice.objects.filter(is_correct=True).count(), 2)
        self.call(self.gv.put, self.quiz, self.paper(4))
        self.assertEqual(len(self.call(self.gv.get, self.quiz)["questions"]), 4)
        self.assertNotIn("questions", self.sv.get(self.url).json()["results"][0])
        self.call(self.sv.post, self.start, {}, 201)
        self.call(self.gv.put, self.quiz, self.paper(), 409)
        self.call(self.gv.patch, self.quiz, {"active": False})
        self.assertEqual(self.sv.get(self.url).json()["count"], 1)
        self.call(self.sv.post, self.start, {})
        self.assertFalse(admin_site.is_registered(QuizAnswer))
        self.assertFalse(admin_site.is_registered(Choice))
        self.assertFalse(admin_site._registry[QuizAttempt].has_change_permission(None))

    def test_invalid(self):
        other = Topic.objects.create(name="Khác", subject=Subject.objects.create(name="Khác"))
        for key, value in [("prompt", " "), ("position", 2), ("topic_id", other.id), ("choices", []),
                           ("choices", [{"text": "A", "is_correct": True}]),
                           ("choices", [{"text": "a ", "is_correct": True}, {"text": "A", "is_correct": False}]),
                           ("choices", [{"text": "A"}, {"text": "B"}])]:
            data = self.paper()
            data["questions"][0][key] = value
            self.call(self.gv.post, self.url, data, 400)
        self.call(self.gv.post, self.url, self.paper(0), 400)
        for flag in (True, False):
            data = self.paper()
            for choice in data["questions"][0]["choices"]:
                choice["is_correct"] = flag
            self.call(self.gv.post, self.url, data, 400)
        self.assertFalse(Quiz.objects.exists())

    def test_access(self):
        body = self.begin()
        self.assertEqual(APIClient().get(self.url).status_code, 401)
        self.assertEqual(self.api(person(), "class.read").get(self.url).status_code, 403)
        self.assertEqual(self.api(person(User.LECTURER), "quiz.read").get(self.quiz).status_code, 404)
        other = person()
        client = self.api(other)
        self.assertEqual(client.post(self.start).status_code, 404)
        entry = Enrollment.objects.create(student=other, course=self.course, status="PENDING")
        self.assertEqual(client.get(self.url).status_code, 404)
        entry.status = "ACTIVE"
        entry.save()
        self.assertEqual(client.get(self.path).status_code, 404)
        self.call(client.patch, self.draft, body, 404)
        self.call(client.post, self.submit, body, 404)
        self.call(self.gv.patch, self.quiz, {"active": False})
        self.assertEqual(client.post(self.start).status_code, 404)
        self.assertEqual(client.get(self.url).json()["count"], 0)
        self.enrollment.status = "PENDING"
        self.enrollment.save()
        self.call(self.sv.patch, self.draft, body, 404)
        self.enrollment.status = "ACTIVE"
        self.enrollment.save()
        OnlineClass.objects.update(active=False)
        self.call(self.sv.post, self.submit, body, 404)
        self.assertEqual(self.sv.get(self.path).status_code, 404)

    def test_draft(self):
        data = self.begin()
        other = self.api(self.student)
        self.assertEqual(self.call(self.sv.patch, self.draft, data), {"version": 1})
        self.call(other.patch, self.draft, data, 409)
        row = self.call(other.get, self.path)
        self.assertNotIn("total_score", row)
        self.assertCountEqual(row["answers"], data["answers"])
        first = self.answers[0]
        first["choice_id"] = Choice.objects.filter(question_id=first["question_id"], is_correct=False).get().pk
        self.call(other.patch, self.draft, dict(version=1, answers=[first]))
        self.assertEqual(QuizAnswer.objects.count(), 2)
        first["choice_id"] = None
        self.call(self.sv.patch, self.draft, dict(version=2, answers=[first]))
        self.assertCountEqual(self.call(self.sv.post, self.start, {})["answers"], self.answers)
        self.call(self.sv.post, self.submit, data, 409)
        data["version"] = 3
        result = self.call(self.sv.post, self.submit, data)
        self.assertEqual(result["total_score"], "5.00")
        self.assertNotIn("answers", result)
        self.call(other.patch, self.draft, data, 409)
        self.assertEqual(self.call(other.post, self.submit, {}), result)
        self.assertEqual(self.call(self.sv.get, self.path), result)

    def test_scope_and_owner(self):
        data = self.begin()
        self.assertEqual(self.sv.get(self.quiz).status_code, 403)
        self.assertEqual(self.gv.get(self.path).status_code, 403)
        self.call(self.sv.post, self.submit, data)
        other = person()
        Enrollment.objects.create(student=other, course=self.course, status="ACTIVE")
        client = self.api(other)
        self.assertEqual(client.get(self.path).status_code, 404)
        self.call(client.post, self.submit, data, 404)
        self.call(self.sv.post, self.start, {})
        self.assertEqual(QuizAttempt.objects.count(), 1)

    def test_closed_history(self):
        data = self.begin()
        path = self.path
        result = self.call(self.sv.post, self.submit, data)
        self.begin()
        OnlineClass.objects.update(active=False)
        self.assertEqual(self.call(self.sv.get, path), result)
        self.assertIn("no-store", self.sv.get(path)["Cache-Control"])
        self.assertEqual(self.sv.get(self.path).status_code, 404)
        self.call(self.sv.patch, self.draft, data, 404)
        self.call(self.sv.post, path + "submit/", data, 404)
        self.assertEqual(self.api(person()).get(path).status_code, 404)

    def test_stale_draft(self):
        data = self.begin()
        second = self.api(self.student)
        send = lambda client: client.patch(self.draft, data, format="json").status_code
        codes = self.together(lambda: send(self.sv), lambda: send(second))
        self.assertEqual(sorted(codes), [200, 409])
        data.update(version=1, answers=[])
        result = self.call(self.sv.post, self.submit, data)
        self.assertEqual(result["total_score"], "0.00")
        self.assertEqual(QuizAnswer.objects.filter(choice=None).count(), 2)
        self.assertEqual(send(second), 409)

    def test_foreign_answers(self):
        self.begin()
        a, b = self.answers
        self.create()
        foreign = Choice.objects.last()
        for rows in [[a, a], [dict(a, choice_id=b["choice_id"])], [dict(a, question_id=foreign.question_id)],
                     [dict(a, choice_id=-1)], [dict(a, question_id=True)], [dict(a, choice_id="1")],
                     [dict(a, total_score=10)], [None], "A"]:
            for method, path in [(self.sv.patch, self.draft), (self.sv.post, self.submit)]:
                self.call(method, path, dict(version=0, answers=rows), 400)
        self.assertFalse(QuizAnswer.objects.exists())

    def test_scores(self):
        for n, right, expected in [(2, 0, "0.00"), (2, 2, "10.00"), (3, 1, "3.33"), (3, 2, "6.67"),
                                   (9, 7, "7.78"), (10, 7, "7.00")]:
            data = self.begin(n)
            if n == 10:
                wrong = self.answers[2]
                wrong["choice_id"] = Choice.objects.get(question_id=wrong["question_id"], is_correct=False).pk
                data["answers"] = self.answers[:3] + self.answers[5:]
            else:
                data["answers"] = self.answers[:right]
            result = self.call(self.sv.post, self.submit, data)
            self.assertEqual(result["total_score"], expected)
            self.assertEqual(result["correct"], right)
            self.assertEqual(QuizAnswer.objects.filter(attempt_id=result["id"]).count(), n)
            if n == 10:
                self.assertEqual(sorted(t["percent"] for t in result["topics"]), [40, 100])
                self.assertEqual(QuizAnswer.objects.filter(attempt_id=result["id"], choice=None).count(), 2)

    def test_thresholds(self):
        for n, k, level in [(2, 1, "Đang củng cố"), (5, 4, "Điểm mạnh"), (101, 50, "Cần cải thiện"),
                            (101, 80, "Đang củng cố"), (101, 81, "Điểm mạnh")]:
            paper = self.paper(n)
            for q in paper["questions"]:
                q["topic_id"] = self.topics[0].id
            pk = self.call(self.gv.post, self.url, paper, 201)["id"]
            self.call(self.gv.patch, f"/quizzes/{pk}/", {"active": True})
            row = self.call(self.sv.post, f"/quizzes/{pk}/attempts/", {}, 201)
            answers = [{"question_id": q["id"], "choice_id": q["choices"][i % 2]["id"]}
                       for i, q in enumerate(row["questions"][:k])]
            result = self.call(self.sv.post, f"/attempts/{row['id']}/submit/", dict(version=0, answers=answers))
            self.assertEqual(result["topics"][0]["level"], level)

    def test_concurrent(self):
        self.create()
        start = lambda: self.sv.post(self.start, {}, format="json").status_code
        self.assertEqual(sorted(self.together(start, start)), [200, 201])
        self.assertEqual(QuizAttempt.objects.count(), 1)
        data = self.begin()
        save = lambda: self.sv.patch(self.draft, data, format="json").status_code
        submit = lambda: self.sv.post(self.submit, data, format="json").status_code
        self.assertEqual(sorted(self.together(save, submit)), [200, 409])
        data["version"] = QuizAttempt.objects.last().version
        self.assertEqual(self.together(submit, submit), [200, 200])
        self.assertEqual(QuizAnswer.objects.count(), 2)
        self.create()
        update = lambda: self.gv.put(self.quiz, self.paper(4), format="json").status_code
        self.assertIn(self.together(start, update), [[201, 200], [201, 409]])

    def test_double_submit(self):
        data = self.begin()
        send = lambda: self.sv.post(self.submit, data, format="json").json()
        a, b = self.together(send, send)
        self.assertEqual(a, b)
        self.assertEqual(a["total_score"], "10.00")
        self.assertEqual(QuizAnswer.objects.count(), 2)

    def test_rollback(self):
        data = self.begin()
        self.call(self.sv.patch, self.draft, data)
        with patch("learning.models.QuizAttempt.save", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.sv.post(self.submit, {"version": 1, "answers": []}, format="json")
        self.assertIsNone(QuizAttempt.objects.get().submitted_at)
        self.assertEqual(QuizAnswer.objects.filter(choice=None).count(), 0)

    def test_queries(self):
        def measure(name, method, path, data=None, code=200):
            with CaptureQueriesContext(connection) as sql:
                start = time.perf_counter()
                row = self.call(method, path, data, code)
                print(name, len(sql), round((time.perf_counter() - start) * 1000))
            return row, len(sql)
        counts = []
        for n in [2, 100]:
            self.create(n)
            if n == 100:
                Quiz.objects.bulk_create([Quiz(course=self.course, title=str(i)) for i in range(18)])
            _, a = measure("list", self.gv.get, self.url)
            row, b = measure("start", self.sv.post, self.start, {}, 201)
            url = f"/attempts/{row['id']}/"
            draft = [{"question_id": q["id"], "choice_id": q["choices"][0]["id"]} for q in row["questions"]]
            _, c = measure("draft", self.sv.patch, url + "draft/", {"version": 0, "answers": draft})
            _, d = measure("submit", self.sv.post, url + "submit/", {"version": 1, "answers": []})
            _, e = measure("result", self.sv.get, url)
            counts.append([a, b, c, d, e])
        self.assertEqual(*counts)


    def test_delta(self):
        for size in (2, 20, 100):
            data = self.begin(size)
            for version, rows in enumerate((self.answers, self.answers[:1])):
                if version:
                    rows = [dict(rows[0], choice_id=None)]
                data = dict(version=version, answers=rows)
                with CaptureQueriesContext(connection) as sql:
                    start = time.perf_counter()
                    self.call(self.sv.patch, self.draft, data)
                print("delta", size, len(rows), len(json.dumps(data, separators=(",", ":"))), len(sql),
                      round(1000 * (time.perf_counter() - start), 2))
            self.assertEqual(QuizAnswer.objects.filter(attempt_id=self.path.split("/")[2],
                                                       choice__isnull=False).count(), size - 1)
