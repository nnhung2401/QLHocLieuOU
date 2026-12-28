import tempfile
import time
import tracemalloc
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from cloudinary import CloudinaryImage
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import AccessToken
from rest_framework.test import APIClient

from .material_files import LIMITS, MIB, PrivateStorage, validate_upload
from .models import Level, Material, Subject, Topic, User
from .serializers import remove_previous
from .test_oauth import CLIENTS, Scenario, account, after, person, refresh, revoke
from .tests import configure_upload, image_file

READ = "profile.read material.read"
WRITE = READ + " material.write"


def fixture(ext=".pdf", size=1024):
    if ext == ".pdf":
        body = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
        tail = b"\nxref\n0 1\n0000000000 65535 f \ntrailer\n<< /Size 1 >>\nstartxref\n0\n%%EOF"
        data = body.ljust(size - len(tail)) + tail
    elif ext == ".mp4":
        body = b"\0\0\0\x10ftypisom0000\0\0\0\x10moov\0\0\0\x08mvhd"
        data = (body + (size - len(body)).to_bytes(4, "big") + b"mdat").ljust(size, b"\0")
    elif ext in (".png", ".jpg", ".jpeg"):
        data = image_file("PNG" if ext == ".png" else "JPEG", size).read()
    else:
        doc = ext == ".docx"
        main = "word/document.xml" if doc else "ppt/presentation.xml"
        kind = "wordprocessingml.document" if doc else "presentationml.presentation"
        tag = "document" if doc else "presentation"
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_STORED) as archive:
            archive.writestr("[Content_Types].xml", f'<Types><Override PartName="/{main}" '
                             f'ContentType="application/vnd.openxmlformats-officedocument.{kind}.main+xml"/></Types>')
            archive.writestr(main, f'<{tag} xmlns="http://schemas.openxmlformats.org/{kind.split(".")[0]}/2006/main"/>')
            archive.writestr("_rels/.rels", f'<Relationships><Relationship Target="{main}" '
                             'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/>'
                             '</Relationships>')
            archive.writestr("padding", b" " * max(0, size - buffer.tell() - 370))
            archive.comment = b" " * (size - buffer.tell() - sum(46 + len(i.filename) for i in archive.infolist()) - 22)
        data = buffer.getvalue()
    return SimpleUploadedFile("Tài liệu tiếng Việt" + ext, data, LIMITS[ext][1])


class UploadTests(SimpleTestCase):
    def test_boundaries(self):
        for ext, (limit, mime) in LIMITS.items():
            cover = mime.startswith("image/")
            for delta in (-1, 0, 1):
                with self.subTest(ext=ext, delta=delta):
                    size = limit * MIB + delta
                    file = fixture(ext, size)
                    self.assertEqual(file.size, size)
                    if delta > 0:
                        with self.assertRaises(ValidationError):
                            validate_upload(file, cover)
                    else:
                        validate_upload(file, cover)
            for body in (b"", b"not a file"):
                with self.assertRaises(ValidationError):
                    validate_upload(SimpleUploadedFile("test" + ext, body, mime), cover)

    def test_names_and_content(self):
        for name in ("x.exe", "a" * 201 + ".pdf", None):
            file = fixture()
            file.name = name
            with self.assertRaises(ValidationError):
                validate_upload(file)
        file = fixture()
        file.content_type = "video/mp4"
        with self.assertRaises(ValidationError):
            validate_upload(file)
        with self.assertRaises(ValidationError):
            validate_upload(fixture(".jpg"))
        for bad in ("word/vbaProject.bin", "../escape", "program.exe"):
            file = fixture(".docx")
            with ZipFile(file.file, "a") as archive:
                archive.writestr(bad, "test")
            with self.assertRaises(ValidationError):
                validate_upload(file)


