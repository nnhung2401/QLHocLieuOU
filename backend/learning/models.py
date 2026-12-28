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



class OAuthConsent(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    application = models.ForeignKey(Application, on_delete=models.CASCADE)
    scopes = models.TextField()
    expires = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'application'], name='unique_user_consent'),
        ]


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
        if self.pk and not self.active and (self.topic_set.filter(active=True).exists() or
                                           self.onlineclass_set.filter(active=True).exists()):
            raise ValidationError("Môn còn chủ đề hoặc lớp đang dùng.")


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
            if (self.material_set.exists() or self.quizquestion_set.exists()) and not Topic.objects.filter(pk=self.pk, subject_id=self.subject_id).exists():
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
        if self.pk and self.classmaterial_set.filter(active=True).exists():
            if not self.active:
                raise ValidationError("Hãy tháo học liệu khỏi lộ trình trước khi gỡ.")
            previous = Material.objects.select_related("topic").get(pk=self.pk)
            if (previous.access != self.access or previous.owner_id != self.owner_id
                    or previous.external_url != self.external_url or not self.topic_id
                    or previous.topic.subject_id != self.topic.subject_id):
                raise ValidationError("Không đổi chủ, môn, nguồn hoặc phạm vi khi đang gắn lớp.")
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


class OnlineClass(models.Model):
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, verbose_name="Môn học")
    teacher = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="Giảng viên")
    title = models.CharField("Tên lớp", max_length=250)
    description = models.TextField("Mô tả", blank=True)
    cover = models.FileField("Ảnh bìa", storage=PrivateStorage(), upload_to=private_name, blank=True)
    fee = models.DecimalField("Học phí", max_digits=12, decimal_places=0, default=0)
    active = models.BooleanField("Đang mở", default=True)

    class Meta:
        verbose_name = "Lớp học"
        verbose_name_plural = "Lớp học"
        constraints = [models.CheckConstraint(condition=Q(fee__gte=0), name="nonnegative_fee")]

    def __str__(self):
        return self.title

    def clean(self):
        if self.active and self.teacher_id and not User.objects.filter(
                pk=self.teacher_id, role=User.LECTURER, is_active=True).exists():
            raise ValidationError("Chọn giảng viên đang hoạt động.")
        if self.subject_id and self.active:
            subjects = Subject.objects.filter(pk=self.subject_id, active=True)
            if transaction.get_connection().in_atomic_block:
                subjects = subjects.select_for_update()
            if not subjects.exists():
                raise ValidationError({"subject": "Môn đã ngừng sử dụng."})
        if self.fee is None or self.fee < 0:
            raise ValidationError({"fee": "Học phí không được âm."})
        if self.pk:
            old = OnlineClass.objects.get(pk=self.pk)
            enrolled = self.enrollment_set.exists()
            if (old.subject_id != self.subject_id or old.teacher_id != self.teacher_id) and (
                    enrolled or self.quiz_set.exists() or self.classmaterial_set.exists()):
                raise ValidationError("Không đổi môn hoặc giảng viên khi đã có đề, lộ trình hoặc ghi danh.")
            if old.fee != self.fee and (enrolled or self.classmaterial_set.filter(material__access="CLASS").exists()):
                raise ValidationError({"fee": "Đã khóa học phí do ghi danh hoặc tài liệu theo lớp."})
        if self.cover and not self.cover._committed:
            try:
                validate_upload(self.cover.file, cover=True)
            except ValidationError as error:
                raise ValidationError({"cover": error.messages})

    def save(self, **kwargs):
        self.new_files = []
        old = None
        if self.cover and not self.cover._committed:
            if self.pk:
                old = OnlineClass.objects.get(pk=self.pk).cover
            self.cover.save(self.cover.name, self.cover.file, save=False)
            self.new_files.append((self.cover.field, self.cover.name))
        super().save(**kwargs)
        if old:
            transaction.on_commit(lambda: cleanup([(old.field, old.name)]))


class ClassMaterial(models.Model):
    course = models.ForeignKey(OnlineClass, on_delete=models.PROTECT)
    material = models.ForeignKey(Material, on_delete=models.PROTECT)
    position = models.PositiveIntegerField()
    required = models.BooleanField(default=True)
    active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Học liệu của lớp"
        verbose_name_plural = "Học liệu của lớp"
        constraints = [
            models.UniqueConstraint(fields=["course", "material"], name="unique_class_material"),
            models.UniqueConstraint(fields=["course", "position"], name="unique_class_position"),
            models.CheckConstraint(condition=Q(position__gt=0), name="positive_position"),
        ]


