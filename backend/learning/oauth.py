import hashlib
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import SESSION_KEY, authenticate, login
from django.contrib.auth.views import redirect_to_login
from django.core.signing import Signer
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods
from oauth2_provider.models import Application, Grant, AccessToken, RefreshToken
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.views.base import AuthorizationView, RevokeTokenView, TokenView
from oauthlib.oauth2 import Server

from .models import LoginLink, OAuthConsent, User


def eligible(user):
    return (user.is_active and user.role in (User.STUDENT, User.LECTURER)
            and not user.is_staff and not user.is_superuser)


def lock_user(pk):
    return User.objects.select_for_update().get(pk=pk)


def valid(root, user, browser=True):
    return (root and root.is_root() and not root.revoked and root.user_id == user.pk and eligible(user)
            and (not browser or root.expires > timezone.now()))


def is_web(app):
    return app.client_id == settings.OAUTH_CLIENTS['web'][0]


def permitted(app):
    clients = settings.OAUTH_CLIENTS
    if not app or not all(value and value.strip() for pair in clients.values() for value in pair):
        return False
    if clients['web'][0] == clients['android'][0]:
        return False
    return (app.client_type == Application.CLIENT_PUBLIC and not app.skip_authorization
            and app.authorization_grant_type == Application.GRANT_AUTHORIZATION_CODE
            and (app.client_id, app.redirect_uris) in clients.values())


def client(client_id, lock=False):
    if not client_id:
        return None
    apps = Application.objects.filter(client_id=client_id)
    app = apps.select_for_update().first() if lock else apps.first()
    return app if app and app.client_id == client_id and permitted(app) else None


def has_active_app_session(request):
    """Giữ phiên ứng dụng còn hiệu lực, dọn dấu phiên cũ trước khi đăng nhập."""
    session = request.session
    if "root" not in session:
        return False
    user = request.user
    if user.is_authenticated and user.role == User.ADMIN and user.is_staff:
        session.pop("root", None)
        session.pop("approved", None)
        return False
    root = LoginLink.objects.filter(pk=session.get("root")).first()
    if user.is_authenticated and valid(root, user):
        return True
    end_session(session, expired=True)
    return False


@require_http_methods(["GET", "POST"])
@transaction.atomic
def sign_in(request):
    if has_active_app_session(request) or (request.user.is_authenticated and request.user.is_staff):
        return HttpResponse(status=403)
    data = request.POST if request.method == "POST" else request.GET
    next_url = data.get("next", "")
    if next_url and not next_url.startswith("/o/authorize/?"):
        return HttpResponse(status=400)
    client_id = data.get("client_id") or settings.OAUTH_CLIENTS["web"][0]
    if next_url:
        client_id = parse_qs(urlsplit(next_url).query).get("client_id", [""])[0]
    app = client(client_id)
    if not app:
        return HttpResponse(status=403)
    context = {"client_id": app.client_id, "web": is_web(app), "next": next_url}
    if request.method == "GET":
        return render(request, "learning/login.html", context)
    user = authenticate(request, username=data.get("username"), password=data.get("password"))
    if not user or not eligible(user):
        context["error"] = "Tên đăng nhập hoặc mật khẩu không hợp lệ."
        return render(request, "learning/login.html", context, status=403)
    current = lock_user(user.pk)
    app = client(client_id, lock=True)
    if not app or not eligible(current) or current.password != user.password:
        return HttpResponse(status=403)
    remember = is_web(app) and data.get("remember") == "on"
    until = timezone.now() + timedelta(hours=168 if remember else 8)
    root = LoginLink.objects.create(user=current, application=app, expires=until)
    login(request, current)
    request.session["root"] = root.pk
    request.session.set_expiry(until if remember else 0)
    return redirect(next_url) if next_url else HttpResponse(status=204)


def revoke_roots(roots):
    ids = list(roots.select_for_update().order_by('pk').values_list('pk', flat=True))
    if not ids:
        return
    LoginLink.objects.filter(pk__in=ids).update(revoked=True)
    Grant.objects.filter(loginlink__parent_id__in=ids).delete()
    AccessToken.objects.filter(loginlink__parent_id__in=ids, refresh_token=None).delete()
    families = LoginLink.objects.filter(parent_id__in=ids, family__isnull=False)
    for family in families.values_list('family', flat=True):
        RefreshToken.revoke_family(family)


