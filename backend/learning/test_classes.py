import tempfile
import time
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from .models import ClassMaterial, Enrollment, Level, Material, OnlineClass, Subject, Topic, User
from .test_materials import fixture
from .test_oauth import CLIENTS, Scenario, person
from .tests import image_file


@override_settings(OAUTH_CLIENTS=CLIENTS)
class ClassTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(PRIVATE_ROOT=self.enterContext(tempfile.TemporaryDirectory())))
        self.teacher = person(User.LECTURER)
        self.student = person()
        self.gv = self.client_for(self.teacher)
        self.sv = self.client_for(self.student)
        self.subject = Subject.objects.create(name="Kỹ thuật")
        self.other = Subject.objects.create(name="Ngoại ngữ")
        self.topic = Topic.objects.create(subject=self.subject, name="A")
        self.topic2 = Topic.objects.create(subject=self.other, name="B")
        self.level = Level.objects.create(name="Dễ")
        self.level2 = Level.objects.create(name="Khó")
        self.course = self.make_course("L", 0)
        self.paid = self.make_course("F", 850000)
        self.private = self.make_material("Tài liệu Việt")
        self.public = self.make_material("Giáo trình", "OPEN")

    def client_for(self, user, scope=None):
        if not scope:
            scope = "profile.read material.read class.read " + (
                "class.write material.write" if user.role == User.LECTURER else "class.enroll")
        token = self.issue(self.login(user), self.web, scope)
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def make_course(self, title, fee):
        data = {"title": title, "fee": fee, "subject_id": self.subject.pk}
        response = self.gv.post("/classes/", data, format="json")
        self.assertEqual(response.status_code, 201)
        return "/classes/%s/" % response.json()["id"]

    def make_material(self, title, access="CLASS"):
        return Material.objects.create(title=title, access=access, topic=self.topic, owner=self.teacher,
                                       type="LECTURE", file=fixture(), cover=image_file(), level=self.level)

    def set_route(self, path, docs, tag=None):
        if tag is None:
            tag = self.gv.get(path)["ETag"]
        return self.gv.put(path + "materials/", [{"material_id": d.pk, "required": d.source != "OU"} for d in docs],
                           format="json", HTTP_IF_MATCH=tag)

    def test_filters(self):
        path = "/materials/"
        self.assertEqual(self.sv.get(path, {"q": "   "}).json()["count"], 1)
        data = dict(q="  Giáo  trình ", subject_id=self.subject.pk, level_id=self.level.pk, topic_id=self.topic.pk)
        self.assertEqual(self.sv.get(path, data).json()["count"], 1)
        for key, value in (("q", "Không có"), ("topic_id", self.topic2.pk), ("level_id", self.level2.pk)):
            self.assertEqual(self.sv.get(path, {**data, key: value}).json()["count"], 0)
        for args in ({"page": 0}, {"course_id": "x"}, {"search": "x"}, {"level_id": -1}, {"mine": "yes"}):
            self.assertEqual(self.sv.get(path, args).status_code, 400)
        self.assertEqual(self.sv.get(path + "?q=a&q=b").status_code, 400)
        self.assertEqual(self.sv.get(path, {"q": "Tài liệu Việt"}).json()["count"], 0)
        self.assertEqual(self.gv.get(path, {"mine": 1}).json()["count"], 2)

    def test_context(self):
        another = self.make_course("K", 0)
        for path in (another, self.course):
            self.assertEqual(self.set_route(path, [self.private, self.public]).status_code, 200)
        url = f"/materials/{self.private.pk}/"
        key = self.course.split("/")[2]
        args = {"course_id": key}
        self.assertNotIn("materials", self.sv.get(self.course).json())
        self.assertEqual(self.sv.get("/materials/", args).json()["count"], 0)
        self.assertEqual(self.sv.get(f"/materials/{self.public.pk}/", args).status_code, 404)
        for path in (another, self.course):
            self.assertEqual(self.sv.post(path + "enroll/").status_code, 201)
        self.assertEqual(len(self.sv.get(self.course).json()["materials"]), 2)
        rows = self.sv.get("/materials/").json()
        self.assertEqual(rows["count"], 2)
        self.assertEqual(len(rows["results"][1]["courses"]), 2)
        for suffix in ("", "content/", "cover/"):
            self.assertEqual(self.sv.get(url + suffix).status_code, 404)
            response = self.sv.get(url + suffix, args)
            self.assertEqual(response.status_code, 200)
            if suffix:
                self.assertTrue(b"".join(response.streaming_content))
            self.assertEqual(self.sv.get(url + suffix, {"course_id": self.paid.split("/")[2]}).status_code, 404)
        Enrollment.objects.filter(course_id=key).update(status="PENDING")
        for suffix in ("", "content/", "cover/"):
            self.assertEqual(self.sv.get(url + suffix, args).status_code, 404)
        self.assertEqual(self.sv.get(f"/materials/{self.public.pk}/").status_code, 200)

    def test_pending(self):
        self.assertEqual(self.set_route(self.paid, [self.private]).status_code, 200)
        url = self.paid + "enroll/"
        for fake in ({"status": "ACTIVE"}, {"fee": 0}, {"student_id": self.teacher.pk}):
            self.assertEqual(self.sv.post(url, fake, format="json").status_code, 400)
        self.assertEqual(self.sv.post(url).json()["status"], "PENDING")
        self.assertEqual(self.sv.post(url).status_code, 200)
        self.assertEqual(Enrollment.objects.count(), 1)
        self.assertEqual(self.sv.get("/classes/?mine=1").json()["count"], 1)
        self.assertNotIn("materials", self.sv.get(self.paid).json())
        self.assertEqual(self.sv.get("/materials/", {"course_id": self.paid.split("/")[2]}).json()["count"], 0)
        self.assertEqual(self.set_route(self.course, [self.private]).status_code, 400)
        self.assertEqual(self.gv.patch(self.paid, {"fee": 0}, format="json").status_code, 400)

    def test_create_multipart(self):
        data = {"title": "Thực hành", "fee": "0", "subject_id": self.subject.pk}
        response = self.gv.post("/classes/", data, format="multipart")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["active"])
        url = f"/classes/{response.data['id']}/"
        self.assertEqual(self.sv.get(url).status_code, 200)
        self.assertFalse(self.gv.patch(url, {"active": "false"}, format="multipart").data["active"])
        self.assertFalse(self.gv.patch(url, {"title": "Đổi tên"}, format="multipart").data["active"])

    def test_policy(self):
        other = self.client_for(person(User.LECTURER))
        self.assertEqual(other.patch(self.course, {"title": "x"}).status_code, 404)
        self.assertEqual(other.get(self.course).status_code, 404)
        self.assertEqual(APIClient().get(self.course).status_code, 401)
        self.assertEqual(self.sv.post("/classes/", {}).status_code, 403)
        self.assertEqual(self.sv.patch(self.course, {"fee": 0}).status_code, 403)
        self.assertEqual(self.gv.post(self.course + "enroll/").status_code, 403)
        for args in ({"teacher": self.student.pk}, {"status": "ACTIVE"}, {"fee": -1}, {"fee": "1.2"}):
            self.assertEqual(self.gv.patch(self.course, args, format="json").status_code, 400)
        self.assertEqual(self.gv.patch(self.course, {"title": "Lớp mới", "cover": image_file()}).status_code, 200)
        response = self.sv.get(self.course + "cover/")
        self.assertTrue(b"".join(response.streaming_content))
        self.assertEqual(self.gv.patch(self.course, {"active": False}, format="json").status_code, 200)
        self.assertEqual(self.sv.get(self.course).status_code, 404)
        self.assertEqual(self.sv.post(self.course + "enroll/").status_code, 404)
        self.student.is_active = False
        self.student.save()
        self.assertIn(self.sv.get(self.paid).status_code, (401, 403))

    def test_scope(self):
        old = self.client_for(self.teacher, "profile.read material.read")
        self.assertEqual(old.get("/classes/").status_code, 403)
        limited = self.client_for(self.student, "profile.read class.read")
        self.assertEqual(limited.post(self.course + "enroll/").status_code, 403)
        self.assertEqual(limited.get(self.course).status_code, 200)

    def test_route(self):
        path = self.course
        old = self.gv.get(path)["ETag"]
        self.assertEqual(self.gv.put(path + "materials/", [], format="json").status_code, 428)
        self.assertEqual(self.set_route(path, [self.private, self.private]).status_code, 400)
        self.assertEqual(self.set_route(path, [self.public, self.private]).status_code, 200)
        tag = self.gv.get(path)["ETag"]
        self.assertNotEqual(old, tag)
        self.assertEqual(self.set_route(path, [], old).status_code, 412)
        pk = ClassMaterial.objects.get(material=self.private).pk
        self.assertEqual(self.set_route(path, [self.private, self.public]).status_code, 200)
        self.assertEqual(ClassMaterial.objects.get(pk=pk).position, 1)
        self.assertEqual(self.gv.patch(path, {"subject_id": self.other.pk}).status_code, 400)
        self.assertEqual(self.gv.patch(path, {"fee": 5}).status_code, 400)
        self.assertEqual(self.gv.delete(f"/materials/{self.private.pk}/").status_code, 409)
        self.assertEqual(self.set_route(path, []).status_code, 200)
        self.assertFalse(ClassMaterial.objects.filter(active=True).exists())
        self.assertEqual(self.set_route(path, [self.private]).status_code, 200)
        self.assertTrue(ClassMaterial.objects.get(pk=pk).active)
        self.assertEqual(self.gv.delete(f"/materials/{self.public.pk}/").status_code, 204)
        self.assertEqual(self.set_route(path, [self.public]).status_code, 400)

    def test_rollback(self):
        self.public.topic = self.topic2
        self.public.save()
        self.assertEqual(self.set_route(self.course, [self.public]).status_code, 400)
        self.assertEqual(self.set_route(self.course, [self.private]).status_code, 200)
        old = self.gv.get(self.course)["ETag"]
        with patch.object(ClassMaterial, "save", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                self.set_route(self.course, [], old)
        self.assertEqual(self.gv.get(self.course)["ETag"], old)
        with self.assertRaises(ValidationError):
            self.private.active = False
            self.private.full_clean()

    def test_parallel(self):
        join = lambda: self.sv.post(self.course + "enroll/").status_code
        self.assertEqual(sorted(self.together(join, join)), [200, 201])
        self.assertEqual(Enrollment.objects.count(), 1)
        tag = self.gv.get(self.course)["ETag"]
        jobs = [lambda: self.set_route(self.course, [self.public], tag).status_code,
                lambda: self.set_route(self.course, [self.private], tag).status_code]
        self.assertEqual(sorted(self.together(*jobs)), [200, 412])

    def test_attach_remove(self):
        attach = lambda: self.set_route(self.course, [self.private]).status_code
        remove = lambda: self.gv.delete(f"/materials/{self.private.pk}/").status_code
        self.assertIn(self.together(attach, remove), ([200, 409], [400, 204]))
        self.assertFalse(ClassMaterial.objects.filter(active=True, material__active=False).exists())

    def test_range(self):
        obj = self.make_material("Đoạn phim", "OPEN")
        obj.type = "VIDEO"
        upload = fixture(".mp4")
        expected = upload.read()
        upload.seek(0)
        obj.file = upload
        obj.save()
        path = f"/materials/{obj.pk}/content/"
        for header, start, stop in (("bytes=0-9", 0, 10), ("bytes=-30", 994, 1024), ("bytes=1000-", 1000, 1024)):
            response = self.sv.get(path, HTTP_RANGE=header)
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response["Content-Range"], f"bytes {start}-{stop - 1}/1024")
            self.assertEqual(b"".join(response.streaming_content), expected[start:stop])
        for value in ("bytes=5-4", "bytes=1024-", "bytes=-0", "bytes=1-3,8-9"):
            response = self.sv.get(path, HTTP_RANGE=value)
            self.assertEqual(response.status_code, 416)
            self.assertEqual(response["Content-Range"], "bytes */1024")

    def test_queries(self):
        counts = []
        for total in (1, 20, 27):
            while Material.objects.filter(access="OPEN").count() < total:
                self.make_material("Tên dài " + "ừ" * 420, "OPEN")
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as ctx:
                result = self.sv.get("/materials/?q=").json()
            counts.append(len(ctx))
            print("rows queries milliseconds", total, len(ctx), round((time.perf_counter() - start) * 1000))
            self.assertEqual(result["count"], total)
        self.assertEqual(len(set(counts)), 1)
        self.assertEqual(len(self.sv.get("/materials/?page=2").json()["results"]), 7)
        self.assertEqual(self.sv.get("/materials/?page=3").status_code, 404)

    def test_admin(self):
        admin = self.manager()
        for name in ("onlineclass", "classmaterial", "enrollment"):
            path = "/admin/learning/" + name + "/"
            self.assertEqual(admin.get(path, secure=True).status_code, 200)
            if name != "onlineclass":
                self.assertEqual(admin.get(path + "add/", secure=True).status_code, 403)