class Enrollment(models.Model):
    course = models.ForeignKey(OnlineClass, on_delete=models.PROTECT)
    student = models.ForeignKey(User, on_delete=models.PROTECT)
    registered_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=7, choices={"ACTIVE": "Được học", "PENDING": "Chờ thanh toán"})

    class Meta:
        verbose_name = "Ghi danh"
        verbose_name_plural = "Ghi danh"
        constraints = [
            models.UniqueConstraint(fields=["student", "course"], name="unique_enrollment"),
            models.CheckConstraint(condition=Q(status__in=["ACTIVE", "PENDING"]), name="enrollment_status"),
        ]


class Conversation(models.Model):
    course = models.ForeignKey(OnlineClass, on_delete=models.PROTECT)
    members = models.ManyToManyField(User)
    kind = models.CharField(max_length=6, choices={"DIRECT": "Trực tiếp", "GROUP": "Nhóm"})
    title = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)


class Message(models.Model):
    room = models.ForeignKey(Conversation, on_delete=models.PROTECT)
    sender = models.ForeignKey(User, on_delete=models.PROTECT)
    content = models.TextField(max_length=2000)
    sent_at = models.DateTimeField(auto_now_add=True)
    send_ref = models.CharField(max_length=64)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["room", "sender", "send_ref"], name="unique_room_send")]
        indexes = [models.Index(fields=["room", "id"], name="room_history")]


class ForumPost(models.Model):
    course = models.ForeignKey(OnlineClass, on_delete=models.PROTECT)
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    title = models.CharField(max_length=180, blank=True)
    content = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["course", "parent", "id"], name="forum_thread")]


class MaterialPost(models.Model):
    material = models.ForeignKey(Material, on_delete=models.PROTECT)
    course = models.ForeignKey(OnlineClass, null=True, blank=True, on_delete=models.PROTECT)
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices={
        "NOTE": "Ghi chú", "COMMENT": "Bình luận", "QUESTION": "Câu hỏi", "ANSWER": "Trả lời"
    })
    anchor = models.CharField(max_length=100, blank=True)
    visibility = models.CharField(max_length=8, choices={
        "PRIVATE": "Riêng tư", "CLASS": "Trong lớp", "MATERIAL": "Theo học liệu"
    })
    content = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["material", "course", "parent", "id"], name="post_thread")]


class Quiz(models.Model):
    course = models.ForeignKey(OnlineClass, on_delete=models.PROTECT)
    title = models.CharField(max_length=250)
    description = models.TextField(blank=True)
    active = models.BooleanField(default=False)

    def __str__(self):
        return self.title


class QuizQuestion(models.Model):
    quiz = models.ForeignKey(Quiz, related_name="questions", on_delete=models.PROTECT)
    topic = models.ForeignKey(Topic, on_delete=models.PROTECT)
    prompt = models.TextField()
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ["position"]
        constraints = [models.UniqueConstraint(fields=["quiz", "position"], name="quiz_position")]


class Choice(models.Model):
    question = models.ForeignKey(QuizQuestion, related_name="choices", on_delete=models.CASCADE)
    text = models.TextField()
    is_correct = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]


class QuizAttempt(models.Model):
    quiz = models.ForeignKey(Quiz, related_name="attempts", on_delete=models.PROTECT)
    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT)
    started_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True)
    total_score = models.DecimalField(max_digits=4, decimal_places=2, null=True)
    version = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quiz", "enrollment"], name="one_quiz_attempt"),
            models.CheckConstraint(name="quiz_score_state", condition=(
                Q(submitted_at=None, total_score=None) |
                Q(submitted_at__isnull=False, total_score__isnull=False, total_score__range=(0, 10))))
        ]


class QuizAnswer(models.Model):
    attempt = models.ForeignKey(QuizAttempt, related_name="answers", on_delete=models.PROTECT)
    question = models.ForeignKey(QuizQuestion, on_delete=models.PROTECT)
    choice = models.ForeignKey(Choice, on_delete=models.PROTECT, null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["attempt", "question"], name="one_quiz_answer")]


