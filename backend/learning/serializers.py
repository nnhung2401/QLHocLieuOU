import logging
import re
import uuid

import cloudinary
from cloudinary import uploader
from cloudinary.exceptions import Error
from django.contrib.auth.password_validation import CommonPasswordValidator
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from PIL import Image
from rest_framework import serializers
from rest_framework.exceptions import APIException

from .models import Feedback, StudySession
from .models import Choice, Quiz, QuizAttempt, QuizQuestion, Topic
from .models import Conversation, ForumPost, MaterialPost, Message
from .models import Level, Material, OnlineClass, Subject, Topic, User
from .validators import PasswordPolicy


common = CommonPasswordValidator()


def validate_new_password(attrs, field, user):
    try:
        PasswordPolicy().validate(attrs[field], user)
    except ValidationError as exc:
        raise serializers.ValidationError({field: exc.messages})
    if attrs.pop("confirm") != attrs[field]:
        raise serializers.ValidationError({"confirm": "Xác nhận mật khẩu chưa khớp."})
    return attrs


class AvatarUploadError(APIException):
    status_code = 503
    default_detail = "Chưa thể tải ảnh đại diện. Vui lòng thử lại."


def upload_avatar(avatar):
    config = cloudinary.config()
    if not (config.cloud_name and config.api_key and config.api_secret):
        raise AvatarUploadError()
    try:
        image = uploader.upload_resource(
            avatar, public_id="qlhs_avatar_" + uuid.uuid4().hex, asset_folder="qlhs-avatars", overwrite=False,
            use_filename=False, use_filename_as_display_name=False, timeout=15,
        )
    except (Error, OSError, ValueError, KeyError):
        raise AvatarUploadError() from None
    # CloudinaryField sẽ lưu NULL nếu tài nguyên thiếu thông tin.
    if not image or not image.public_id or not image.type or not image.resource_type:
        raise AvatarUploadError()
    return image


def remove_previous(image):
    if not image or image.type != "upload" or image.resource_type != "image":
        return
    if not re.fullmatch(r"qlhs_avatar_[0-9a-f]{32}", image.public_id or ""):
        return
    try:
        if not User.objects.filter(avatar__contains=image.public_id).exists():
            discard_upload(image)
    except (DatabaseError, AvatarUploadError):
        logging.getLogger(__name__).warning("Cần kiểm tra ảnh cũ sau khi lưu hồ sơ.")


def discard_upload(image):
    # Chỉ dọn ảnh vừa được Cloudinary tạo cho lần ghi thất bại.
    try:
        result = uploader.destroy(image.public_id, timeout=10)
        if result.get("result") in ("ok", "not found"):
            return
    except (Error, OSError, ValueError):
        pass
    raise AvatarUploadError("Chưa thể hoàn tất xử lý ảnh. Vui lòng liên hệ quản trị viên.") from None


class ProfileSerializer(serializers.ModelSerializer):
    avatar = serializers.FileField(required=False, write_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "role", "first_name", "last_name", "email", "avatar"]
        read_only_fields = ["id", "username", "role", "email"]

    def validate(self, attrs):
        data = self.initial_data
        # PATCH có thể bỏ qua chuỗi rỗng từ multipart và các trường chỉ đọc.
        if not attrs or set(data) != set(attrs):
            raise serializers.ValidationError("Chỉ được sửa họ, tên và ảnh đại diện.")
        for field in data:
            if hasattr(data, "getlist") and len(data.getlist(field)) != 1:
                raise serializers.ValidationError({field: "Không gửi trùng trường."})
            if field != "avatar" and (not isinstance(data[field], str) or not data[field].strip()):
                raise serializers.ValidationError({field: "Họ và tên không được để trống."})
        return attrs

    def validate_avatar(self, avatar):
        if avatar.size > 2 * 1024 * 1024:
            raise serializers.ValidationError("Ảnh đại diện không được vượt quá 2 MiB.")
        try:
            with Image.open(avatar, formats=["JPEG", "PNG"]) as image:
                if image.width * image.height > 13_000_000:
                    raise serializers.ValidationError("Ảnh vượt 13 triệu điểm ảnh. Vui lòng giảm độ phân giải.")
                if avatar.content_type != Image.MIME[image.format]:
                    raise serializers.ValidationError("Loại tệp không khớp với ảnh JPEG/PNG.")
                image.verify()
            avatar.seek(0)
            with Image.open(avatar, formats=["JPEG", "PNG"]) as image:
                image.load()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise serializers.ValidationError("Hãy chọn ảnh JPEG/PNG hợp lệ hoặc bỏ qua ảnh.")
        avatar.seek(0)
        return avatar

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["avatar"] = instance.avatar.build_url(secure=True) if instance.avatar else None
        return data


