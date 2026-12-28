from django.core.exceptions import ValidationError


class PasswordPolicy:
    def get_help_text(self):
        return "Dùng ít nhất 8 ký tự, có chữ hoa, chữ thường, chữ số và ký tự đặc biệt."

    def validate(self, password, user=None):
        if (len(password) < 8 or not any(c.isupper() for c in password)
                or not any(c.islower() for c in password)
                or not any(c.isdecimal() for c in password)
                or not any(not c.isalnum() and not c.isspace() for c in password)):
            raise ValidationError(self.get_help_text())
        if user and password == user.username:
            raise ValidationError("Mật khẩu không được trùng tên đăng nhập.")

