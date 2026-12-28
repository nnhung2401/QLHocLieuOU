import time
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from .models import ClassMaterial, Conversation, Enrollment, ForumPost, Level, Material, MaterialPost, Message
from .models import OnlineClass, Subject, Topic, User
from .test_oauth import CLIENTS, Scenario, newclient, person, pw


@override_settings(OAUTH_CLIENTS=CLIENTS)
class DiscussionTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = person(User.LECTURER)
        self.student = person()
        self.course = OnlineClass.objects.create(title="K", teacher=self.teacher, subject=Subject.objects.create(name="M"))
        self.path = f"/classes/{self.course.pk}/"
        self.rooms = self.path + "conversations/"
        self.forum = self.path + "forum/"
        self.join = Enrollment.objects.create(student=self.student, course=self.course, status="ACTIVE")
        topic = Topic.objects.create(name="P", subject=self.course.subject)
        self.doc = Material.objects.create(owner=self.teacher, topic=topic, title="A", type="LECTURE",
                                           level=Level.objects.create(name="Dễ"), file="demo.pdf", access="OPEN")
        self.link = ClassMaterial.objects.create(material=self.doc, course=self.course, position=1, required=False)
        self.posts = f"/materials/{self.doc.pk}/posts/"
        self.sv = self.api(self.student)
        self.gv = self.api(self.teacher)

    def api(self, user, scope="profile.read discussion.read discussion.write"):
        token = self.issue(self.login(user), self.web, scope)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return client

    def post(self, client, url, code=201, **data):
        response = client.post(url, data, format="json")
        self.assertEqual(response.status_code, code, response.content[:160])
        return response.json()

    def room(self):
        room = self.post(self.sv, self.rooms, kind="DIRECT")
        return f"/conversations/{room['id']}/messages/"

    def test_retry_and_parent(self):
        path = self.room()
        self.post(self.sv, path, send_ref="first", content="Xin chào ")
        self.post(self.sv, path, 200, send_ref="first", content=" Xin chào")
        self.post(self.sv, path, send_ref="second", content="Xin chào")
        self.assertEqual(Message.objects.count(), 2)
        root = self.post(self.sv, self.forum, title="A", content="Cũ")
        url = f"/forum/{root['id']}/"
        self.post(self.gv, self.forum, parent_id=root["id"], content="Đã đọc")
        self.sv.patch(url, {"content": "Mới"}, format="json")
        query = {"parent_id": root["id"]}
        self.assertEqual(self.gv.get(self.forum, query).json()["parent"]["content"], "Mới")
        self.sv.delete(url)
        page = self.gv.get(self.forum, query).json()
        self.assertNotIn("content", page["parent"])
        self.assertEqual(page["count"], 1)
        self.post(self.gv, self.forum, 404, parent_id=root["id"], content="Không")

    def test_direct(self):
        path = self.room()
        self.post(self.gv, self.rooms, 200, kind="DIRECT", enrollment_id=self.join.pk)
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(self.gv.get(self.rooms, {"members": 1}).json()["count"], 1)
        self.assertEqual(self.sv.get(self.rooms, {"members": 1}).status_code, 403)
        self.post(self.sv, self.rooms, 400, kind="DIRECT", enrollment_id=self.join.pk)
        msg = dict(send_ref="m-1", content="Xin chào")
        row = self.post(self.sv, path, **msg)
        self.post(self.sv, path, 200, **msg)
        self.post(self.sv, path, 409, send_ref="m-1", content="khác")
        self.post(self.gv, path, **msg)
        self.post(self.sv, path, 400, sender=self.teacher.pk, **msg)
        url = f"/messages/{row['id']}/"
        self.assertEqual(self.gv.delete(url).status_code, 404)
        self.assertEqual(self.sv.delete(url).status_code, 204)
        self.assertEqual(self.gv.get(path).json()["results"][1], {"id": row["id"], "active": False})
        self.post(self.sv, path, 409, **msg)

    def test_group(self):
        other = person()
        third = person()
        member = Enrollment.objects.create(student=other, course=self.course, status="PENDING")
        Enrollment.objects.create(student=third, course=self.course, status="ACTIVE")
        data = dict(title="Nhóm A", kind="GROUP", enrollment_ids=[self.join.pk, member.pk])
        self.post(self.sv, self.rooms, 403, **data)
        self.post(self.gv, self.rooms, 400, **data)
        member.status = "ACTIVE"
        member.save()
        group = self.post(self.gv, self.rooms, **data)
        self.post(self.gv, self.rooms, 400, **data)
        path = f"/conversations/{group['id']}/messages/"
        self.assertEqual(self.api(other).get(path).status_code, 200)
        outsider = self.api(third)
        self.assertEqual(outsider.get(self.rooms).json()["count"], 0)
        self.assertEqual(outsider.get(path).status_code, 404)
        self.post(outsider, path, 404, send_ref="a", content="x")
        self.assertEqual(self.api(person(User.LECTURER)).get(self.rooms).status_code, 404)

    def test_parallel(self):
        create = lambda: self.sv.post(self.rooms, {"kind": "DIRECT"}, format="json").status_code
        self.assertEqual(sorted(self.together(create, create)), [200, 201])
        path = f"/conversations/{Conversation.objects.get().pk}/messages/"
        send = lambda: self.sv.post(path, {"send_ref": "r", "content": "x"}, format="json").status_code
        self.assertEqual(sorted(self.together(send, send)), [200, 201])
        self.assertEqual(Message.objects.count(), 1)

    def test_rollback(self):
        with patch("learning.serializers.ConversationSerializer.to_representation", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.sv.post(self.rooms, {"kind": "DIRECT"}, format="json")
        self.assertFalse(Conversation.objects.exists())
        self.assertFalse(Conversation.members.through.objects.exists())

    def test_rights(self):
        path = self.room()
        self.assertEqual(APIClient().get(path).status_code, 401)
        self.assertEqual(self.api(person(), "profile.read").get(path).status_code, 403)
        limited = self.api(person(), "profile.read discussion.read")
        self.post(limited, self.forum, 403, content="x", title="Y")
        self.join.status = "PENDING"
        self.join.save()
        for url in [path, self.forum, self.rooms]:
            self.assertEqual(self.sv.get(url).status_code, 404)
        self.assertEqual(self.sv.get(self.posts, {"course_id": self.course.pk}).status_code, 404)
        self.course.active = False
        self.course.save()
        self.assertEqual(self.gv.get(path).status_code, 404)
        self.student.is_active = False
        self.student.save()
        self.assertIn(self.sv.get(self.posts).status_code, [401, 403])

    def test_forum(self):
        top = self.post(self.sv, self.forum, title="T", content="A")
        reply = self.post(self.gv, self.forum, parent_id=top["id"], content="B")
        self.post(self.gv, self.forum, 404, parent_id=reply["id"], content="C")
        path = f"/forum/{top['id']}/"
        self.assertEqual(self.gv.delete(path).status_code, 404)
        self.assertEqual(self.sv.patch(path, {"content": "edited"}, format="json").status_code, 200)
        self.assertEqual(self.sv.delete(path).status_code, 204)
        self.assertNotContains(self.gv.get(self.forum), "edited")
        self.assertEqual(self.gv.get(self.forum, {"parent_id": top["id"]}).json()["count"], 1)
        self.post(self.gv, self.forum, 404, parent_id=top["id"], content="x")
        self.assertEqual(self.sv.patch(path, {"content": "x"}, format="json").status_code, 404)

    def test_note(self):
        note = self.post(self.sv, self.posts, kind="NOTE", content="Riêng", anchor="3")
        self.assertEqual(note["visibility"], "PRIVATE")
        path = f"/posts/{note['id']}/"
        self.assertEqual(self.gv.get(self.posts, {"kind": "NOTE"}).json()["count"], 0)
        self.assertEqual(self.gv.delete(path).status_code, 404)
        args = {"kind": "NOTE", "course_id": self.course.pk}
        share = {"visibility": "CLASS", "course_id": self.course.pk}
        self.assertEqual(self.sv.patch(path, share, format="json").status_code, 200)
        self.assertEqual(self.gv.get(self.posts, args).json()["count"], 1)
        self.assertEqual(self.sv.patch(path, {"visibility": "PRIVATE"}, format="json").status_code, 200)
        self.assertEqual(self.gv.get(self.posts, args).json()["count"], 0)
        self.assertEqual(self.sv.get(self.posts, args).json()["count"], 1)
        self.assertEqual(self.sv.patch(path, share, format="json").status_code, 400)
        self.assertEqual(self.sv.patch(path, {"anchor": "4", "content": "Sửa"}, format="json").status_code, 200)
        self.link.active = False
        self.link.save()
        self.assertEqual(self.sv.get(self.posts, args).status_code, 404)
        self.assertEqual(self.sv.delete(path).status_code, 404)

    def test_private_access_loss(self):
        args = {"kind": "NOTE", "course_id": self.course.pk}
        row = self.post(self.sv, self.posts, **args, content="Riêng", anchor="3")
        self.join.status = "PENDING"
        self.join.save()
        self.assertEqual(self.sv.get(self.posts, args).status_code, 404)
        self.assertEqual(self.gv.get(self.posts, args).json()["count"], 0)
        self.join.status = "ACTIVE"
        self.join.save()
        self.assertEqual(self.sv.get(self.posts, args).json()["results"][0]["id"], row["id"])

    def test_comment(self):
        for text in ["", "  ", "a" * 4001]:
            self.post(self.sv, self.posts, 400, kind="COMMENT", content=text)
        self.post(self.sv, self.posts, 400, kind="COMMENT", content="x", author=self.teacher.pk)
        row = self.post(self.sv, self.posts, kind="COMMENT", content="Tiếng Việt\nxin chào")
        path = f"/posts/{row['id']}/"
        self.assertEqual(self.gv.patch(path, {"content": "x"}, format="json").status_code, 404)
        self.post(self.gv, self.posts, kind="COMMENT", content="mới")
        self.assertEqual(self.sv.get(self.posts).json()["results"][0]["content"], "mới")
        self.assertEqual(self.sv.delete(path).status_code, 204)
        Material.objects.filter(pk=self.doc.pk).update(active=False)
        self.assertEqual(self.sv.get(self.posts).status_code, 404)

    def test_questions(self):
        for value in ("0", "-1", "1.1", [], True):
            self.post(self.sv, self.posts, 400, kind="QUESTION", anchor=value, content="?")
        Material.objects.filter(pk=self.doc.pk).update(type="VIDEO", access="CLASS")
        args = {"course_id": self.course.pk}
        self.assertEqual(self.sv.get(self.posts).status_code, 404)
        q = self.post(self.sv, self.posts, kind="QUESTION", anchor="30", content="Hỏi", **args)
        answer = dict(kind="ANSWER", content="Đáp", parent_id=q["id"])
        self.post(self.sv, self.posts, 403, **answer, **args)
        self.assertEqual(self.post(self.gv, self.posts, **answer, **args)["anchor"], "30")
        other = OnlineClass.objects.create(title="L", teacher=self.teacher, subject=self.course.subject)
        ClassMaterial.objects.create(material=self.doc, course=other, position=1, required=False)
        self.post(self.gv, self.posts, 404, course_id=other.pk, **answer)
        self.assertEqual(self.sv.delete(f"/posts/{q['id']}/").status_code, 204)
        self.post(self.gv, self.posts, 404, **answer, **args)
        self.assertEqual(self.gv.get(self.posts, {**args, "parent_id": q["id"]}).json()["count"], 1)

    def test_admin(self):
        path = self.room()
        self.post(self.sv, path, send_ref="m", content="private-chat")
        self.post(self.sv, self.posts, kind="NOTE", anchor="2", content="private-note")
        admin = self.manager()
        for name in ("message", "materialpost", "conversation", "forumpost"):
            response = admin.get("/admin/learning/" + name + "/", secure=True)
            self.assertNotContains(response, "private-chat")
            self.assertNotContains(response, "private-note")

    def test_queries(self):
        path = self.room()
        room = Conversation.objects.get()
        totals = {}
        for n in range(1, 28):
            Message.objects.create(room=room, sender=self.student, content="a", send_ref=str(n))
            ForumPost.objects.create(course=self.course, author=self.student, title="F", content="b")
            MaterialPost.objects.create(material=self.doc, author=self.student, kind="COMMENT", content="c",
                                        visibility="MATERIAL")
            group = Conversation.objects.create(course=self.course, kind="GROUP", title=str(n))
            group.members.add(self.student, self.teacher)
            if n in (1, 20, 27):
                for url in (path, self.rooms, self.posts, self.forum):
                    start = time.perf_counter()
                    with CaptureQueriesContext(connection) as queries:
                        response = self.sv.get(url)
                    self.assertEqual(response.status_code, 200)
                    print("query", url, n, len(queries), round(1000 * (time.perf_counter() - start)), len(response.content))
                    self.assertLessEqual(len(queries), totals.setdefault(url, len(queries)))
        data = self.sv.get(path).json()["results"]
        last = data[-1]["id"]
        self.assertEqual(len(self.sv.get(path, {"before_id": last}).json()["results"]), 7)
        self.assertEqual(len(self.sv.get(path, {"after_id": last}).json()["results"]), 19)

    def test_cross_context(self):
        other = person(User.LECTURER)
        api = self.api(other)
        q = self.post(self.sv, self.posts, kind="QUESTION", anchor="1", content="A?")
        answer = dict(kind="ANSWER", parent_id=q["id"], content="A")
        self.post(api, self.posts, 403, **answer)
        self.post(self.gv, self.posts, **answer)
        other_doc = Material.objects.create(owner=self.teacher, topic=self.doc.topic, level=self.doc.level,
                                            type="LECTURE", title="B", file="b.pdf", access="OPEN")
        self.post(self.gv, f"/materials/{other_doc.pk}/posts/", 404, **answer)
        self.post(self.sv, self.posts, 400, kind="NOTE", content="x", anchor="2", visibility="MATERIAL")
        self.post(self.sv, self.posts, 400, kind="COMMENT", content="x", visibility="CLASS")
        self.post(self.gv, self.posts, 403, kind="QUESTION", content="x", anchor="1")
        self.post(self.gv, self.posts, 403, kind="NOTE", content="x", anchor="1")
        self.post(self.sv, self.posts, 400, kind="COMMENT", content="x", parent_id=q["id"])

    def test_loss(self):
        path = self.room()
        self.post(self.gv, path, content="Đã gửi", send_ref="m")
        self.join.delete()
        self.assertEqual(self.sv.get(path).status_code, 404)
        self.post(self.sv, path, 404, content="x", send_ref="m")
        Conversation.objects.update(active=False)
        self.assertEqual(self.gv.get(path).status_code, 404)
        self.assertEqual(self.gv.get(self.rooms).json()["count"], 0)
        self.assertEqual(Message.objects.count(), 1)

    def test_limited_staff(self):
        manager = person(User.ADMIN)
        client = newclient()
        self.assertTrue(client.login(username=manager.username, password=pw))
        for name in ("message", "conversation", "forumpost", "materialpost"):
            self.assertEqual(client.get("/admin/learning/" + name + "/", secure=True).status_code, 403)