class PasswordSerializer(serializers.Serializer):
    confirm = serializers.CharField(trim_whitespace=False, write_only=True)
    old_password = serializers.CharField(trim_whitespace=False, write_only=True)
    new_password = serializers.CharField(trim_whitespace=False, write_only=True)

    def validate(self, attrs):
        if set(self.initial_data) != set(self.fields) or not all(
                isinstance(value, str) for value in self.initial_data.values()):
            raise serializers.ValidationError("Chỉ gửi mật khẩu cũ, mật khẩu mới và xác nhận.")
        old, new = attrs["old_password"], attrs["new_password"]
        if not self.instance.check_password(old):
            raise serializers.ValidationError({"old_password": "Mật khẩu cũ không đúng."})
        if not new.strip() or new == old:
            raise serializers.ValidationError({"new_password": "Mật khẩu mới phải khác mật khẩu cũ và không để trống."})
        return validate_new_password(attrs, "new_password", self.instance)


class UserSerializer(ProfileSerializer):
    confirm = serializers.CharField(trim_whitespace=False, write_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "password", "confirm", "first_name", "last_name", "email", "avatar"]
        extra_kwargs = {
            "password": {"write_only": True, "trim_whitespace": False},
            "email": {"write_only": True},
        }

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({"detail": "Dữ liệu đăng ký không hợp lệ."})
        if "id" in data or set(data) - self.fields.keys():
            raise serializers.ValidationError({"detail": "Có trường không được phép đăng ký."})
        for field in data:
            if hasattr(data, "getlist") and len(data.getlist(field)) != 1:
                raise serializers.ValidationError({field: "Không gửi trùng trường."})
            if field != "avatar" and not isinstance(data[field], str):
                raise serializers.ValidationError({field: "Vui lòng nhập văn bản."})
        if "avatar" in data and not data["avatar"]:
            raise serializers.ValidationError({"avatar": "Chỉ gửi một tệp ảnh hoặc bỏ qua."})
        return super().to_internal_value(data)

    def validate(self, attrs):
        return validate_new_password(attrs, "password", User(username=attrs["username"]))

    def create(self, validated_data):
        password = validated_data.pop("password")
        avatar = validated_data.pop("avatar", None)
        user = User(**validated_data)
        user.set_password(password)
        if avatar:
            user.avatar = upload_avatar(avatar)

        try:
            with transaction.atomic():
                user.save()
        except DatabaseError as exc:
            if avatar:
                discard_upload(user.avatar)
            # MySQL 1062 cũng có thể do một khóa duy nhất khác.
            if (isinstance(exc, IntegrityError) and len(exc.args) == 2
                    and exc.args[0] == 1062 and exc.args[1].endswith(("'username'", ".username'"))):
                raise serializers.ValidationError({"username": "Tên đăng nhập đã tồn tại."})
            raise APIException("Chưa thể lưu tài khoản. Vui lòng thử lại.") from None
        return user


class CatalogSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    subject_id = serializers.IntegerField(required=False)


class MaterialSerializer(serializers.ModelSerializer):
    subject_id = serializers.IntegerField(source="topic.subject_id", default=None)
    subject = serializers.CharField(source="topic.subject.name", default="")
    topic = serializers.CharField(source="topic.name", default="")
    level = serializers.CharField(source="level.name", default="")
    courses = serializers.SerializerMethodField()
    editable = serializers.SerializerMethodField()

    def get_courses(self, obj):
        return [{"id": row.course_id, "title": row.course.title} for row in getattr(obj, "visible_links", [])]

    has_file = serializers.SerializerMethodField()
    has_link = serializers.SerializerMethodField()
    has_cover = serializers.SerializerMethodField()

    class Meta:
        model = Material
        fields = ["id", "title", "type", "access", "subject_id", "subject", "topic_id", "topic",
                  "level_id", "level", "description", "courses", "editable", "has_file", "has_link", "has_cover",
                  "source", "record_id", "author", "collection", "year_as_listed", "subject_as_listed"]

    def get_editable(self, obj):
        user = self.context["request"].user
        return user.role == User.LECTURER and obj.owner_id == user.pk

    def get_has_file(self, obj):
        return bool(obj.file)

    def get_has_link(self, obj):
        return bool(obj.external_url)

    def get_has_cover(self, obj):
        return bool(obj.cover)


