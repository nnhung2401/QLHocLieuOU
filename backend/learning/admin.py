from datetime import datetime, timedelta

from django import forms
from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponseForbidden
from django.urls import path, reverse
from django.views.decorators.http import require_GET
from django.utils import timezone
from django.utils.html import format_html

from oauth2_provider.models import Application, AccessToken, Grant, RefreshToken

from .material_files import cleanup
from .models import Payment, PaymentEvent
from .models import Feedback, Quiz, QuizAttempt, StudySession
from .models import Conversation, ForumPost, MaterialPost, Message
from .models import ClassMaterial, Enrollment, Level, LoginLink, Material, OnlineClass, Subject, Topic, User
from .stats import lookup as stats_lookup_view, report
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
    site_header = "Quản trị Quản Lý Học Liệu Số"

    index_template = "admin/learning_index.html"

    def can_report(self, request):
        return self.has_permission(request) and request.user.has_perms([
            "learning.view_user", "learning.view_payment", "learning.view_enrollment",
            "learning.view_studysession", "learning.view_onlineclass", "learning.view_material",
        ])

    def index(self, request, extra_context=None):
        return super().index(request, {**(extra_context or {}), "can_report": self.can_report(request)})

    def get_urls(self):
        view = self.admin_view(require_GET(self.stats_view))
        lookup_view = self.admin_view(require_GET(self.stats_lookup))
        return [
            path("stats/", view, name="stats"),
            path("stats/export/", view, {"export": True}, name="stats_export"),
            path("stats/lookup/", lookup_view, name="stats_lookup"),
        ] + super().get_urls()

    def stats_view(self, request, export=False):
        if not self.can_report(request):
            return HttpResponseForbidden()
        return report(request, self, export)

    def stats_lookup(self, request):
        if not self.can_report(request):
            return HttpResponseForbidden()
        return stats_lookup_view(request)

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
                codename__in=[f"{action}_{model}" for action in ("view", "add", "change")
                              for model in ("user", "subject", "topic", "level", "material", "onlineclass")]
                             + ["view_classmaterial", "view_enrollment"],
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


@admin.register(Subject, Level, site=admin_site)
class CatalogAdmin(admin.ModelAdmin):
    list_display = ["id", "name", "active"]
    search_fields = ["name"]
    list_filter = ["active"]
    ordering = ["name"]

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        query = super().get_queryset(request)
        return query.select_for_update() if request.method == "POST" else query


