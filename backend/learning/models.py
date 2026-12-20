from cloudinary.models import CloudinaryField
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import ValidationError
from django.db import models


class LearningUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", self.model.ADMIN)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    STUDENT = "STUDENT"
    LECTURER = "LECTURER"
    ADMIN = "ADMIN"
    ROLES = {
        STUDENT: "Sinh viên",
        LECTURER: "Giảng viên",
        ADMIN: "Quản trị viên",
    }

    role = models.CharField("Vai trò", max_length=8, choices=ROLES, default=STUDENT)
    avatar = CloudinaryField(null=True, blank=True)
    objects = LearningUserManager()

    def save(self, **kwargs):
        if self.role not in self.ROLES:
            raise ValidationError("Vai trò không hợp lệ.")
        if self.is_staff and self.role != self.ADMIN:
            raise ValidationError("Chỉ quản trị viên được cấp quyền staff.")
        if self.is_superuser and not self.is_staff:
            raise ValidationError("Superuser phải có quyền staff.")
        super().save(**kwargs)
