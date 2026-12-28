from cloudinary.models import CloudinaryField
from django.conf import settings
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken

from .material_files import PrivateStorage, cleanup, private_name, validate_upload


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


class Subject(models.Model):
    name = models.CharField("Tên môn", max_length=150, unique=True)
    active = models.BooleanField("Đang dùng", default=True)

    def __str__(self):
        return self.name

    def clean(self):
        if self.pk and not self.active and self.topic_set.filter(active=True).exists():
            raise ValidationError("Môn còn chủ đề đang dùng.")


class Level(models.Model):
    name = models.CharField("Cấp độ", max_length=100, unique=True)
    active = models.BooleanField("Đang dùng", default=True)

    def __str__(self):
        return self.name

    def clean(self):
        if self.pk and not self.active and self.material_set.filter(active=True).exists():
            raise ValidationError("Cấp độ còn học liệu đang dùng.")


class Topic(models.Model):
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, verbose_name="Môn")
    name = models.CharField("Chủ đề", max_length=150)
    active = models.BooleanField("Đang dùng", default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["subject", "name"], name="unique_subject_topic")
        ]

    def __str__(self):
        return f"{self.subject} – {self.name}"

    def clean(self):
        if self.subject_id and self.active:
            subjects = Subject.objects.filter(pk=self.subject_id, active=True)
            if transaction.get_connection().in_atomic_block:
                subjects = subjects.select_for_update()
            if not subjects.exists():
                raise ValidationError("Môn đã ngừng sử dụng.")
        if self.pk:
            if self.material_set.exists() and not Topic.objects.filter(pk=self.pk, subject_id=self.subject_id).exists():
                raise ValidationError("Không chuyển môn khi chủ đề đã được dùng.")
            if not self.active and self.material_set.filter(active=True).exists():
                raise ValidationError("Chủ đề còn học liệu đang dùng.")


class Material(models.Model):
    TYPES = {"TEXTBOOK": "Giáo trình", "LECTURE": "Bài giảng", "SLIDES": "Slide",
             "VIDEO": "Video", "REFERENCE": "Tài liệu tham khảo"}
    ACCESS = {"CLASS": "Theo lớp", "OPEN": "Tự do cho người đăng nhập"}
    title = models.CharField("Tiêu đề", max_length=500)
    description = models.TextField("Mô tả", blank=True)
    owner = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="Chủ sở hữu")
    topic = models.ForeignKey(Topic, on_delete=models.PROTECT, blank=True, null=True, verbose_name="Chủ đề")
    level = models.ForeignKey(Level, on_delete=models.PROTECT, blank=True, null=True, verbose_name="Cấp độ")
    type = models.CharField("Loại", max_length=12, choices=TYPES)
    access = models.CharField("Phạm vi", max_length=5, choices=ACCESS, default="CLASS")
    file = models.FileField("Tệp", storage=PrivateStorage(), upload_to=private_name, blank=True)
    cover = models.FileField("Ảnh bìa", storage=PrivateStorage(), upload_to=private_name, blank=True)
    external_url = models.URLField("Nguồn ngoài", max_length=1000, blank=True)
    source = models.CharField(max_length=10, choices={"OU": "OU", "DEMO": "Demo"}, blank=True, null=True)
    record_id = models.CharField(max_length=100, blank=True, null=True)
    collection = models.CharField("Bộ sưu tập", max_length=255, blank=True)
    author = models.TextField("Tác giả", blank=True)
    year_as_listed = models.CharField("Năm gốc", max_length=100, blank=True)
    subject_as_listed = models.TextField("Chủ đề gốc", blank=True)
    active = models.BooleanField("Đang dùng", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "record_id"], name="unique_material_record"),
            models.CheckConstraint(condition=Q(source=None, record_id=None) |
                                   Q(source__isnull=False, record_id__isnull=False), name="paired_source"),
            models.CheckConstraint(condition=Q(topic__isnull=False, level__isnull=False) |
                                   Q(source__isnull=False, source="OU", topic=None, level=None),
                                   name="classified_or_catalog"),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        if not self.title.strip():
            raise ValidationError({"title": "Nhập tiêu đề."})
        if self.active and self.owner_id and not User.objects.filter(
                pk=self.owner_id, role__in=[User.LECTURER, User.ADMIN], is_active=True).exists():
            raise ValidationError("Chủ phải là giảng viên hoặc quản trị viên đang hoạt động.")
        if self.pk and self.active and not Material.objects.filter(pk=self.pk, active=True).exists():
            raise ValidationError("Không mở lại học liệu đã gỡ.")
        if self.source == "OU":
            expected = "https://thuvien.ou.edu.vn/module/chi-tiet-sach?RecordID="
            if (not self.record_id or not self.record_id.isdecimal() or self.file or self.access != "OPEN"
                    or self.external_url not in ("", expected + self.record_id)):
                raise ValidationError("Kiểm tra mã, liên kết và phạm vi thư mục OU.")
        elif bool(self.file) == bool(self.external_url):
            raise ValidationError("Chọn đúng một tệp hoặc một liên kết.")
        if self.external_url and (self.access != "OPEN" or not self.external_url.startswith("https://")
                                  or "@" in self.external_url.partition("://")[2].partition("/")[0]):
            raise ValidationError({"external_url": "Chỉ dùng liên kết HTTPS công khai cho OPEN."})
        if self.source != "OU" or self.topic_id or self.level_id:
            if not self.topic_id or not self.level_id:
                raise ValidationError("Cần chọn chủ đề và cấp độ.")
            topics = Topic.objects.filter(active=True, subject__active=True)
            levels = Level.objects.filter(active=True)
            if transaction.get_connection().in_atomic_block:
                topics = topics.select_for_update()
                levels = levels.select_for_update()
            if self.active and not (topics.filter(pk=self.topic_id).exists() and levels.filter(pk=self.level_id).exists()):
                raise ValidationError("Danh mục đã ngừng sử dụng.")
        if self.file:
            ext = self.file.name.lower().rsplit(".", 1)[-1]
            if ((ext == "mp4") != (self.type == "VIDEO") or
                    (ext == "pptx" and self.type != "SLIDES") or (ext == "docx" and self.type == "SLIDES")):
                raise ValidationError({"file": "Tệp không phù hợp với loại học liệu."})
        for field in ("file", "cover"):
            value = getattr(self, field)
            if value and not value._committed:
                try:
                    validate_upload(value.file, field == "cover")
                except ValidationError as error:
                    raise ValidationError({field: error.messages})

    def save(self, **kwargs):
        # Ghi tệp dưới tên mới. Chỉ dọn bản cũ sau khi đã chốt giao dịch.
        old = Material.objects.filter(pk=self.pk).first() if self.pk else None
        self.new_files = []
        replaced = []
        for key in ("file", "cover"):
            value = getattr(self, key)
            if value and not value._committed:
                value.save(value.name, value.file, save=False)
                self.new_files.append((value.field, value.name))
                if old and getattr(old, key):
                    replaced.append((value.field, getattr(old, key).name))
        super().save(**kwargs)
        if replaced:
            transaction.on_commit(lambda: cleanup(replaced))