class MaterialWriteSerializer(serializers.ModelSerializer):
    topic_id = serializers.PrimaryKeyRelatedField(source="topic", queryset=Topic.objects.filter(active=True, subject__active=True))
    level_id = serializers.PrimaryKeyRelatedField(source="level", queryset=Level.objects.filter(active=True))
    file = serializers.FileField(required=False, write_only=True)
    cover = serializers.FileField(required=False, write_only=True)

    class Meta:
        model = Material
        fields = ["title", "description", "type", "access", "topic_id", "level_id", "file", "cover", "external_url"]

    def validate(self, attrs):
        data = self.initial_data
        if not attrs or set(data) - set(self.fields) or any(
                hasattr(data, "getlist") and len(data.getlist(key)) != 1 for key in data):
            raise serializers.ValidationError("Thiếu, thừa hoặc trùng trường.")
        if self.instance and self.instance.source == "OU" and set(attrs) - {"topic", "level"}:
            raise serializers.ValidationError("Chỉ được phân loại bản thư mục.")
        obj = self.instance or Material(owner=self.context["request"].user)
        if obj.pk and ("external_url" in attrs and obj.file or "file" in attrs and obj.external_url):
            raise serializers.ValidationError("Tạo bản mới khi đổi nguồn.")
        for field, value in attrs.items():
            setattr(obj, field, value)
        obj.clean()
        self.material = obj
        return attrs


class ClassSerializer(serializers.ModelSerializer):
    subject = serializers.CharField(source="subject.name")
    teacher = serializers.SerializerMethodField()
    status = serializers.CharField(read_only=True, default=None)
    has_cover = serializers.SerializerMethodField()
    editable = serializers.SerializerMethodField()

    class Meta:
        model = OnlineClass
        fields = ["id", "subject_id", "subject", "teacher", "title", "description", "fee", "active",
                  "has_cover", "editable", "status"]

    def get_teacher(self, obj):
        return obj.teacher.get_full_name() or obj.teacher.username

    def get_has_cover(self, obj):
        return bool(obj.cover)

    def get_editable(self, obj):
        return self.context["request"].user.pk == obj.teacher_id


class ClassWriteSerializer(serializers.ModelSerializer):
    active = serializers.BooleanField(default=True)
    subject_id = serializers.PrimaryKeyRelatedField(source="subject", queryset=Subject.objects.filter(active=True))
    fee = serializers.DecimalField(max_digits=12, decimal_places=0, min_value=0)
    cover = serializers.FileField(required=False, write_only=True)

    class Meta:
        model = OnlineClass
        fields = ["title", "description", "fee", "cover", "subject_id", "active"]

    def validate(self, attrs):
        data = self.initial_data
        if not attrs or set(data) - set(self.fields) or any(
                hasattr(data, "getlist") and len(data.getlist(key)) != 1 for key in data):
            raise serializers.ValidationError("Thiếu, thừa hoặc trùng trường.")
        obj = self.instance or OnlineClass(teacher=self.context["request"].user)
        for field, value in attrs.items():
            setattr(obj, field, value)
        obj.clean()
        self.course = obj
        return attrs


class RouteItemSerializer(serializers.Serializer):
    material_id = serializers.IntegerField(min_value=1, max_value=9223372036854775807)
    required = serializers.BooleanField()

    def to_internal_value(self, data):
        if (not isinstance(data, dict) or set(data) != set(self.fields)
                or type(data["required"]) is not bool or type(data["material_id"]) is not int):
            raise serializers.ValidationError("Mỗi mục cần mã số và cờ bắt buộc.")
        return super().to_internal_value(data)


class ConversationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Conversation
        fields = ["id", "kind", "title", "created_at"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.kind == "DIRECT":
            other = next(u for u in instance.members.all() if u != self.context["request"].user)
            data["title"] = other.get_full_name() or other.username
        return data


class DiscussionSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        if not instance.active:
            return {"id": instance.pk, "active": False}
        data = super().to_representation(instance)
        user = instance.sender if isinstance(instance, Message) else instance.author
        data["mine"] = self.context["request"].user == user
        data["author"] = user.get_full_name() or user.username
        data["role"] = user.get_role_display()
        return data


class MessageSerializer(DiscussionSerializer):
    send_ref = serializers.RegexField(r"^[A-Za-z0-9_-]{1,64}$", write_only=True)

    class Meta:
        model = Message
        fields = ["id", "content", "sent_at", "send_ref", "active"]


class ForumSerializer(DiscussionSerializer):
    class Meta:
        model = ForumPost
        fields = ["id", "parent_id", "title", "content", "created_at", "active"]


class PostSerializer(DiscussionSerializer):
    class Meta:
        model = MaterialPost
        fields = ["id", "course_id", "parent_id", "kind", "anchor", "content", "visibility", "created_at", "active"]
        extra_kwargs = {"visibility": {"required": False}}


class ChoiceSerializer(serializers.ModelSerializer):
    is_correct = serializers.BooleanField(write_only=True)

    class Meta:
        model = Choice
        fields = ["id", "text", "is_correct"]

    def to_internal_value(self, data):
        if not isinstance(data, dict) or type(data.get("is_correct")) is not bool:
            raise serializers.ValidationError({"text": "Kiểm tra lựa chọn."})
        return super().to_internal_value(data)


class QuestionSerializer(serializers.ModelSerializer):
    choices = ChoiceSerializer(many=True, min_length=2)
    topic_id = serializers.IntegerField(min_value=1, max_value=10**18)
    position = serializers.IntegerField(min_value=1, max_value=2147483647)

    class Meta:
        model = QuizQuestion
        fields = ["id", "position", "topic_id", "prompt", "choices"]

    def validate_choices(self, choices):
        texts = {" ".join(c["text"].split()).casefold() for c in choices}
        if len(texts) != len(choices):
            raise serializers.ValidationError("Các lựa chọn phải khác nhau.")
        if sum(c["is_correct"] for c in choices) != 1:
            raise serializers.ValidationError("Chọn đúng một đáp án.")
        return choices


class QuizSerializer(serializers.ModelSerializer):
    questions = QuestionSerializer(many=True, allow_empty=False)
    locked = serializers.BooleanField(read_only=True)

    class Meta:
        model = Quiz
        fields = ["id", "title", "description", "active", "locked", "questions"]
        read_only_fields = ["active"]

    def validate_questions(self, rows):
        if len({r["position"] for r in rows}) != len(rows):
            raise serializers.ValidationError("Trùng vị trí câu hỏi.")
        ids = {r["topic_id"] for r in rows}
        topics = Topic.objects.select_for_update().filter(
            pk__in=ids, active=True, subject=self.context["course"].subject_id)
        if len(list(topics)) != len(ids):
            raise serializers.ValidationError("Chọn chủ đề đang dùng của môn học.")
        return rows

    def create(self, data):
        quiz = Quiz(course=self.context["course"])
        return self.update(quiz, data)

    def update(self, quiz, data):
        questions = data.pop("questions", None)
        super().update(quiz, data)
        if questions is not None:
            quiz.questions.all().delete()
            QuizQuestion.objects.bulk_create([
                QuizQuestion(quiz=quiz, topic_id=q["topic_id"], prompt=q["prompt"], position=q["position"])
                for q in questions])
            ids = dict(quiz.questions.values_list("position", "id"))
            Choice.objects.bulk_create([Choice(question_id=ids[q["position"]], **choice)
                                        for q in questions for choice in q["choices"]])
        return quiz


class AttemptSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source="quiz.title")
    questions = QuestionSerializer(source="quiz.questions", many=True, read_only=True)
    answers = serializers.SerializerMethodField()

    class Meta:
        model = QuizAttempt
        fields = ["id", "version", "title", "questions", "answers"]

    def get_answers(self, obj):
        return list(obj.answers.values("question_id", "choice_id"))


class ResultSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source="quiz.title")

    class Meta:
        model = QuizAttempt
        fields = ["id", "title", "total_score", "submitted_at"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        topics = {}
        for answer in instance.answers.select_related("question__topic", "choice"):
            topic = answer.question.topic
            row = topics.setdefault(topic.pk, {"topic_id": topic.pk, "name": topic.name, "correct": 0, "total": 0})
            row["total"] += 1
            if answer.choice and answer.choice.is_correct:
                row["correct"] += 1
        for row in topics.values():
            percent = row["correct"] * 100
            row["level"] = ("Điểm mạnh" if percent >= 80 * row["total"] else
                            "Đang củng cố" if percent >= 50 * row["total"] else "Cần cải thiện")
            row["percent"] = round(percent / row["total"], 2)
        data.update(topics=list(topics.values()), total=sum(t["total"] for t in topics.values()),
                    correct=sum(t["correct"] for t in topics.values()))
        return data


class StudySerializer(serializers.ModelSerializer):
    open_ref = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,64}\Z", write_only=True)

    class Meta:
        model = StudySession
        read_only_fields = ("id", "active_seconds", "ended_at", "last_sequence", "completed_at")
        fields = read_only_fields + ("open_ref",)

    def validate_open_ref(self, value):
        if not isinstance(self.initial_data["open_ref"], str):
            raise serializers.ValidationError("Mã mở không hợp lệ.")
        return value


class FeedbackSerializer(serializers.ModelSerializer):
    send_ref = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,64}\Z", write_only=True)
    evaluation = serializers.CharField(max_length=4000)
    suggestion = serializers.CharField(max_length=4000)

    class Meta:
        model = Feedback
        fields = ("id", "evaluation", "suggestion", "created_at", "send_ref")
        read_only_fields = ("id", "created_at")

    def to_internal_value(self, data):
        if (not isinstance(data, dict) or set(data) != {"evaluation", "suggestion", "send_ref"}
                or not all(isinstance(value, str) for value in data.values())):
            raise serializers.ValidationError({"detail": "Nhận xét không hợp lệ."})
        return super().to_internal_value(data)