def revoke_all(user):
    OAuthConsent.objects.filter(user=user).delete()
    revoke_roots(LoginLink.objects.filter(user=user, revoked=False))


@transaction.atomic
def end_session(session, expired=False):
    root_id = session.get("root")
    if not root_id:
        return False
    owner = session.get(SESSION_KEY)
    if owner:
        user = lock_user(owner)
        roots = LoginLink.objects.filter(pk=root_id, user=user, revoked=False)
        if expired:
            # Hết phiên trình duyệt không kết thúc họ refresh Android.
            roots = roots.filter(application__client_id=settings.OAUTH_CLIENTS["web"][0])
        revoke_roots(roots)
    session.flush()
    return True


def session_label(root):
    signer = Signer(salt="learning.logout")
    return signer.signature(f"{root.pk}:{root.user_id}:{root.application_id}")


@require_http_methods(["GET", "POST"])
@transaction.atomic
def confirm_logout(request):
    user = request.user
    if request.method == "GET" and not user.is_authenticated:
        return render(request, "learning/logout.html", {"done": True})
    if not user.is_authenticated or not eligible(user):
        return HttpResponse("Không có phiên phù hợp để đăng xuất.", status=403)
    user = lock_user(user.pk)
    root = LoginLink.objects.select_for_update().filter(pk=request.session.get("root")).first()
    if not valid(root, user) or not permitted(root.application):
        return HttpResponse("Phiên đăng nhập không còn hiệu lực.", status=403)
    if request.method == "GET":
        return render(request, "learning/logout.html", {"app": root.application})
    if request.POST.getlist("label") != [session_label(root)]:
        return HttpResponse("Phiên đã thay đổi. Vui lòng kiểm tra lại tài khoản.", status=403)
    end_session(request.session)
    return render(request, "learning/logout.html", {"done": True})


@require_POST
def sign_out(request):
    if not request.user.is_authenticated or request.user.is_staff or not end_session(request.session):
        return HttpResponse(status=403)
    return HttpResponse(status=204)


class Authorize(AuthorizationView):
    @transaction.atomic
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if request.user.is_staff or 'root' not in request.session:
            return HttpResponse(status=403)
        data = request.GET if request.method == 'GET' else request.POST
        app = client(data.get('client_id'))
        user = lock_user(request.user.pk)
        root = LoginLink.objects.select_for_update().filter(pk=request.session['root']).first()
        if not valid(root, user):
            end_session(request.session, expired=True)
            return redirect_to_login(request.get_full_path())
        if not app or app.pk != root.application_id:
            return render(request, "learning/conflict.html", status=403)
        if (not data.get('state') or data.get('redirect_uri') != app.redirect_uris
                or data.get('code_challenge_method') != 'S256' or not data.get('code_challenge')):
            return HttpResponse(status=400)
        if request.method == 'GET':
            request.GET = request.GET.copy()
            request.GET['approval_prompt'] = 'force'
        consent = OAuthConsent.objects.filter(user=user, application=app, expires__gt=timezone.now()).first()
        self.approved = set(consent.scopes.split()) if consent else set()
        response = super().dispatch(request, *args, **kwargs)
        code = parse_qs(urlsplit(response.get('Location', '')).query).get('code')
        if code:
            grant = Grant.objects.get(code=code[0], user=user, application=app)
            if not valid(root, user):
                transaction.set_rollback(True)
                return HttpResponse(status=403)
            if grant.expires > root.expires:
                grant.expires = root.expires
                grant.save(update_fields=['expires'])
            LoginLink.objects.create(parent=root, grant=grant)
            if request.method == 'POST':
                OAuthConsent.objects.update_or_create(
                    user=user, application=app,
                    defaults={'scopes': ' '.join(sorted(self.approved.union(grant.scope.split()))),
                              'expires': timezone.now() + timedelta(days=90)},
                )
        return response

    def validate_authorization_request(self, request):
        scopes, self.credentials = super().validate_authorization_request(request)
        return scopes, self.credentials

    def render_to_response(self, context, **kwargs):
        scopes = context['scopes']
        if self.request.method == 'GET' and scopes and set(scopes) <= self.approved:
            uri, *_ = self.create_authorization_response(self.request, ' '.join(scopes), self.credentials, True)
            return self.redirect(uri, context['application'])
        if scopes:
            descriptions = settings.OAUTH2_PROVIDER['SCOPES']
            context['scopes_descriptions'] = [descriptions[s] for s in scopes if s not in self.approved]
        return super().render_to_response(context, **kwargs)


