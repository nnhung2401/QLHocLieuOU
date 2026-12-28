from io import BytesIO, StringIO
from unittest.mock import patch

import cloudinary
from cloudinary.exceptions import Error

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.utils.crypto import get_random_string
from PIL import Image

from .models import User
from .serializers import UserSerializer


class UserTests(TestCase):
    def test_student_defaults_and_password(self):
        self.assertIs(get_user_model(), User)
        password = get_random_string(32)
        user = User.objects.create_user(username="student", password=password)
        user.refresh_from_db()
        self.assertEqual(user.role, User.STUDENT)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.password == password)
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password(password + "x"))

    def test_duplicate_username(self):
        User.objects.create_user(username="student")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(username="student")
        self.assertEqual(User.objects.count(), 1)

    def test_role_alone_does_not_grant_permissions(self):
        for role in (User.LECTURER, User.ADMIN):
            with self.subTest(role=role):
                user = User.objects.create_user(username=role, role=role)
                self.assertEqual(user.role, role)
                self.assertFalse(user.is_staff)
                self.assertFalse(user.is_superuser)
                self.assertFalse(user.has_perm("learning.change_user"))

    def test_staff_without_permission(self):
        user = User.objects.create_user(username="staff", role=User.ADMIN, is_staff=True)
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.has_perm("learning.change_user"))

    def test_invalid_roles_and_flags(self):
        for fields in (
            {"role": "UNKNOWN"},
            {"is_staff": True},
            {"role": User.LECTURER, "is_staff": True},
            {"role": User.ADMIN, "is_superuser": True, "is_staff": False},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                User.objects.create_user(username="invalid", **fields)
        self.assertFalse(User.objects.exists())

    def test_createsuperuser_command(self):
        call_command(
            "createsuperuser", username="admin", email="",
            interactive=False, stdout=StringIO(),
        )
        user = User.objects.get(username="admin")
        self.assertEqual(user.role, User.ADMIN)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.has_perm("learning.change_user"))
        user.is_active = False
        user.save()
        self.assertFalse(user.has_perm("learning.change_user"))

    def test_conflicting_superuser_fields(self):
        with self.assertRaises(ValidationError):
            User.objects.create_superuser(username="admin", role=User.LECTURER)
        for field in ("is_staff", "is_superuser"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                User.objects.create_superuser(username="admin", **{field: False})
        self.assertFalse(User.objects.exists())


class AccountAdminTests(TestCase):
    index = "/admin/"
    users = "/admin/learning/user/"

    @classmethod
    def setUpTestData(cls):
        cls.password = "Aa1!" + get_random_string(32)
        cls.root = User.objects.create_superuser("rootadmin", password=cls.password)
        cls.manager = User.objects.create_user(
            "manager", password=cls.password, role=User.ADMIN, is_staff=True,
        )
        cls.viewer = User.objects.create_user("viewer", role=User.ADMIN, is_staff=True)
        cls.student = User.objects.create_user("student", password=cls.password)
        cls.lecturer = User.objects.create_user(
            "lecturer", password=cls.password, role=User.LECTURER,
            first_name="Minh", last_name="Nguyễn",
        )
        cls.view = Permission.objects.get(codename="view_user", content_type__app_label="learning")
        cls.add = Permission.objects.get(codename="add_user", content_type__app_label="learning")
        cls.change = Permission.objects.get(codename="change_user", content_type__app_label="learning")
        cls.manager.user_permissions.add(cls.add, cls.change)
        cls.viewer.user_permissions.add(cls.view)
        cls.group = Group.objects.create(name="Nhóm thử")
        cls.group.permissions.add(cls.change)

    def login(self, user, password, client=None):
        return (client or self.client).post("/admin/login/", {
            "username": user.username, "password": password, "next": self.index,
        })

    def assert_login_denied(self, user, password):
        client = Client()
        response = self.login(user, password, client)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertNotIn("_auth_user_id", client.session)

    def assert_form_rejected(self, url, data, target=None, error_field=None):
        response = self.client.post(url, data)
        if error_field:
            self.assertEqual(response.status_code, 200)
            self.assertIn(error_field, response.context["adminform"].form.errors)
        else:
            self.assertEqual(response.status_code, 403)

        if target is None:
            self.assertFalse(User.objects.filter(username=data["username"]).exists())
        else:
            saved = User.objects.get(pk=target.pk)
            for field in ("username", "first_name", "role", "is_active", "is_staff", "is_superuser"):
                self.assertEqual(getattr(saved, field), getattr(target, field))
            self.assertTrue(saved.password == target.password)
            self.assertFalse(saved.groups.exists())
            self.assertFalse(saved.user_permissions.exists())

    def add_data(self):
        return {
            "username": "teacher", "role": User.LECTURER, "is_active": "on",
            "password1": self.password, "password2": self.password,
        }

    def test_admin_login(self):
        self.assert_login_denied(self.manager, self.password + "x")
        no_staff = User.objects.create_user("limited", password=self.password, role=User.ADMIN)
        self.assert_login_denied(no_staff, self.password)
        self.assertRedirects(self.login(self.manager, self.password), self.index)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.manager.pk)

    def assert_login_required(self):
        for url in (self.index, self.users, self.users + "add/", "/admin/password_change/"):
            self.assertRedirects(self.client.get(url), "/admin/login/?next=" + url)
        url = self.users + "add/"
        self.assertRedirects(self.client.post(url, self.add_data()), "/admin/login/?next=" + url)
        self.assertFalse(User.objects.filter(username="teacher").exists())

    def test_guest_redirected_to_login(self):
        self.assert_login_required()

    def test_admin_without_model_permissions(self):
        admin = User.objects.create_user(
            "limited", password=self.password, role=User.ADMIN, is_staff=True,
        )
        self.assertRedirects(self.login(admin, self.password), self.index)
        self.assertEqual(self.client.get(self.users).status_code, 403)
        self.assert_form_rejected(self.users + "add/", self.add_data())
        self.assert_form_rejected(
            f"{self.users}{self.student.pk}/change/",
            {"username": "student", "first_name": "Hà", "role": User.STUDENT},
            self.student,
        )
        self.change_own_password(admin)

    def test_superuser_login(self):
        self.assertRedirects(self.login(self.root, self.password), self.index)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.root.pk)
        self.assertEqual(self.client.get(self.users).status_code, 200)

    def test_create_edit_and_lock_lecturer(self):
        self.client.force_login(self.manager)
        data = self.add_data()
        self.assertEqual(self.client.post(self.users + "add/", data).status_code, 302)
        teacher = User.objects.get(username="teacher")
        self.assertEqual(teacher.role, User.LECTURER)
        self.assertTrue(teacher.is_active)
        self.assertFalse(teacher.is_staff or teacher.is_superuser)
        self.assertTrue(teacher.password != self.password)
        self.assertTrue(teacher.check_password(self.password))
        url = f"{self.users}{teacher.pk}/change/"
        data = {"username": "teacher", "role": User.LECTURER, "first_name": "Hà"}
        for active in (False, True):
            if active:
                data["is_active"] = "on"
            self.assertEqual(self.client.post(url, data).status_code, 302)
            teacher.refresh_from_db()
            self.assertEqual(teacher.first_name, "Hà")
            self.assertEqual(teacher.role, User.LECTURER)
            self.assertEqual(teacher.is_active, active)
            self.assertFalse(teacher.is_staff or teacher.is_superuser)
            self.assertTrue(teacher.check_password(self.password))

    def test_search_and_filters(self):
        self.client.force_login(self.viewer)
        locked = User.objects.create_user("locked", is_active=False)
        for params, expected in (
            ({}, {self.student, self.lecturer, locked}),
            ({"q": "student"}, {self.student}),
            ({"q": "Minh"}, {self.lecturer}),
            ({"q": "Nguyễn"}, {self.lecturer}),
            ({"role__exact": User.LECTURER}, {self.lecturer}),
            ({"is_active__exact": "0"}, {locked}),
            ({"role__exact": User.STUDENT, "is_active__exact": "1"}, {self.student}),
        ):
            with self.subTest(params=params):
                response = self.client.get(self.users, params)
                self.assertEqual(set(response.context["cl"].result_list), expected)
                self.assertFalse(self.lecturer.password.encode() in response.content)

    def test_lock_blocks_admin_while_inactive(self):
        self.assertRedirects(self.login(self.manager, self.password), self.index)
        session_key = self.client.session.session_key
        operator = Client()
        operator.force_login(self.root)
        url = f"{self.users}{self.manager.pk}/change/"
        data = {
            "username": self.manager.username, "is_staff": "on",
            "user_permissions": [self.add.pk, self.change.pk],
        }
        self.assertEqual(operator.post(url, data).status_code, 302)
        self.manager.refresh_from_db()
        self.assertFalse(self.manager.is_active)
        self.assertRedirects(self.client.get(self.users), "/admin/login/?next=" + self.users)
        self.assert_login_denied(self.manager, self.password)
        data["is_active"] = "on"
        self.assertEqual(operator.post(url, data).status_code, 302)
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.is_active)
        self.assertTrue(self.client.session.session_key == session_key)
        self.assertEqual(self.client.get(self.users).status_code, 200)
        self.assertRedirects(self.login(self.manager, self.password, Client()), self.index)

    def assert_site_denied(self, user):
        self.assert_login_required()
        self.client.logout()
        self.assert_login_denied(user, self.password)

    def test_students_and_lecturers_denied(self):
        for user in (self.student, self.lecturer):
            self.client.force_login(user)
            self.assert_site_denied(user)

    def test_staff_with_wrong_role_denied(self):
        for user in (self.student, self.lecturer):
            # Tạo phiên trước khi mô phỏng dữ liệu sai để không ghi lại last_login.
            self.client.force_login(user)
            User.objects.filter(pk=user.pk).update(is_staff=True)
            user.refresh_from_db()
            self.assertTrue(user.is_staff)
            self.assertNotEqual(user.role, User.ADMIN)
            self.assert_site_denied(user)

    def test_view_add_and_change_are_distinct(self):
        url = f"{self.users}{self.student.pk}/change/"
        edit = {
            "username": "student", "role": User.STUDENT, "first_name": "Hà", "is_active": "on",
        }
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assert_form_rejected(self.users + "add/", self.add_data())
        self.assert_form_rejected(url, edit, self.student)
        self.viewer.user_permissions.set([self.add])
        self.assertEqual(self.client.get(self.users).status_code, 403)
        self.assert_form_rejected(self.users + "add/", self.add_data())
        self.assert_form_rejected(url, edit, self.student)
        self.viewer.user_permissions.set([self.change])
        self.assert_form_rejected(self.users + "add/", self.add_data())
        self.assertEqual(self.client.post(url, edit).status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.first_name, "Hà")
        self.assertTrue(self.student.is_active)

    def test_manager_cannot_submit_privileged_fields(self):
        self.client.force_login(self.manager)
        restricted = {
            "is_staff": "on", "is_superuser": "on",
            "groups": [self.group.pk], "user_permissions": [self.change.pk],
            "password": get_random_string(32),
        }
        edit = {"username": "student", "role": User.STUDENT, "first_name": "Hà"}
        for url, data, target in (
            (self.users + "add/", self.add_data(), None),
            (f"{self.users}{self.student.pk}/change/", edit, self.student),
        ):
            page = self.client.get(url)
            form = page.context["adminform"].form
            self.assertFalse(set(restricted).intersection(form.fields))
            self.assertNotIn(User.ADMIN, dict(form.fields["role"].choices))
            if target is not None:
                self.assertFalse(target.password.encode() in page.content)
            self.assert_form_rejected(url, {**data, "role": User.ADMIN}, target, "role")
            for field, value in restricted.items():
                with self.subTest(url=url, field=field):
                    self.assert_form_rejected(url, {**data, field: value}, target)

    def assert_direct_post(self, actor, url, data, status):
        response = self.client.post(url, data)
        if actor == self.student:
            self.assertRedirects(response, "/admin/login/?next=" + url)
        else:
            self.assertEqual(response.status_code, status)
        return response

    def test_protected_accounts_and_password_urls(self):
        new = "Aa1!" + get_random_string(32)
        reset = {"password1": new, "password2": new, "usable_password": "true"}
        for actor in (self.student, self.viewer, self.manager):
            self.client.force_login(actor)
            for target in (self.viewer, self.manager, self.root):
                url = f"{self.users}{target.pk}/change/"
                redirect = "/admin/login/?next=" + url if actor == self.student else self.index
                permissions = set(target.user_permissions.all())
                self.assertRedirects(self.client.get(url), redirect)
                self.assertRedirects(self.client.post(url, {"username": "renamed"}), redirect)
                saved = User.objects.get(pk=target.pk)
                self.assertEqual(saved.username, target.username)
                self.assertTrue(saved.is_active and saved.is_staff)
                self.assertEqual(saved.role, User.ADMIN)
                self.assertEqual(saved.is_superuser, target.is_superuser)
                self.assertEqual(set(saved.user_permissions.all()), permissions)

            targets = [self.viewer, self.manager, self.root]
            if actor != self.manager:
                targets.append(self.student)
            for target in targets:
                url = f"{self.users}{target.pk}/password/"
                self.assert_direct_post(actor, url, reset, 403 if actor == self.viewer else 404)
                self.assertTrue(User.objects.get(pk=target.pk).password == target.password)

    def test_no_group_or_delete_access(self):
        self.manager.user_permissions.add(Permission.objects.get(codename="change_group"))
        for actor in (self.student, self.viewer, self.manager, self.root):
            self.client.force_login(actor)
            url = f"/admin/auth/group/{self.group.pk}/change/"
            self.assert_direct_post(actor, url, {"name": "other"}, 404)
            self.group.refresh_from_db()
            self.assertEqual(self.group.name, "Nhóm thử")
            self.assertEqual(set(self.group.permissions.all()), {self.change})

            url = f"{self.users}{self.student.pk}/delete/"
            self.assert_direct_post(actor, url, {"post": "yes"}, 403)
            self.assertTrue(User.objects.filter(pk=self.student.pk).exists())
            response = self.assert_direct_post(actor, self.users, {
                "action": "delete_selected", "_selected_action": self.student.pk, "post": "yes",
            }, 200)
            if actor != self.student:
                self.assertFalse(response.context["action_form"])
            self.assertTrue(User.objects.filter(pk=self.student.pk).exists())

    def test_superuser_delegates_only_user_permissions(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(self.users + "add/", {
            **self.add_data(), "username": "delegated_admin", "role": User.ADMIN,
        }).status_code, 302)
        account = User.objects.get(username="delegated_admin")
        self.assertFalse(account.is_staff or account.is_superuser)
        url = f"{self.users}{account.pk}/change/"
        data = {"username": account.username, "is_active": "on", "is_staff": "on"}
        forbidden = Permission.objects.get(codename="change_group")
        self.assert_form_rejected(
            url, {**data, "user_permissions": [forbidden.pk]}, account, "user_permissions",
        )
        self.assert_form_rejected(url, {**data, "is_superuser": "on"}, account)
        self.assert_form_rejected(url, {**data, "groups": [self.group.pk]}, account)
        self.assertEqual(self.client.post(url, {**data, "user_permissions": [self.view.pk]}).status_code, 302)
        account.refresh_from_db()
        self.assertTrue(account.is_staff)
        self.assertFalse(account.is_superuser)
        self.assertEqual(account.get_all_permissions(), {"learning.view_user"})

    def change_own_password(self, user):
        new = "Aa1!" + get_random_string(32)
        response = self.client.post("/admin/password_change/", {
            "old_password": self.password, "new_password1": new, "new_password2": new,
        })
        self.assertRedirects(response, "/admin/password_change/done/")
        user.refresh_from_db()
        self.assertTrue(user.check_password(new))

    def test_personal_password_and_authorized_reset(self):
        self.client.force_login(self.manager)
        self.change_own_password(self.manager)
        new = "Aa1!" + get_random_string(32)
        url = f"{self.users}{self.student.pk}/password/"
        response = self.client.post(url, {
            "password1": new, "password2": new, "usable_password": "true",
        })
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password(new))


