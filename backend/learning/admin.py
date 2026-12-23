from django import forms
from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponseForbidden
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from oauth2_provider.models import Application, AccessToken, Grant, RefreshToken

from .models import LoginLink, User
from .oauth import has_active_app_session, lock_user, revoke_all


class AdminLoginForm(AdminAuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.role != User.ADMIN:
            raise ValidationError(
                self.error_messages["invalid_login"],
                code="invalid_login",
                params={"username": self.username_field.verbose_name},
            )


class LearningAdminSite(admin.AdminSite):
    login_form = AdminLoginForm
    site_header = "Quản trị học liệu số"

    def login(self, request, extra_context=None):
        if has_active_app_session(request):
            return HttpResponseForbidden()
        return super().login(request, extra_context)

    def has_permission(self, request):
        return super().has_permission(request) and request.user.role == User.ADMIN


admin_site = LearningAdminSite()


@admin.register(User, site=admin_site)
class AccountAdmin(UserAdmin):
    add_form = UserCreationForm
    form = forms.ModelForm
    list_display = ("username", "last_name", "first_name", "email", "role", "is_active")
    search_fields = ("username", "first_name", "last_name")
    list_filter = ("role", "is_active")
    filter_horizontal = ()
    actions = None
    readonly_fields = ("password_link",)
    managed_roles = (User.STUDENT, User.LECTURER)

    def get_queryset(self, request):
        users = super().get_queryset(request)
        if request.user.is_superuser:
            return users
        return users.filter(role__in=self.managed_roles, is_staff=False, is_superuser=False)

    def has_add_permission(self, request):
        return super().has_add_permission(request) and self.has_change_permission(request)

    def has_change_permission(self, request, obj=None):
        if obj and obj.pk == request.user.pk:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_fieldsets(self, request, obj=None):
        fields = ["username", "last_name", "first_name", "email", "is_active"]
        if obj is None:
            fields.extend(["role", "password1", "password2"])
        else:
            if obj.role in self.managed_roles:
                fields.append("role")
            elif request.user.is_superuser and obj.role == User.ADMIN and not obj.is_superuser:
                fields.extend(["is_staff", "user_permissions"])
            if self.has_change_permission(request, obj):
                fields.append("password_link")
        return [("Thông tin tài khoản", {"fields": fields})]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if request.method == "POST":
            protected = ("role", "is_staff", "is_superuser", "groups", "user_permissions", "password")
            for name in protected:
                if name in request.POST and name not in form.base_fields:
                    raise PermissionDenied
        if "role" in form.base_fields and (obj or not request.user.is_superuser):
            form.base_fields["role"].choices = [(role, User.ROLES[role]) for role in self.managed_roles]
        return form

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "user_permissions":
            kwargs["widget"] = forms.CheckboxSelectMultiple
            kwargs["queryset"] = db_field.remote_field.model.objects.filter(
                content_type__app_label="learning",
                content_type__model="user",
                codename__in=("view_user", "add_user", "change_user"),
            )
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="Mật khẩu")
    def password_link(self, obj):
        url = reverse("admin:auth_user_password_change", args=[obj.pk])
        return format_html('<a href="{}">Đổi mật khẩu</a>', url)

    def save_model(self, request, obj, form, change):
        if change and {'is_active', 'role', 'is_staff'} & set(form.changed_data):
            revoke_all(lock_user(obj.pk))
        super().save_model(request, obj, form, change)

    @transaction.atomic
    def user_change_password(self, request, id, *args, **kwargs):
        target = self.get_queryset(request).select_for_update().filter(pk=id).first()
        response = super().user_change_password(request, id, *args, **kwargs)
        if target and target.role != User.ADMIN and response.status_code == 302 and request.method == 'POST':
            revoke_all(target)
        return response


@admin.register(Application, site=admin_site)
class ApplicationAdmin(admin.ModelAdmin):
    actions = None
    exclude = ("client_secret",)
    protected = ("client_id", "redirect_uris", "client_type", "authorization_grant_type", "skip_authorization")

    def allowed(self, request, obj=None):
        return self.admin_site.has_permission(request) and request.user.is_superuser

    has_module_permission = has_view_permission = has_add_permission = allowed
    has_change_permission = has_delete_permission = allowed

    def check_active(self, pk):
        app = Application.objects.select_for_update().get(pk=pk)
        now = timezone.now()
        if (LoginLink.objects.filter(application=app, revoked=False, expires__gt=now).exists()
                or Grant.objects.filter(application=app, expires__gt=now).exists()
                or AccessToken.objects.filter(application=app, expires__gt=now).exists()
                or RefreshToken.objects.filter(application=app, revoked=None).exists()):
            raise PermissionDenied("Cần thu hồi quyền trước khi thay đổi ứng dụng.")

    def save_model(self, request, obj, form, change):
        if change and set(self.protected).intersection(form.changed_data):
            self.check_active(obj.pk)
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        self.check_active(obj.pk)
        super().delete_model(request, obj)