class WebServer(Server):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.auth_grant.refresh_token = False


class WebToken(TokenView):
    server_class = WebServer


# Tách cache OAuthLib của Android khỏi server Web không cấp refresh.
class AndroidToken(TokenView):
    pass


def checksum(value):
    return hashlib.sha256(value.encode()).hexdigest()


def invalid():
    return JsonResponse({'error': 'invalid_grant'}, status=400)


@csrf_exempt
@require_POST
@transaction.atomic
def token(request):
    data = request.POST
    app = client(data.get('client_id'))
    if not app or any(len(data.getlist(k)) != 1 for k in data):
        return invalid()
    web = is_web(app)
    rotating = data.get('grant_type') == 'refresh_token'
    if rotating and not web:
        old = RefreshToken.objects.filter(application=app, token_checksum=checksum(data.get('refresh_token', ''))).first()
        if not old or not old.token_family:
            return invalid()
        links = LoginLink.objects.filter(family=old.token_family)
    elif data.get('grant_type') == 'authorization_code' and data.get('redirect_uri') == app.redirect_uris:
        links = LoginLink.objects.filter(grant__code=data.get('code', ''), grant__application=app)
    else:
        return invalid()
    link = links.select_related('parent').first()
    if not link or not link.parent_id or not link.parent.is_root():
        return invalid()
    user = lock_user(link.parent.user_id)
    root = LoginLink.objects.select_for_update().filter(pk=link.parent_id, application=app).first()
    if not valid(root, user, not rotating) or not links.filter(pk=link.pk).exists():
        return invalid()
    if rotating and old.user_id != user.pk:
        return invalid()
    if not rotating and (link.grant.user_id != user.pk or link.grant.expires <= timezone.now()):
        return invalid()

    view = WebToken if web else AndroidToken
    response = view.as_view()(request)
    if response.status_code != 200:
        if not rotating:
            transaction.set_rollback(True)
        return response
    result = json.loads(response.content)
    access = AccessToken.objects.get(token_checksum=checksum(result['access_token']), user=user, application=app)
    if web:
        if 'refresh_token' in result or RefreshToken.objects.filter(access_token=access).exists():
            raise ValueError
        if access.expires > root.expires:
            remaining = int((root.expires - timezone.now()).total_seconds())
            if remaining <= 0:
                transaction.set_rollback(True)
                return invalid()
            access.expires = root.expires
            access.save(update_fields=['expires'])
            result['expires_in'] = remaining
        LoginLink.objects.create(parent=root, access=access)
    else:
        family = RefreshToken.objects.get(access_token=access, user=user, application=app).token_family
        if not family or (rotating and family != link.family):
            raise ValueError
        if not rotating:
            LoginLink.objects.create(parent=root, family=family)
    if not valid(root, user, not rotating):
        transaction.set_rollback(True)
        return invalid()
    result["session_label"] = session_label(root)
    response.content = json.dumps(result)
    return response


@csrf_exempt
@require_POST
@transaction.atomic
def revoke(request):
    if not client(request.POST.get("client_id")):
        return JsonResponse({"error": "invalid_client"}, status=400)
    return RevokeTokenView.as_view()(request)


@transaction.atomic
def prune(user_id):
    user = lock_user(user_id)
    now = timezone.now()
    Grant.objects.filter(user=user, expires__lte=now).delete()
    refresh = RefreshToken.objects.filter(user=user)
    cutoff = now - timedelta(seconds=oauth2_settings.REFRESH_TOKEN_EXPIRE_SECONDS)
    active = refresh.filter(revoked=None, access_token__expires__gt=cutoff, token_family__isnull=False)
    expired = LoginLink.objects.filter(parent__user=user, family__isnull=False).exclude(
        family__in=active.values('token_family'))
    for link in expired:
        RefreshToken.revoke_family(link.family)
        family = refresh.filter(token_family=link.family)
        if not family.filter(revoked__gt=now - timedelta(days=7)).exists():
            family.delete()
            link.delete()
    AccessToken.objects.filter(user=user, expires__lte=now, refresh_token=None).delete()
    LoginLink.objects.filter(user=user, expires__lte=now, links=None).delete()