@override_settings(OAUTH_CLIENTS=CLIENTS)
class MaterialTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(PRIVATE_ROOT=str(self.folder)))
        self.subject = Subject.objects.create(name="Môn thử")
        self.topic = Topic.objects.create(name="Chủ đề", subject=self.subject)
        self.level = Level.objects.create(name="Cơ bản")
        self.owner = person(User.LECTURER)
        self.token = self.issue(self.login(self.owner), self.web, WRITE)
        self.api = self.client_for(self.token)
        self.fields = dict(title="Tài liệu", topic_id=self.topic.pk, level_id=self.level.pk,
                           type="LECTURE", access="OPEN")

    def client_for(self, token):
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def create(self, **values):
        data = dict(self.fields, file=fixture())
        data.update(values)
        response = self.api.post("/materials/", data, format="multipart")
        self.assertEqual(response.status_code, 201, response.content[:160])
        self.assertNotIn("file", response.json())
        return "/materials/%s/" % response.json()["id"]

    def test_catalogs(self):
        self.assertEqual(self.api.get("/subjects/").json()[0]["id"], self.subject.pk)
        self.assertEqual(self.api.get("/levels/").status_code, 200)
        self.assertEqual(self.api.get("/topics/").status_code, 400)
        self.assertEqual(self.api.get("/topics/?subject_id=0").status_code, 400)
        topics = self.api.get(f"/topics/?subject_id={self.subject.pk}").json()
        self.assertEqual(topics[0]["subject_id"], self.subject.pk)
        with self.assertRaises(ValidationError):
            Topic(name=self.topic.name, subject=self.subject).full_clean()
        self.create()
        self.topic.subject = Subject.objects.create(name="Khác")
        with self.assertRaises(ValidationError):
            self.topic.full_clean()
        for obj in (self.level, self.subject, self.topic):
            obj.active = False
            with self.assertRaises(ValidationError):
                obj.full_clean()

    def test_roles(self):
        private = self.create(access="CLASS")
        public = self.create(cover=image_file())
        for role in (User.STUDENT, User.LECTURER):
            u = person(role)
            api = self.client_for(self.issue(self.login(u), self.web, WRITE))
            self.assertEqual(api.get("/materials/").json()["count"], 1)
            self.assertEqual(api.get(public).status_code, 200)
            cover = api.get(public + "cover/")
            self.assertEqual(cover.status_code, 200)
            self.assertTrue(b"".join(cover.streaming_content).startswith(b"\x89PNG"))
            for url in (private, private + "content/"):
                self.assertEqual(api.get(url).status_code, 404)
            self.assertIn(api.patch(public, {"title": "x"}).status_code, (403, 404))
            self.assertIn(api.delete(private).status_code, (403, 404))
            if role == User.STUDENT:
                self.assertEqual(api.post("/materials/", self.fields).status_code, 403)
            u.is_active = False
            u.save()
            self.assertIn(api.get(public).status_code, (401, 403))
        self.assertEqual(APIClient().get(public).status_code, 401)
        self.assertIn(self.api.get(public + "?access_token=invalid").status_code, (401, 403))

    def test_scopes(self):
        for scopes in ("profile.read", READ):
            api = self.client_for(self.issue(self.login(self.owner), self.web, scopes))
            self.assertEqual(api.get("/materials/").status_code, 403 if scopes == "profile.read" else 200)
            self.assertEqual(api.post("/materials/", self.fields).status_code, 403)
        self.owner.role = User.STUDENT
        self.owner.save()
        self.assertIn(self.api.post("/materials/", self.fields).status_code, (401, 403))

    def test_expiry(self):
        token = self.issue(self.login(self.owner, self.android), self.android, WRITE)
        api = self.client_for(token)
        access = AccessToken.objects.get(token=token["access_token"])
        access.expires = after(timezone.now(), 1)
        access.save()
        self.assertEqual(api.get("/materials/").status_code, 200)
        time.sleep(1.1)
        self.assertIn(api.get("/materials/").status_code, (401, 403))
        code, rotated = refresh(self.android, token["refresh_token"])
        self.assertEqual(code, 200)
        self.assertIn("material.write", rotated["scope"])
        api = self.client_for(rotated)
        self.assertEqual(api.get("/materials/").status_code, 200)
        revoke(self.android, rotated["refresh_token"])
        self.assertIn(api.get("/materials/").status_code, (401, 403))

    def test_invalid(self):
        for change in ({"owner": 3}, {"role": "ADMIN"}, {"subject_id": 123}, {"level_id": 0},
                       {"topic_id": 0}, {"type": "VIDEO"}, {"title": " "},
                       {"external_url": "https://example.org/"}):
            data = dict(self.fields, file=fixture())
            data.update(change)
            self.assertEqual(self.api.post("/materials/", data).status_code, 400)
        self.assertFalse(Material.objects.exists())
        self.assertFalse(list(self.folder.iterdir()))

    def test_link(self):
        data = dict(self.fields, external_url="https://example.org/")
        self.assertEqual(self.api.post("/materials/", dict(data, access="CLASS")).status_code, 400)
        response = self.api.post("/materials/", data)
        self.assertEqual(response.status_code, 201)
        url = "/materials/%s/" % response.json()["id"]
        self.assertEqual(self.api.get(url + "content/").json()["url"], data["external_url"])
        self.assertEqual(self.api.patch(url, {"file": fixture()}).status_code, 400)

    def test_replace_remove(self):
        url = self.create()
        old = Material.objects.get().file.path
        self.assertEqual(self.api.patch(url, {"file": fixture(size=2048)}).status_code, 200)
        self.assertFalse(Path(old).exists())
        stream = self.api.get(url + "content/")
        self.assertEqual(len(b"".join(stream.streaming_content)), 2048)
        self.assertEqual(self.api.delete(url).status_code, 204)
        self.assertFalse(Material.objects.get().active)
        self.assertEqual(self.api.get(url + "content/").status_code, 404)
        self.assertEqual(self.api.get(url).status_code, 404)
        self.assertEqual(self.api.get("/materials/").json()["count"], 0)

    def test_rollback(self):
        url = self.create()
        old = list(self.folder.iterdir())
        with patch.object(Material, "save_base", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                self.api.patch(url, {"file": fixture()})
        self.assertEqual(list(self.folder.iterdir()), old)
        with patch.object(PrivateStorage, "save", side_effect=OSError):
            with self.assertRaises(OSError):
                self.api.patch(url, {"file": fixture()})
        self.assertEqual(list(self.folder.iterdir()), old)

    def test_parallel(self):
        url = self.create()
        def replace():
            return self.client_for(self.token).patch(url, {"file": fixture()}).status_code

        def read():
            result = self.client_for(self.token).get(url + "content/")
            return len(b"".join(result.streaming_content))

        self.assertEqual(self.together(replace, replace), [200, 200])
        self.assertEqual(len(list(self.folder.iterdir())), 1)
        self.assertEqual(self.together(read, read), [1024, 1024])

    def test_queries(self):
        self.create()
        with CaptureQueriesContext(connection) as one:
            self.api.get("/materials/").json()
        for _ in range(19):
            self.create()
        start = time.perf_counter()
        with CaptureQueriesContext(connection) as many:
            self.assertEqual(len(self.api.get("/materials/").json()["results"]), 20)
        print("materials 1/20 queries", len(one), len(many), "ms", round(1000 * (time.perf_counter() - start)),
              "bytes", sum(p.stat().st_size for p in self.folder.iterdir()))
        self.assertEqual(len(one), len(many))

    def test_admin(self):
        admin = self.manager()
        path = "/admin/learning/"
        for model in ("subject", "level", "topic", "material"):
            self.assertEqual(admin.get(path + model + "/", secure=True).status_code, 200)
        self.create()
        for name, obj in (("topic", self.topic), ("level", self.level), ("subject", self.subject)):
            url = path + name + f"/{obj.pk}/"
            self.assertEqual(admin.get(url + "delete/", secure=True).status_code, 403)
            response = admin.post(url + "change/", {"name": obj.name, "subject": self.subject.pk},
                                  secure=True, HTTP_ORIGIN="https://testserver",
                                  HTTP_X_CSRFTOKEN=admin.cookies["csrftoken"].value)
            if response.exc_info:
                raise response.exc_info[1]
            self.assertEqual(response.status_code, 200)
            obj.refresh_from_db()
            self.assertTrue(obj.active)

    def test_safe_avatar(self):
        image = CloudinaryImage("qlhs_avatar_" + "a" * 32, type="upload", resource_type="image")
        self.owner.avatar = image
        self.owner.save()
        with patch("cloudinary.uploader.destroy", return_value={"result": "ok"}) as destroy:
            remove_previous(image)
            remove_previous(CloudinaryImage("legacy"))
            destroy.assert_not_called()
            self.owner.avatar = None
            self.owner.save()
            remove_previous(image)
            destroy.assert_called_once()


    def test_avatar_commit(self):
        configure_upload(self)
        token = self.issue(self.login(self.owner), self.web, "profile.read profile.edit")
        old = "qlhs_avatar_" + "a" * 32
        self.owner.avatar = CloudinaryImage(old, type="upload", resource_type="image", version="1", format="png")
        self.owner.save()

        def uploaded(file, **kwargs):
            return CloudinaryImage(kwargs["public_id"], type="upload", resource_type="image", version="2", format="png")

        def fail_cleanup(public_id, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual(public_id, old)
            raise TimeoutError

        with patch("cloudinary.uploader.upload_resource", side_effect=uploaded), \
                patch("cloudinary.uploader.destroy", side_effect=fail_cleanup) as destroy:
            with self.assertLogs("learning.serializers", level="WARNING"):
                result = account(token, "patch", data={"avatar": image_file()}, multipart=True)
            self.assertEqual(result.status_code, 204)
            destroy.assert_called_once()
        self.owner.refresh_from_db()
        self.assertNotEqual(self.owner.avatar.public_id, old)

    def test_admin_write(self):
        admin = self.manager()
        url = "/admin/learning/material/"
        admin.get(url, secure=True)
        data = dict(owner=self.owner.pk, topic=self.topic.pk, level=self.level.pk, title="Tài liệu",
                    type="TEXTBOOK", access="CLASS", active="on", file=fixture())
        kwargs = dict(secure=True, HTTP_ORIGIN="https://testserver",
                      HTTP_X_CSRFTOKEN=admin.cookies["csrftoken"].value)
        result = admin.post(url + "add/", data, **kwargs)
        self.assertEqual(result.status_code, 302)
        obj = Material.objects.get()
        edit = url + f"{obj.pk}/change/"
        self.assertNotContains(admin.get(edit, secure=True), obj.file.name)
        del data["file"], data["active"]
        self.assertEqual(admin.post(edit, data, **kwargs).status_code, 302)
        obj.refresh_from_db()
        self.assertFalse(obj.active)
        self.assertEqual(admin.get(url + f"{obj.pk}/delete/", secure=True).status_code, 403)

    def test_large_stream(self):
        url = self.create(type="VIDEO", file=fixture(".mp4", 30 * MIB))
        tracemalloc.start()
        try:
            start = time.perf_counter()
            part = self.api.get(url + "content/", HTTP_RANGE="bytes=0-20")
            self.assertEqual(part.status_code, 206)
            self.assertEqual(len(b"".join(part.streaming_content)), 21)
            result = self.api.get(url + "content/")
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.streaming)
            self.assertEqual(sum(map(len, result.streaming_content)), 30 * MIB)
            print("stream 30MiB peak Python bytes", tracemalloc.get_traced_memory()[1],
                  "ms", round(1000 * (time.perf_counter() - start)))
        finally:
            tracemalloc.stop()

    def test_types(self):
        for kind, ext in (("TEXTBOOK", ".pdf"), ("LECTURE", ".docx"), ("SLIDES", ".pptx"),
                          ("VIDEO", ".mp4"), ("REFERENCE", ".pdf")):
            with self.subTest(kind=kind):
                url = self.create(type=kind, file=fixture(ext, 4096))
                self.assertEqual(self.api.get(url).json()["type"], kind)

    def test_inactive_catalog(self):
        self.level.active = False
        self.level.save()
        self.assertEqual(self.api.get("/levels/").json(), [])
        self.assertEqual(self.api.post("/materials/", dict(self.fields, file=fixture())).status_code, 400)
        self.assertFalse(Material.objects.exists())

    def test_own_only(self):
        self.create()
        other = person(User.LECTURER)
        api = self.client_for(self.issue(self.login(other), self.web, READ))
        self.assertEqual(api.get("/materials/?mine=1").json()["count"], 0)
        self.assertEqual(api.get("/materials/").json()["count"], 1)