def image_file(image_format="PNG", size=None):
    buffer = BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, image_format)
    content = buffer.getvalue()
    if size:
        content = content.ljust(size, b"\0")
    return SimpleUploadedFile("avatar." + image_format.lower(), content, "image/" + image_format.lower())


def configure_upload(test):
    test.enterContext(patch.multiple(cloudinary.config(), cloud_name="demo",
                                     api_key=get_random_string(16), api_secret=get_random_string(32)))


class RegistrationTests(TestCase):
    def setUp(self):
        self.password = " Aa1!" + get_random_string(32) + " "
        self.data = {"username": "student", "password": self.password, "confirm": self.password}
        self.upload = self.enterContext(patch("cloudinary.uploader.upload_resource"))

    def test_create_student_without_avatar(self):
        response = self.client.post("/users/", self.data)
        self.assertEqual(response.status_code, 201)
        user = User.objects.get()
        self.assertEqual(response.json(), {
            "id": user.pk, "username": "student", "first_name": "", "last_name": "", "avatar": None,
        })
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.check_password(self.password.strip()))
        self.assertEqual(user.role, User.STUDENT)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertFalse(user.groups.exists() or user.user_permissions.exists())
        self.assertIsNone(user.avatar)
        self.assertIsNone(user.last_login)
        self.assertNotIn("sessionid", response.cookies)
        self.upload.assert_not_called()

    def test_policy(self):
        from .serializers import common
        def register(name, value, **fields):
            return self.client.post("/users/", {"username": name, "password": value, **fields},
                                    content_type="application/json")

        for value in ("Aa1!abc", "aa1!abcd", "AA1!ABCD", "AaA!abcd", "Aa12 abc", "Aa12abcd"):
            self.assertEqual(register("policy", value, confirm=value).status_code, 400)
        value = "Aa12abcd@"
        self.assertEqual(register(value, value, confirm=value).status_code, 400)
        self.assertEqual(register("policy", value).status_code, 400)
        self.assertEqual(register("policy", value, confirm="different").status_code, 400)
        value = "Aa12abc@"
        self.assertEqual(register("Aa12abc", value, confirm=value).status_code, 201)
        popular = next(s.capitalize() for s in common.passwords if len(s) >= 8 and s.isascii()
                       and s[0].isalpha() and s[1].isalpha() and any(c.isdigit() for c in s)
                       and any(not c.isalnum() and not c.isspace() for c in s))
        response = register("popular", popular, confirm=popular)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response["X-Password-Warning"], "common")

    def test_whitespace_password(self):
        configure_upload(self)
        self.upload.return_value = cloudinary.CloudinaryResource("sample", type="upload", resource_type="image")
        for kind in ["json", "multipart", "multipart_avatar"]:
            for i, password in enumerate([" " * 12, " \t\r\n" * 3]):
                with self.subTest(kind=kind, case=i):
                    data = {"username": f"sv_{kind}_{i}", "password": password, "confirm": password}
                    if kind == "multipart_avatar":
                        data["avatar"] = image_file()
                    options = {"content_type": "application/json"} if kind == "json" else {}
                    response = self.client.post("/users/", data, **options)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("password", response.json())
                    self.assertFalse(User.objects.exists())
                    self.upload.assert_not_called()

    def test_optional_fields_and_shared_email(self):
        for username, content_type in [("sv1", {}), ("sv2", {"content_type": "application/json"})]:
            with self.subTest(username=username):
                data = dict(self.data, username=username, first_name="Hà", last_name="Nguyễn",
                            email="student@example.org")
                response = self.client.post("/users/", data, **content_type)
                self.assertEqual(response.status_code, 201)
                user = User.objects.get(username=username)
                self.assertEqual(user.email, data["email"])
                self.assertEqual(response.json(), {
                    "id": user.pk, "username": username, "first_name": "Hà",
                    "last_name": "Nguyễn", "avatar": None,
                })
        self.upload.assert_not_called()

    def assert_rejected(self, data, status=400, **kwargs):
        count = User.objects.count()
        response = self.client.post("/users/", data, **kwargs)
        self.assertEqual(response.status_code, status)
        self.assertFalse(self.password in response.content.decode())
        self.assertFalse(b"pbkdf2_" in response.content)
        self.assertEqual(User.objects.count(), count)
        self.upload.assert_not_called()

    def test_invalid_registration(self):
        for data in [
            {"username": "abc"}, {"password": self.password}, dict(self.data, username=""),
            dict(self.data, password=""), dict(self.data, username="a b"),
            dict(self.data, password="12345"), dict(self.data, email="invalid"),
            {"username": "studentexample", "password": "studentexample"},
        ]:
            with self.subTest():
                self.assert_rejected(data)
        self.assert_rejected(self.data, 415, content_type="text/plain")
        self.assert_rejected([self.data], content_type="application/json")
        self.assert_rejected(self.data, 406, HTTP_ACCEPT="text/html")

    def test_unknown_and_protected_fields(self):
        for field in ["id", "user_id", "role", "is_active", "is_staff", "is_superuser",
                      "groups", "user_permissions", "extra"]:
            with self.subTest(field=field):
                value = User.STUDENT if field == "role" else "1"
                self.assert_rejected({**self.data, field: value})
        self.assert_rejected(dict(self.data, role=User.ADMIN), content_type="application/json")

    def test_active_and_locked_username(self):
        user = User.objects.create_user(username=self.data["username"])
        self.assert_rejected(self.data)
        user.is_active = False
        user.save()
        self.assert_rejected(self.data)

    def test_registration_only(self):
        for method in ["get", "head", "patch", "put", "delete"]:
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)("/users/").status_code, 405)
        for url in ["/users/1/",
                    "/api/users/", "/register/", "/o/token/", "/users.json"]:
            with self.subTest(url=url):
                expected = 400 if url == "/o/token/" else 404
                self.assertEqual(self.client.post(url, self.data).status_code, expected)
        self.assertEqual(self.client.options("/users/").status_code, 200)
        self.assertEqual(self.client.get("/").json(), {"users": "http://testserver/users/"})
        self.assertFalse(User.objects.exists())

    def test_avatar_and_https_after_reload(self):
        def upload(file, **options):
            self.assertEqual(options["asset_folder"], "qlhs-avatars")
            self.assertEqual(file.tell(), 0)
            self.assertEqual(len(file.read()), file.size)
            return cloudinary.CloudinaryResource(
                "sample", version="1", format=file.name.split(".")[-1], type="upload", resource_type="image",
            )

        configure_upload(self)
        self.upload.side_effect = upload
        for fmt, size in [("JPEG", None), ("PNG", None), ("PNG", 2097152)]:
            with self.subTest(fmt=fmt, size=size):
                self.upload.reset_mock()
                data = dict(self.data, username=f"sv{fmt}{size}", avatar=image_file(fmt, size))
                response = self.client.post("/users/", data)
                self.assertEqual(response.status_code, 201)
                self.upload.assert_called_once()
                user = User.objects.get(username=data["username"])
                self.assertEqual(user.avatar.public_id, "sample")
                self.assertEqual(response.json(), UserSerializer(user).data)
                self.assertEqual(response.json()["avatar"],
                                 f"https://res.cloudinary.com/demo/image/upload/v1/sample.{fmt.lower()}")

    def test_invalid_avatar(self):
        for avatar in [
            image_file("PNG", 2097153), SimpleUploadedFile("empty.jpg", b""),
            SimpleUploadedFile("fake.png", b"not an image", "image/png"),
            SimpleUploadedFile("bad.jpg", image_file("JPEG").read()[:-20], "image/jpeg"),
            SimpleUploadedFile("fake.jpg", image_file("GIF").read(), "image/jpeg"),
            SimpleUploadedFile("a.heic", b"\0\0\0\x18ftypheic"),
            SimpleUploadedFile("a.heif", b"\0\0\0\x18ftypheif"),
            [image_file(), image_file()], "https://example.org/file.jpg", "",
        ]:
            with self.subTest():
                self.assert_rejected(dict(self.data, avatar=avatar))
        self.assert_rejected(dict(self.data, avatar="data:image/png;base64,AAAA"),
                             content_type="application/json")

    def test_validate_before_upload(self):
        configure_upload(self)
        for extra in [{"role": "ADMIN"}, {"password": "123"}, {"email": "bad"}]:
            with self.subTest():
                self.assert_rejected({**self.data, "avatar": image_file(), **extra})
        User.objects.create_user(username=self.data["username"])
        self.assert_rejected(dict(self.data, avatar=image_file()))

    def test_missing_config_and_upload_failure(self):
        with patch.object(cloudinary.config(), "api_key", None):
            self.assert_rejected(dict(self.data, avatar=image_file()), 503)
        configure_upload(self)
        self.upload.side_effect = Error("private error")
        response = self.client.post("/users/", dict(self.data, avatar=image_file()))
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"private error", response.content)
        self.upload.assert_called_once()
        self.assertFalse(User.objects.exists())

    def test_database_errors_after_upload(self):
        destroy = self.enterContext(patch("cloudinary.uploader.destroy", return_value={"result": "ok"}))
        configure_upload(self)
        self.upload.return_value = cloudinary.CloudinaryResource("sample", type="upload", resource_type="image")
        for key, status in [("username", 400), ("another", 500)]:
            with self.subTest(key=key):
                self.upload.reset_mock()
                error = IntegrityError(1062, f"Duplicate entry for key 'learning_user.{key}'")
                with patch.object(User, "save", side_effect=error):
                    response = self.client.post("/users/", dict(self.data, avatar=image_file()))
                self.assertEqual(response.status_code, status)
                self.assertNotIn(b"Duplicate entry", response.content)
                self.upload.assert_called_once()
                self.assertFalse(User.objects.exists())

        self.assertEqual(destroy.call_count, 2)

    def test_avatar_pixel_limit(self):
        configure_upload(self)
        buffer = BytesIO()
        with Image.new("L", (4000, 3251)) as image:
            image.save(buffer, "PNG")
        self.assertLess(buffer.tell(), 2 * 1024 * 1024)
        avatar = SimpleUploadedFile("large.png", buffer.getvalue(), "image/png")
        self.assert_rejected(dict(self.data, avatar=avatar))
        self.upload.assert_not_called()

    def test_wrong_image_type(self):
        configure_upload(self)
        self.upload.return_value = cloudinary.CloudinaryResource("sample", type="upload", resource_type="image")
        avatar = SimpleUploadedFile("a.png", image_file("JPEG").read(), "image/png")
        self.assert_rejected(dict(self.data, avatar=avatar))

    def test_ambiguous_input(self):
        self.assert_rejected(dict(self.data, username=["one", "two"]))
        self.assert_rejected(dict(self.data, first_name=123), content_type="application/json")

    def test_cleanup_new_upload_only(self):
        configure_upload(self)
        self.upload.return_value = cloudinary.CloudinaryResource("fresh", type="upload", resource_type="image")
        with patch("cloudinary.uploader.destroy", return_value={"result": "ok"}) as destroy:
            with patch.object(User, "save", side_effect=IntegrityError()):
                response = self.client.post("/users/", dict(self.data, avatar=image_file()))
            self.assertEqual(response.status_code, 500)
            destroy.assert_called_once_with("fresh", timeout=10)
            self.assertFalse(User.objects.exists())
