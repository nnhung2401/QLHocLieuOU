from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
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
