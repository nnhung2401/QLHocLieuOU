from cloudinary.models import CloudinaryField
from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken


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



class LoginLink(models.Model):
    user = models.ForeignKey(User, null=True, on_delete=models.CASCADE)
    application = models.ForeignKey(Application, null=True, on_delete=models.CASCADE)
    expires = models.DateTimeField(null=True)
    revoked = models.BooleanField(default=False)
    parent = models.ForeignKey('self', null=True, related_name='links', on_delete=models.CASCADE)
    grant = models.OneToOneField(Grant, null=True, on_delete=models.CASCADE)
    access = models.OneToOneField(AccessToken, null=True, on_delete=models.CASCADE)
    family = models.UUIDField(null=True, unique=True)

    class Meta:
        constraints = [
            # Django tạm gỡ khóa ngoại nullable khi xóa dây chuyền trên MySQL.
            models.CheckConstraint(
                name='one_login_target',
                condition=~(Q(grant__isnull=False, access__isnull=False)
                            | Q(grant__isnull=False, family__isnull=False)
                            | Q(access__isnull=False, family__isnull=False)
                            | Q(parent__isnull=False, user__isnull=False)
                            | Q(parent__isnull=False, application__isnull=False)),
            )
        ]

    def is_root(self):
        return bool(self.user_id and self.application_id and self.expires
                    and not any((self.parent_id, self.grant_id, self.access_id, self.family)))

    def save(self, **kwargs):
        if not self._state.adding:
            raise ValidationError("Không thể gán lại liên kết đăng nhập.")
        if self.parent_id is None:
            if not self.is_root():
                raise ValidationError('Gốc đăng nhập không hợp lệ.')
        else:
            targets = [self.grant_id, self.access_id, self.family]
            if (self.parent_id == self.pk or self.user_id or self.application_id or self.expires
                    or self.revoked or sum(value is not None for value in targets) != 1):
                raise ValidationError('Liên kết không hợp lệ.')
            root = LoginLink.objects.select_related("application").filter(pk=self.parent_id, revoked=False).first()
            if not root or not root.is_root():
                raise ValidationError('Thiếu gốc đăng nhập.')
            web = root.application.client_id == settings.OAUTH_CLIENTS['web'][0]
            if (self.family and web) or (self.access_id and not web):
                raise ValidationError('Sai loại quyền của client.')
            if self.family:
                target = RefreshToken.objects.filter(token_family=self.family, revoked=None)
            elif self.grant_id:
                target = Grant.objects.filter(pk=self.grant_id)
            else:
                target = AccessToken.objects.filter(pk=self.access_id)
            if not target.filter(user_id=root.user_id, application_id=root.application_id).exists():
                raise ValidationError('Quyền không thuộc chủ và client của gốc.')
        super().save(**kwargs)
