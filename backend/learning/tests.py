from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.utils.crypto import get_random_string

from .models import User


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
        cls.password = get_random_string(32)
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

    def test_guest_redirected_to_login(self):
        for url in (self.index, self.users, self.users + "add/"):
            self.assertRedirects(self.client.get(url), "/admin/login/?next=" + url)
        url = self.users + "add/"
        self.assertRedirects(self.client.post(url, self.add_data()), "/admin/login/?next=" + url)
        self.assertFalse(User.objects.filter(username="teacher").exists())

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

    def test_lock_revokes_admin_access(self):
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
        for url in (self.index, self.users, self.users + "add/", "/admin/password_change/"):
            self.assertRedirects(self.client.get(url), "/admin/login/?next=" + url)
        url = self.users + "add/"
        self.assertRedirects(self.client.post(url, self.add_data()), "/admin/login/?next=" + url)
        self.assertFalse(User.objects.filter(username="teacher").exists())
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
        edit = {"username": "student", "role": User.STUDENT, "first_name": "Hà"}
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

    def test_manager_cannot_submit_privileged_fields(self):
        self.client.force_login(self.manager)
        restricted = {
            "is_staff": "on", "is_superuser": "on",
            "groups": [self.group.pk], "user_permissions": [self.change.pk],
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
            self.assertFalse(self.student.password.encode() in page.content)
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
        new = get_random_string(32)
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
            **self.add_data(), "role": User.ADMIN,
        }).status_code, 302)
        account = User.objects.get(username="teacher")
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
        new = get_random_string(32)
        response = self.client.post("/admin/password_change/", {
            "old_password": self.password, "new_password1": new, "new_password2": new,
        })
        self.assertRedirects(response, "/admin/password_change/done/")
        user.refresh_from_db()
        self.assertTrue(user.check_password(new))

    def test_personal_password_and_authorized_reset(self):
        self.client.force_login(self.manager)
        self.change_own_password(self.manager)
        new = get_random_string(32)
        url = f"{self.users}{self.student.pk}/password/"
        response = self.client.post(url, {
            "password1": new, "password2": new, "usable_password": "true",
        })
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password(new))