class StudySession(models.Model):
    student = models.ForeignKey(User, on_delete=models.PROTECT)
    material = models.ForeignKey(Material, on_delete=models.PROTECT)
    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT, null=True)
    open_ref = models.CharField(max_length=64)
    started_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True)
    active_seconds = models.PositiveIntegerField(default=0)
    last_sequence = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["student", "open_ref"], name="student_open_ref")]
        indexes = [models.Index(fields=["student", "ended_at"], name="student_session_end")]


class Feedback(models.Model):
    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT)
    teacher = models.ForeignKey(User, on_delete=models.PROTECT)
    evaluation = models.TextField()
    suggestion = models.TextField()
    send_ref = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["teacher", "send_ref"], name="teacher_send_ref")]


class Payment(models.Model):
    STATUS = {"PENDING": "Chờ xác minh", "SUCCESS": "Thành công", "FAILED": "Thất bại", "CANCELLED": "Đã hủy"}
    enrollment = models.ForeignKey(Enrollment, on_delete=models.PROTECT)
    order_ref = models.CharField(max_length=32, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=0)
    method = models.CharField(max_length=20, blank=True)
    provider_ref = models.CharField(max_length=15, blank=True, db_index=True)
    status = models.CharField(max_length=9, choices=STATUS, default="PENDING")
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True)
    needs_review = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Thanh toán"
        verbose_name_plural = "Thanh toán"
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_positive"),
            models.CheckConstraint(condition=Q(status="SUCCESS", paid_at__isnull=False) |
                                   Q(status__in=["PENDING", "FAILED", "CANCELLED"], paid_at=None),
                                   name="payment_status_date"),
        ]


class PaymentEvent(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT)
    received_at = models.DateTimeField(auto_now_add=True)
    result = models.CharField(max_length=5)
    provider_ref = models.CharField(max_length=15, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    outcome = models.CharField(max_length=7, choices={"APPLIED": "Đã ghi", "REVIEW": "Đối soát", "REPEAT": "Lặp"})

    class Meta:
        verbose_name = "Thông báo thanh toán"
        verbose_name_plural = "Thông báo thanh toán"


class LearningPlan(models.Model):
    student = models.ForeignKey(User, on_delete=models.PROTECT)
    generated_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["student", "active", "id"], name="student_active_plan")]

    def clean(self):
        if self.student_id and self.active:
            qs = LearningPlan.objects.filter(student_id=self.student_id, active=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError("Mỗi sinh viên chỉ có một lộ trình hiện hành.")


class PlanItem(models.Model):
    KINDS = {"MATERIAL": "Học liệu", "COURSE": "Lớp học", "EXERCISE": "Bài tập"}
    plan = models.ForeignKey(LearningPlan, related_name="items", on_delete=models.PROTECT)
    position = models.PositiveIntegerField()
    kind = models.CharField(max_length=8, choices=KINDS)
    material = models.ForeignKey(Material, null=True, blank=True, on_delete=models.PROTECT)
    course = models.ForeignKey(OnlineClass, null=True, blank=True, on_delete=models.PROTECT)
    exercise_text = models.TextField(blank=True)
    exercise_completed = models.BooleanField(default=False)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "position"], name="unique_plan_position"),
            models.UniqueConstraint(fields=["plan", "material"], name="unique_plan_material"),
            models.UniqueConstraint(fields=["plan", "course"], name="unique_plan_course"),
            models.CheckConstraint(condition=Q(position__gt=0), name="plan_item_positive_position"),
            models.CheckConstraint(
                name="plan_item_target_kind",
                condition=(
                    Q(kind="MATERIAL", material__isnull=False, course=None, exercise_text="", exercise_completed=False)
                    | Q(kind="COURSE", course__isnull=False, material=None, exercise_text="", exercise_completed=False)
                    | Q(kind="EXERCISE", material=None, course=None)
                ),
            ),
        ]

    def clean(self):
        if self.kind == "EXERCISE" and not self.exercise_text.strip():
            raise ValidationError({"exercise_text": "Nhập nội dung bài tập tự luyện."})


class Notification(models.Model):
    MILESTONES = {25: "25%", 50: "50%", 75: "75%", 100: "100%"}
    plan = models.ForeignKey(LearningPlan, related_name="notifications", on_delete=models.PROTECT)
    milestone = models.PositiveSmallIntegerField(choices=MILESTONES)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["plan", "milestone"], name="unique_plan_milestone"),
            models.CheckConstraint(condition=Q(milestone__in=[25, 50, 75, 100]), name="valid_notification_milestone"),
        ]
        indexes = [models.Index(fields=["plan", "created_at", "id"], name="plan_notification_order")]
