import cloudinary
from cloudinary import uploader
from cloudinary.exceptions import Error
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from PIL import Image
from rest_framework import serializers
from rest_framework.exceptions import APIException

from .models import User


class AvatarUploadError(APIException):
    status_code = 503
    default_detail = "Chưa thể tải ảnh đại diện. Vui lòng thử lại hoặc đăng ký không có ảnh."


class UserSerializer(serializers.ModelSerializer):
    avatar = serializers.FileField(required=False, write_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "password", "first_name", "last_name", "email", "avatar"]
        extra_kwargs = {
            "password": {"write_only": True, "trim_whitespace": False},
            "email": {"write_only": True},
        }

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({"detail": "Dữ liệu đăng ký không hợp lệ."})
        if "id" in data or set(data) - self.fields.keys():
            raise serializers.ValidationError({"detail": "Có trường không được phép đăng ký."})
        if "avatar" in data and hasattr(data, "getlist"):
            if len(data.getlist("avatar")) > 1 or data["avatar"] == "":
                raise serializers.ValidationError({"avatar": "Chỉ gửi một tệp ảnh hoặc bỏ qua."})
        return super().to_internal_value(data)

    def validate_avatar(self, avatar):
        if avatar.size > 2 * 1024 * 1024:
            raise serializers.ValidationError("Ảnh đại diện không được vượt quá 2 MiB.")
        try:
            with Image.open(avatar, formats=["JPEG", "PNG"]) as image:
                image.verify()
            avatar.seek(0)
            with Image.open(avatar, formats=["JPEG", "PNG"]) as image:
                image.load()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise serializers.ValidationError("Hãy chọn ảnh JPEG/PNG hợp lệ hoặc bỏ qua ảnh.")
        avatar.seek(0)
        return avatar

    def validate(self, attrs):
        if not attrs["password"].strip():
            raise serializers.ValidationError({"password": "Mật khẩu không được chỉ chứa khoảng trắng."})
        try:
            validate_password(attrs["password"], User(**attrs))
        except ValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages})
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password")
        avatar = validated_data.pop("avatar", None)
        user = User(**validated_data)
        user.set_password(password)
        if avatar:
            config = cloudinary.config()
            if not (config.cloud_name and config.api_key and config.api_secret):
                raise AvatarUploadError()
            try:
                # Gán tài nguyên đã tải để CloudinaryField không tải tệp lần thứ hai.
                user.avatar = uploader.upload_resource(
                    avatar, use_filename=False, use_filename_as_display_name=False, timeout=15,
                )
            except (Error, OSError, ValueError, KeyError):
                raise AvatarUploadError() from None

        try:
            with transaction.atomic():
                user.save()
        except DatabaseError as exc:
            # MySQL 1062 cũng có thể do một khóa duy nhất khác.
            if (isinstance(exc, IntegrityError) and len(exc.args) == 2
                    and exc.args[0] == 1062 and exc.args[1].endswith(("'username'", ".username'"))):
                raise serializers.ValidationError({"username": "Tên đăng nhập đã tồn tại."})
            raise APIException("Chưa thể lưu tài khoản. Vui lòng thử lại.") from None
        return user

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["avatar"] = instance.avatar.build_url(secure=True) if instance.avatar else None
        return data