@admin.register(Topic, site=admin_site)
class TopicAdmin(CatalogAdmin):
    list_display = ["id", "name", "subject", "active"]
    list_filter = ["active", "subject"]
    list_select_related = ["subject"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        kwargs["queryset"] = Subject.objects.filter(active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class MaterialForm(forms.ModelForm):
    class Meta:
        model = Material
        fields = "__all__"
        widgets = {"file": forms.FileInput, "cover": forms.FileInput}


@admin.register(Material, site=admin_site)
class MaterialAdmin(CatalogAdmin):
    form = MaterialForm
    list_display = ["id", "title", "owner", "topic", "level", "type", "access", "active"]
    list_select_related = ["owner", "topic__subject", "level"]
    list_filter = ["active", "type", "access", "level"]
    ordering = ["-id"]
    search_fields = ["title", "record_id", "owner__username"]

    def get_readonly_fields(self, request, obj=None):
        fields = ["created_at", "updated_at"]
        if obj:
            fields.extend(["source", "record_id"])
        return fields

    def get_exclude(self, request, obj=None):
        if obj and not self.has_change_permission(request, obj):
            return ["file", "cover"]
        return super().get_exclude(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "owner":
            kwargs["queryset"] = User.objects.filter(is_active=True, role__in=[User.LECTURER, User.ADMIN])
        elif db_field.name == "topic":
            kwargs["queryset"] = Topic.objects.select_related("subject").filter(active=True, subject__active=True)
        else:
            kwargs["queryset"] = Level.objects.filter(active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        request.saved_material = obj
        super().save_model(request, obj, form, change)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except Exception:
            cleanup(getattr(getattr(request, "saved_material", None), "new_files", []))
            raise


class ClassForm(forms.ModelForm):
    class Meta:
        model = OnlineClass
        fields = "__all__"
        widgets = {"cover": forms.FileInput}


@admin.register(OnlineClass, site=admin_site)
class ClassAdmin(CatalogAdmin):
    form = ClassForm
    list_display = ["id", "title", "subject", "teacher", "fee", "active"]
    list_select_related = ["subject", "teacher"]
    list_filter = ["active", "subject"]
    ordering = ["-id"]
    search_fields = ["title", "teacher__username"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "teacher":
            kwargs["queryset"] = User.objects.filter(is_active=True, role=User.LECTURER)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_exclude(self, request, obj=None):
        if obj and not self.has_change_permission(request, obj):
            return ["cover"]
        return super().get_exclude(request, obj)

    def save_model(self, request, obj, form, change):
        request.saved_course = obj
        super().save_model(request, obj, form, change)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except Exception:
            cleanup(getattr(getattr(request, "saved_course", None), "new_files", []))
            raise


@admin.register(ClassMaterial, site=admin_site)
class ClassMaterialAdmin(admin.ModelAdmin):
    list_display = ["course", "material", "position", "required", "active"]
    list_filter = ["active", "required"]
    search_fields = ["course__title", "material__title"]
    ordering = ["course_id", "position"]
    list_select_related = ["course", "material"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Enrollment, site=admin_site)
class EnrollmentAdmin(ClassMaterialAdmin):
    list_display = ["course", "student", "registered_at", "status"]
    list_filter = ["status"]
    search_fields = ["course__title", "student__username"]
    ordering = ["-registered_at"]
    list_select_related = ["course", "student"]


@admin.register(Conversation, site=admin_site)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ["id", "course", "kind", "active"]
    list_filter = ["kind", "active"]
    list_display_links = None
    ordering = ["-id"]
    actions = ["hide"]
    search_fields = ["=id"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return obj is None and request.user.role == User.ADMIN and super().has_change_permission(request)

    def has_view_permission(self, request, obj=None):
        return obj is None and request.user.role == User.ADMIN and super().has_view_permission(request)

    @admin.action(description="Đóng hoặc ẩn các mục đã chọn", permissions=["change"])
    def hide(self, request, queryset):
        queryset.update(active=False)


@admin.register(Message, site=admin_site)
class MessageAdmin(ConversationAdmin):
    list_display = ["id", "room_id", "sent_at", "active"]
    list_filter = ["active"]


@admin.register(ForumPost, site=admin_site)
class ForumPostAdmin(ConversationAdmin):
    list_display = ["id", "course", "parent_id", "preview", "active"]
    list_filter = ["active"]

    @admin.display(description="Nội dung")
    def preview(self, obj):
        return obj.content if obj.active else "Đã thu hồi"


@admin.register(MaterialPost, site=admin_site)
class MaterialPostAdmin(ForumPostAdmin):
    list_display = ["id", "material_id", "course_id", "kind", "visibility", "preview", "active"]
    list_filter = ["kind", "visibility", "active"]

    @admin.display(description="Nội dung")
    def preview(self, obj):
        return "Riêng tư" if obj.visibility == "PRIVATE" else super().preview(obj)


@admin.register(Quiz, site=admin_site)
class QuizAdmin(ConversationAdmin):
    list_filter = ["active"]
    list_display = ["id", "course", "title", "active"]
    list_select_related = ["course"]


@admin.register(QuizAttempt, site=admin_site)
class AttemptAdmin(ConversationAdmin):
    list_display = ["id", "quiz_id", "started_at", "submitted_at"]
    list_filter = []
    actions = None

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(StudySession, site=admin_site)
class StudyAdmin(AttemptAdmin):
    list_display = ["id", "material_id", "enrollment_id", "started_at", "ended_at", "active_seconds"]


@admin.register(Feedback, site=admin_site)
class FeedbackAdmin(AttemptAdmin):
    list_display = ["id", "teacher_id", "enrollment_id", "created_at"]


class TransactionAdmin(ClassMaterialAdmin):
    ordering = ["-id"]
    list_per_page = 20
    actions = None
    search_help_text = "Mã đơn, mã giao dịch, tài khoản, ngày DD/MM/YYYY hoặc tháng MM/YYYY"

    def has_view_permission(self, request, obj=None):
        return request.user.role == User.ADMIN and super().has_view_permission(request)

    def get_search_results(self, request, queryset, search_term):
        # Lọc theo khoảng giờ Việt Nam, không cần bảng múi giờ của MySQL.
        if "/" in search_term:
            month = search_term.count("/") == 1
            try:
                start = timezone.make_aware(datetime.strptime(search_term, "%m/%Y" if month else "%d/%m/%Y"))
                end = (start + timedelta(days=32)).replace(day=1) if month else start + timedelta(days=1)
            except (ValueError, OverflowError):
                return queryset.none(), False
            return queryset.filter(**{self.date_field + "__gte": start, self.date_field + "__lt": end}), False
        return super().get_search_results(request, queryset, search_term)


@admin.register(Payment, site=admin_site)
class PaymentAdmin(TransactionAdmin):
    list_display = ["order_ref", "student", "course", "amount", "status", "method", "created_at", "paid_at", "needs_review"]
    list_filter = ["status", "needs_review", "method"]
    date_field = "created_at"
    search_fields = ["=order_ref", "=provider_ref", "enrollment__student__username", "enrollment__course__title"]
    list_select_related = ["enrollment__student", "enrollment__course"]

    @admin.display(description="Sinh viên")
    def student(self, obj):
        return obj.enrollment.student

    @admin.display(description="Lớp")
    def course(self, obj):
        return obj.enrollment.course


@admin.register(PaymentEvent, site=admin_site)
class PaymentEventAdmin(TransactionAdmin):
    list_display = ["order", "received_at", "result", "outcome", "amount", "provider_ref"]
    list_filter = ["outcome"]
    search_fields = ["=payment__order_ref", "=provider_ref", "payment__enrollment__student__username"]
    list_select_related = ["payment"]
    date_field = "received_at"

    @admin.display(description="Mã đơn")
    def order(self, obj):
        return obj.payment.order_ref
