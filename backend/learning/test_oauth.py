import uuid, secrets, base64, hashlib, sys, json, datetime, threading
from urllib.parse import urlencode, urlsplit, parse_qs
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth.models import Permission
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.db import connection, connections, transaction, IntegrityError
from oauth2_provider.models import Application, Grant, AccessToken, RefreshToken
import cloudinary
from cloudinary.exceptions import Error
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from rest_framework.exceptions import APIException

from .models import LoginLink, OAuthConsent, User
from .oauth import checksum, lock_user, prune, end_session, revoke_all, permitted, revoke_roots
from .tests import image_file, configure_upload

PROFILE = "/users/current-user/"
PASSWORD = "/users/change-password/"

CLIENTS = {
    "web": ("review-web", "https://web.example.test/cb"),
    "android": ("review-android", "https://android.example.test/cb"),
}


def log(*a):
    print(*a, file=sys.__stdout__, flush=True)

def rand():
    return secrets.token_urlsafe(48)

def newclient():
    return Client(enforce_csrf_checks=True, raise_request_exception=False)

def person(role=User.STUDENT, active=True):
    u = User.objects.create_user(username='temp'+secrets.token_hex(6), password=pw, role=role, is_active=active, is_staff=role == User.ADMIN)
    return u

def form_post(c, path, data):
    return c.post(path, data, secure=True, HTTP_ORIGIN='https://testserver', HTTP_X_CSRFTOKEN=c.cookies['csrftoken'].value)

def exit_session(c):
    return form_post(c, '/accounts/logout/', {}).status_code

def post(url, d):
    r = newclient().post(url, urlencode(d), content_type='application/x-www-form-urlencoded', secure=True)
    if r.exc_info:
        raise r.exc_info[1]
    out = r.json() if 'json' in r.get('Content-Type', '') and r.content else {}
    return r.status_code, out

def exchange(a, req, **kw):
    d = {'grant_type':'authorization_code', 'client_id':a.client_id, 'redirect_uri':a.redirect_uris, 'code':req["code"], 'code_verifier':req["verifier"]}
    d.update(kw)
    return post('/o/token/', d)

def refresh(a, tok):
    return post('/o/token/', dict(grant_type='refresh_token', client_id=a.client_id, refresh_token=tok))

def revoke(a, tok, kind='refresh_token'):
    return post('/o/revoke_token/', dict(client_id=a.client_id, token_type_hint=kind, token=tok))[0]

def at(t):
    return patch('django.utils.timezone.now', return_value=t)

def after(t, sec):
    return t+datetime.timedelta(seconds=sec)

def tab(c):
    other = newclient()
    other.cookies.update(c.cookies)
    return other

def measure(name, func):
    with CaptureQueriesContext(connection) as queries:
        result = func()
    log('queries', name, len(queries))
    return result

def account(t, method="get", owner=None, data=None, multipart=False):
    if method == "post" and data and "new_password" in data:
        data = {"confirm": data["new_password"], **data}
    url = PASSWORD if method == "post" else PROFILE
    if owner:
        url += "?id=" + str(owner)
    kwargs = {"secure": True, "HTTP_AUTHORIZATION": "Bearer " + t["access_token"]}
    if multipart:
        kwargs.update(data=encode_multipart(BOUNDARY, data), content_type=MULTIPART_CONTENT)
    elif data is not None:
        kwargs.update(data=json.dumps(data), content_type="application/json")
    r = getattr(newclient(), method)(url, **kwargs)
    if r.exc_info:
        raise r.exc_info[1]
    return r

def change_admin(c, u, **values):
    data = dict(username=u.username, role=u.role, is_active='on')
    data.update(values)
    if not data['is_active']:
        del data['is_active']
    return form_post(c, '/admin/learning/user/'+str(u.pk)+'/change/', data)

def reset_admin(c, u):
    new = "Aa1!" + rand()
    return form_post(c, '/admin/learning/user/'+str(u.pk)+'/password/',
                          dict(password1=new, password2=new, usable_password='true'))


pw = "Aa1!" + rand()
read, edit, change = 'profile.read', 'profile.edit', 'password.change'
scope3 = ' '.join((read, edit, change))


class Scenario:
    def setUp(self):
        super().setUp()
        self.web, self.android = [
            Application.objects.create(
                name=label, client_id=key, redirect_uris=uri, client_secret='',
                client_type=Application.CLIENT_PUBLIC,
                authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
                skip_authorization=False,
            ) for label, (key, uri) in settings.OAUTH_CLIENTS.items()
        ]

    def login(self, u, app=None, remember=False, password=pw):
        c = newclient()
        path = '/accounts/login/'
        client_id = (app or self.web).client_id
        page = c.get(path, {"client_id": client_id}, secure=True)
        self.assertEqual(page.status_code, 200)
        r = form_post(c, path, dict(username=u.username, password=password, client_id=client_id,
                                    remember="on" if remember else ""))
        self.assertEqual(r.status_code, 204)
        return c

    def ask(self, c, a, scope=read, mut=None, consent=True, csrf=True, auto=False, stop=False, origin='https://testserver'):
        v = rand()
        state = rand()
        d = {'response_type':'code', 'client_id':a.client_id, 'redirect_uri':a.redirect_uris, 'scope':scope, 'state':state,
             'code_challenge':base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().rstrip('='),
             'code_challenge_method':'S256'}
        if auto:
            d['approval_prompt']='auto'
        if mut:
            for k, val in mut.items():
                if val is None:
                    d.pop(k, None)
                else:
                    d[k] = val
        url = '/o/authorize/'
        r = c.get(url, d, secure=True)
        if r.exc_info:
            raise r.exc_info[1]
        form = r.status_code == 200 and b'authorizationForm' in r.content
        if form and not stop:
            f = r.context['form']
            data = {h.name:h.value() for h in f.hidden_fields() if h.value() is not None}
            if consent:
                data['allow']='Authorize'
            if csrf:
                data['csrfmiddlewaretoken']=c.cookies['csrftoken'].value
            r = c.post(url, data, secure=True, HTTP_ORIGIN=origin)
        if r.exc_info:
            raise r.exc_info[1]
        loc = r.get('Location', '')
        q = parse_qs(urlsplit(loc).query)
        code = q.get('code', [None])[0]
        if code:
            self.assertEqual(loc.split('?')[0], a.redirect_uris)
            self.assertEqual(q.get('state'), [state])
        err = q.get('error', [''])[0]
        return {
            "code": code, "verifier": v, "status": r.status_code, "form": form,
            "error": err, "state": state, "returned_state": q.get("state", [None])[0],
            "login": loc.startswith("/accounts/login/"),
        }

    def issue(self, c, a, s=read):
        r = self.ask(c, a, s)
        self.assertTrue(r["code"])
        self.assertEqual(r["status"], 302)
        n, t = exchange(a, r)
        self.assertEqual(n, 200)
        self.assertIn('access_token', t)
        return t

    def get(self, t=None, c=None, expect=None):
        c = c or newclient()
        h = {'HTTP_AUTHORIZATION':'Bearer '+t['access_token']} if t else {}
        r = c.get(PROFILE, secure=True, **h)
        if r.exc_info:
            raise r.exc_info[1]
        if expect is not None:
            self.assertEqual(r.json(), {
                "id": expect.pk, "username": expect.username, "role": expect.role, "email": expect.email,
                "first_name": expect.first_name, "last_name": expect.last_name, "avatar": None,
            })
        return r.status_code

    def together(self, *jobs):
        barrier = threading.Barrier(len(jobs), timeout=15)
        def work(job):
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT CONNECTION_ID()')
                    ident = cursor.fetchone()[0]
                barrier.wait()
                return ident, job()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            done = list(pool.map(work, jobs))
        self.assertEqual(len({row[0] for row in done}), len(jobs))
        return [r[1] for r in done]

    def manager(self):
        qt = person(User.ADMIN)
        qt.is_superuser=True
        qt.save()
        c = newclient()
        logged_in = c.login(username=qt.username, password=pw)
        self.assertTrue(logged_in)
        c.get('/admin/', secure=True)
        return c


@override_settings(OAUTH_CLIENTS=CLIENTS)
class OAuthTests(Scenario, TestCase):
    def test_tabs(self):
        u = person()
        a = measure('login', lambda:self.login(u))
        a2=tab(a)
        b = self.login(u)
        req = measure('consent', lambda:self.ask(a, self.web))
        self.assertTrue(req["form"])
        self.assertTrue(req["code"])
        n, t = measure('exchange', lambda:exchange(self.web, req))
        self.assertEqual(n, 200)
        self.assertNotIn('refresh_token', t)
        self.assertFalse(Grant.objects.filter(code=req["code"]).exists())
        self.assertFalse(LoginLink.objects.filter(parent__user=u, access=None, grant=None, family=None).exists())
        self.assertFalse(RefreshToken.objects.filter(user=u).exists())
        status = measure('bearer', lambda:self.get(t, expect=u))
        self.assertEqual(status, 200)
        authorization = self.ask(b, self.web, auto=True, stop=True)
        self.assertTrue(authorization["code"])
        b1=self.issue(b, self.web)
        t2=self.issue(a2, self.web)
        pending = measure('F5', lambda:self.ask(a2, self.web, stop=True))
        self.assertTrue(pending["code"])
        self.assertFalse(pending["form"])
        status = measure('exit', lambda:exit_session(a))
        self.assertEqual(status, 204)
        self.assertEqual(self.get(t), 401)
        self.assertEqual(self.get(t2), 401)
        status = exchange(self.web, pending)[0]
        self.assertEqual(status, 400)
        authorization = self.ask(a2, self.web)
        self.assertFalse(authorization["code"])
        self.assertEqual(self.get(b1, expect=u), 200)
        renewed = self.issue(b, self.web)
        self.assertEqual(self.get(renewed), 200)
        status = self.get(self.issue(self.login(person()), self.web))
        self.assertEqual(status, 200)

    def test_rotate(self):
        u = person()
        t = self.issue(self.login(u, self.android), self.android)
        self.assertEqual(self.get(t), 200)
        status = refresh(self.web, t['refresh_token'])[0]
        self.assertEqual(status, 400)
        n, next_t = measure('refresh', lambda:refresh(self.android, t['refresh_token']))
        self.assertEqual(n, 200)
        self.assertEqual(self.get(next_t), 200)
        self.assertEqual(self.get(t), 401)
        self.assertNotEqual(next_t['refresh_token'], t['refresh_token'])
        status = refresh(self.android, t['refresh_token'])[0]
        self.assertEqual(status, 400)
        self.assertEqual(self.get(next_t), 401)
        status = refresh(self.android, next_t['refresh_token'])[0]
        self.assertEqual(status, 400)

    def test_protocol(self):
        u = person()
        for app in (self.web, self.android):
            c = self.login(u, app)
            for bad in [{'redirect_uri':
                app.redirect_uris+'?extra=1'}, {'code_challenge':None},
                       {'code_challenge_method':None}, {'code_challenge_method':'plain'}, {'state':None}]:
                authorization = self.ask(c, app, mut=bad)
                self.assertEqual(authorization["status"], 400)
            authorization = self.ask(c, app, csrf=False)
            self.assertEqual(authorization["status"], 403)
            authorization = self.ask(c, app, origin='https://wrong.example.test')
            self.assertEqual(authorization["status"], 403)
            authorization = self.ask(c, app, consent=False)
            self.assertEqual(authorization["error"], 'access_denied')
            req = self.ask(c, app)
            states = {req["state"]}
            def callback(value):
                if value not in states:
                    return None
                states.remove(value)
                return exchange(app, req)[0]
            self.assertIsNone(callback(rand()))
            self.assertTrue(Grant.objects.filter(code=req["code"]).exists())
            status = exchange(app, req, code_verifier=rand())[0]
            self.assertEqual(status, 400)
            status = exchange(app, req, redirect_uri=app.redirect_uris+'/')[0]
            self.assertEqual(status, 400)
            status = exchange(app, req, client_id=rand())[0]
            self.assertEqual(status, 400)
            initial = callback(req["returned_state"])
            repeat = callback(req["returned_state"])
            self.assertEqual(initial, 200)
            self.assertIsNone(repeat)
            status = exchange(app, req)[0]
            self.assertEqual(status, 400)
            authorization = self.ask(c, self.android if app == self.web else self.web)
            self.assertFalse(authorization["code"])
        for path in ['applications/', 'applications/register/', 'authorized_tokens/', 'introspect/']:
            self.assertEqual(c.get('/o/'+path, secure=True).status_code, 404)
        status = refresh(self.web, rand())[0]
        self.assertEqual(status, 400)

    def test_saved_consent(self):
        user = person()
        browser = self.login(user)
        self.assertEqual(self.ask(browser, self.web, consent=False)["error"], "access_denied")
        self.assertFalse(OAuthConsent.objects.exists())
        self.issue(browser, self.web)
        consent = OAuthConsent.objects.get()
        self.assertEqual((consent.expires - timezone.now()).days, 89)
        self.assertEqual(exit_session(browser), 204)
        browser = self.login(user)
        self.assertTrue(self.ask(browser, self.web, stop=True)["code"])
        self.assertEqual(OAuthConsent.objects.get().expires, consent.expires)
        self.assertTrue(self.ask(self.login(person()), self.web, stop=True)["form"])
        self.assertTrue(self.ask(self.login(user, self.android), self.android, stop=True)["form"])
        self.issue(browser, self.web, edit)
        self.assertTrue(self.ask(browser, self.web, stop=True)["code"])
        OAuthConsent.objects.update(expires=timezone.now())
        self.assertTrue(self.ask(browser, self.web, stop=True)["form"])
        self.issue(browser, self.web, edit)
        self.assertEqual(OAuthConsent.objects.get().scopes, edit)

    def test_consent(self):
        u = person()
        a = self.login(u)
        authorization = self.ask(a, self.web)
        self.assertTrue(authorization["form"])
        authorization = self.ask(a, self.web, auto=True, stop=True)
        self.assertFalse(authorization["form"])
        authorization = self.ask(a, self.web, scope3, consent=False)
        self.assertEqual(authorization["error"], 'access_denied')
        authorization = self.ask(a, self.web, scope3, stop=True)
        self.assertTrue(authorization["form"])
        authorization = self.ask(a, self.web, scope3)
        self.assertTrue(authorization["code"])
        authorization = self.ask(a, self.web, edit, stop=True)
        self.assertTrue(authorization["code"])
        authorization = self.ask(self.login(u), self.web, auto=True, stop=True)
        self.assertTrue(authorization["code"])
        authorization = self.ask(newclient(), self.web)
        self.assertTrue(authorization["login"])
        status = a.post('/accounts/logout/', secure=True).status_code
        self.assertEqual(status, 403)

    def test_deadlines(self):
        u = person()
        for remember, limit in [(False, 28800), (True, 604800)]:
            start = timezone.now()
            with at(start):
                a = self.login(u, remember=remember)
                cookie = a.cookies['sessionid']
                self.assertEqual(bool(cookie['max-age']), remember)
                self.assertTrue(cookie['secure'])
                self.assertTrue(cookie['httponly'])
                if remember:
                    self.assertEqual(int(cookie['max-age']), limit)
                root = LoginLink.objects.get(pk=a.session['root'])
                self.assertEqual(root.expires, after(start, limit))
            with at(after(start, 100)):
                t = self.issue(a, self.web)
                self.assertEqual(t['expires_in'], 1800)
                self.assertEqual(AccessToken.objects.get(token_checksum=checksum(t['access_token'])).expires, after(start, 1900))
                session = a.session
                session['extra']=True
                session.save()
            for sec in [1799, 1800, 1801]:
                with at(after(start, 100+sec)):
                    self.assertEqual(self.get(t), (200 if sec<1800 else 401))
                    authorization = self.ask(a, self.web, stop=True)
                    self.assertTrue(authorization["code"])
            with at(after(start, limit-10)):
                near = self.issue(a, self.web)
                self.assertEqual(near['expires_in'], 10)
                self.assertEqual(self.get(near), 200)
                self.assertEqual(AccessToken.objects.get(token_checksum=checksum(near['access_token'])).expires, root.expires)
                pending = [self.ask(a, self.web) for _ in range(2)]
                self.assertEqual(Grant.objects.get(code=pending[0]["code"]).expires, root.expires)
            with at(after(start, limit-1)):
                last = self.issue(a, self.web)
                self.assertEqual(last['expires_in'], 1)
                self.assertEqual(self.get(last), 200)
            for offset in [0, 1]:
                with at(after(start, limit+offset)):
                    authorization = self.ask(a, self.web)
                    self.assertFalse(authorization["code"])
                    self.assertEqual(self.get(near), 401)
                    self.assertEqual(self.get(last), 401)
                    status = exchange(self.web, pending[offset])[0]
                    self.assertEqual(status, 400)
            root.refresh_from_db()
            self.assertEqual(root.expires, after(start, limit))

    def test_android_limits(self):
        u = person()
        for rotated in [False, True]:
            for sec in [604799, 604800, 604801]:
                start = timezone.now()
                with at(start):
                    a = self.login(u, self.android, remember=True)
                    self.assertFalse(a.cookies['sessionid']['max-age'])
                    t = self.issue(a, self.android)
                if rotated:
                    start = after(start, 43200)
                    with at(start):
                        n, t = refresh(self.android, t['refresh_token'])
                        self.assertEqual(n, 200)
                with at(after(start, sec)):
                    n, t = refresh(self.android, t['refresh_token'])
                    self.assertEqual(n, (200 if sec<604800 else 400))
                    if n == 200:
                        self.assertEqual(self.get(t), 200)

    def test_expired_android_admin(self):
        app = self.android
        user = person()
        start = timezone.now()
        with at(start):
            self.issue(self.login(user, app), app)
        with at(after(start, 604800)):
            admin = self.manager()
            path = f"/admin/oauth2_provider/application/{app.pk}/change/"
            data = dict(name=app.name, client_id=app.client_id, redirect_uris=app.redirect_uris + "/new",
                        client_type=app.client_type, registration_source=app.registration_source,
                        authorization_grant_type=app.authorization_grant_type, _save="Save")
            old = RefreshToken.objects.get(user=user)
            self.assertIsNone(old.revoked)
            self.assertEqual(form_post(admin, path, data).status_code, 403)
            prune(user.pk)
            self.assertEqual(form_post(admin, path, data).status_code, 302)
            app.refresh_from_db()
            self.assertEqual(app.redirect_uris, data["redirect_uris"])
            old.refresh_from_db()
            self.assertIsNotNone(old.revoked)

    def test_prune_keeps_active_families(self):
        app = self.android
        user, other = person(), person()
        start = timezone.now()
        with at(start):
            self.issue(self.login(user, app), app)
            old = RefreshToken.objects.get(user=user)
        with at(after(start, 604740)):
            active = self.issue(self.login(user, app), app)
            independent = self.issue(self.login(other, app), app)
        with at(after(start, 604800)):
            prune(user.pk)
            old.refresh_from_db()
            self.assertIsNotNone(old.revoked)
            self.assertTrue(LoginLink.objects.filter(family=old.token_family).exists())
            path = f"/admin/oauth2_provider/application/{app.pk}/delete/"
            self.assertEqual(form_post(self.manager(), path, {"post": "yes"}).status_code, 403)
            for pair in [active, independent]:
                self.assertEqual(self.get(pair), 200)
                self.assertEqual(refresh(app, pair["refresh_token"])[0], 200)
            self.assertTrue(RefreshToken.objects.filter(pk=old.pk, revoked=old.revoked).exists())

    def test_account_routes(self):
        u = person()
        token = self.issue(self.login(u), self.web, scope3)
        headers = {"secure": True, "HTTP_AUTHORIZATION": "Bearer " + token["access_token"]}
        c = newclient()
        options = c.options(PROFILE, **headers)
        rejected = c.post(PROFILE, {}, content_type="application/json", **headers)
        self.assertEqual(options.status_code, 200)
        self.assertEqual(rejected.status_code, 405)
        self.assertNotIn("POST", options.json().get("actions", {}))
        for response in [options, rejected]:
            self.assertEqual(set(response["Allow"].replace(" ", "").split(",")), {"GET", "PATCH", "OPTIONS"})

        for url in ["/users/", PASSWORD]:
            response = c.options(url, **headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(set(response["Allow"].replace(" ", "").split(",")), {"POST", "OPTIONS"})

        for url, methods in [(PROFILE, ["put", "delete"]), (PASSWORD, ["get", "patch", "delete"])]:
            for method in methods:
                self.assertEqual(getattr(c, method)(url, **headers).status_code, 405)
        for method, url in [("patch", PROFILE), ("post", PASSWORD)]:
            send = getattr(c, method)
            self.assertEqual(send(url, "x", content_type="text/plain", **headers).status_code, 415)
            self.assertEqual(send(url, {}, content_type="application/json", secure=True).status_code, 401)
        self.assertEqual(c.post(PASSWORD, {"old_password": pw}, **headers).status_code, 415)
        self.assertEqual(self.get({"access_token": rand()}), 401)
        self.assertEqual(c.get(PROFILE, {"access_token": token["access_token"]}, secure=True).status_code, 401)
        admin = self.manager()
        self.assertEqual(admin.patch(PROFILE, "{}", content_type="application/json", secure=True).status_code, 401)
        self.assertEqual(self.get(token, c=admin, expect=u), 200)

    def test_partial_profile(self):
        a, b = person(), person(User.LECTURER)
        for user, other in [(a, b), (b, a)]:
            user.email = user.username + "@example.org"
            user.save(update_fields=["email"])
            browser = self.login(user)
            reader = self.issue(browser, self.web)
            writer = self.issue(browser, self.web, edit)
            self.assertEqual(self.get(reader, expect=user), 200)
            for field, name in [("first_name", "Hà"), ("last_name", "Nguyễn")]:
                r = account(writer, "patch", data={field: name})
                self.assertEqual((r.status_code, r.content), (204, b""))
                setattr(user, field, name)
                self.assertEqual(self.get(reader, expect=user), 200)
            for key in ["id", "user_id", "username", "email", "password", "role", "is_active", "is_staff",
                        "is_superuser", "groups", "user_permissions", "level_description", "other"]:
                r = account(writer, "patch", data={"first_name": "Sai", key: other.pk})
                self.assertEqual(r.status_code, 400)
            for data in [{}, [], {"last_name": "  "}, {"first_name": None}, {"last_name": 123},
                         {"avatar": None}, {"avatar": "https://example.org/a.jpg"}, {"first_name": "a" * 151}]:
                self.assertEqual(account(writer, "patch", data=data).status_code, 400)
            self.assertEqual(self.get(reader, expect=user), 200)
            before = other.first_name, other.last_name, other.email
            other.refresh_from_db()
            self.assertEqual((other.first_name, other.last_name, other.email), before)

    def test_password_rules(self):
        user = person()
        token = self.issue(self.login(user), self.web, scope3)
        valid = {"old_password": pw, "new_password": "Aa1!" + rand()}
        for data in [{}, {"old_password": pw}, {**valid, "id": user.pk}, {**valid, "old_password": rand()},
                     *[{**valid, "new_password": value} for value in (pw, "123", " " * 20, None, 123456789)]]:
            r = account(token, "post", data=data)
            self.assertEqual(r.status_code, 400)
            self.assertNotIn(pw.encode(), r.content)
        user.refresh_from_db()
        self.assertTrue(user.check_password(pw))
        self.assertEqual(self.get(token), 200)
        new = " Aa1!" + rand() + " "
        r = account(token, "post", data={**valid, "new_password": new})
        self.assertEqual((r.status_code, r.content), (204, b""))
        user.refresh_from_db()
        self.assertTrue(user.check_password(new))
        self.assertFalse(user.check_password(new.strip()))
        self.assertEqual(self.get(token), 401)
        fresh = self.issue(self.login(user, password=new), self.web)
        self.assertEqual(self.get(fresh, expect=user), 200)

    def test_owner(self):
        u, v = person(), person(User.LECTURER)
        self.assertEqual(self.get(), 401)
        for user in [u, v]:
            c = self.login(user)
            password_token = None
            for scope in [read, edit, change]:
                t = self.issue(c, self.web, scope)
                self.assertEqual(account(t, 'get').status_code, (200 if scope == read else 403))
                r = account(t, 'patch', data={'first_name': 'Updated'})
                self.assertEqual(r.status_code, (204 if scope == edit else 403))
                if scope == edit:
                    self.assertFalse(r.content)
                if scope == change:
                    password_token = t
                else:
                    status = account(t, 'post', data={}).status_code
                    self.assertEqual(status, 403)
                if scope == read:
                    status = account(t, 'get', owner=(u if user == v else v).pk).status_code
                    self.assertEqual(status, 403)
            status = account(password_token, 'post', data={'old_password': pw, 'new_password': 'Aa1!' + rand()}).status_code
            self.assertEqual(status, 204)
            self.assertEqual(self.get(password_token), 401)
        self.assertEqual(self.get(c=self.manager()), 401)

    def test_flags(self):
        for bad in [dict(is_staff=True), dict(is_superuser=True), dict(role=User.ADMIN), dict(is_active=False)]:
            u = person()
            a = self.login(u)
            t = self.issue(a, self.web)
            pending = self.ask(a, self.web)
            m = self.issue(self.login(u, self.android), self.android)
            User.objects.filter(pk=u.pk).update(**bad)
            authorization = self.ask(a, self.web)
            self.assertFalse(authorization["code"])
            status = exchange(self.web, pending)[0]
            self.assertEqual(status, 400)
            status = refresh(self.android, m['refresh_token'])[0]
            self.assertEqual(status, 400)
            self.assertIn(self.get(t), (401, 403))
            self.assertIn(self.get(m), (401, 403))
            User.objects.filter(pk=u.pk).update(is_staff=False, is_superuser=False, role=User.STUDENT, is_active=True)

    def test_admin(self):
        path = '/admin/oauth2_provider/application/'
        admin = self.manager()
        self.assertEqual(admin.get(path, secure=True).status_code, 200)
        other = person(User.ADMIN)
        c = newclient()
        logged_in = c.login(username=other.username, password=pw)
        self.assertTrue(logged_in)
        self.assertEqual(c.get(path, secure=True).status_code, 403)
        authorization = self.ask(admin, self.web)
        self.assertEqual(authorization["status"], 403)
        status = exit_session(admin)
        self.assertEqual(status, 403)
        status = form_post(admin, '/accounts/login/', dict(client_id=self.web.client_id)).status_code
        self.assertEqual(status, 403)
        self.assertEqual(admin.get(path, secure=True).status_code, 200)
        a = self.login(person())
        self.assertEqual(a.get(path, secure=True).status_code, 302)
        status = self.get(self.issue(a, self.web))
        self.assertEqual(status, 200)

    def test_all(self):
        admin = self.manager()
        other = self.issue(self.login(person()), self.web)
        for mode in ['lock', 'role', 'password', 'password_api']:
            u = person()
            a = self.login(u)
            b = self.login(u)
            t = self.issue(a, self.web, scope3)
            tb = self.issue(b, self.web)
            pending = self.ask(a, self.web)
            m = self.issue(self.login(u, self.android), self.android)
            if mode == 'lock':
                status = change_admin(admin, u, is_active=False).status_code
                self.assertEqual(status, 302)
                self.assertFalse(User.objects.get(pk=u.pk).is_active)
                status = change_admin(admin, u).status_code
                self.assertEqual(status, 302)
                self.assertTrue(User.objects.get(pk=u.pk).is_active)
            elif mode == 'role':
                status = change_admin(admin, u, role=User.LECTURER).status_code
                self.assertEqual(status, 302)
                self.assertEqual(User.objects.get(pk=u.pk).role, User.LECTURER)
                status = change_admin(admin, u).status_code
                self.assertEqual(status, 302)
                self.assertEqual(User.objects.get(pk=u.pk).role, User.STUDENT)
            elif mode == 'password':
                status = reset_admin(admin, u).status_code
                self.assertEqual(status, 302)
                self.assertNotEqual(User.objects.get(pk=u.pk).password, u.password)
            else:
                status = account(t, 'post', data={'old_password':pw, 'new_password':'Aa1!' + rand()}).status_code
                self.assertEqual(status, 204)
            self.assertEqual(self.get(t), 401)
            self.assertEqual(self.get(tb), 401)
            self.assertEqual(self.get(m), 401)
            authorization = self.ask(a, self.web)
            self.assertFalse(authorization["code"])
            authorization = self.ask(b, self.web)
            self.assertFalse(authorization["code"])
            status = exchange(self.web, pending)[0]
            self.assertEqual(status, 400)
            status = refresh(self.android, m['refresh_token'])[0]
            self.assertEqual(status, 400)
            self.assertEqual(self.get(other), 200)
            self.assertEqual(admin.get('/admin/', secure=True).status_code, 200)

    def test_revoke_endpoint(self):
        u = person()
        for app in [self.web, self.android]:
            t = self.issue(self.login(u, app), app)
            self.assertEqual(self.get(t), 200)
            status = revoke(app, t['access_token'], 'access_token')
            self.assertEqual(status, 200)
            self.assertEqual(self.get(t), 401)
            if app == self.android:
                status = refresh(app, t['refresh_token'])[0]
                self.assertEqual(status, 400)

    def test_identity(self):
        u = person()
        a = self.login(u)
        both = self.issue(a, self.web, scope3)
        superuser = person(User.ADMIN)
        superuser.is_superuser=True
        superuser.save()
        attempt = form_post(tab(a), '/admin/login/', dict(username=superuser.username, password=pw))
        self.assertEqual(attempt.status_code, 403)
        self.assertEqual(self.get(both, expect=u), 200)
        authorization = self.ask(a, self.web)
        self.assertTrue(authorization["code"])
        status = account(both, 'post', data={'old_password':rand(), 'new_password':'Aa1!' + rand()}).status_code
        self.assertEqual(status, 400)
        self.assertEqual(self.get(both), 200)
        status = account(both, 'patch', owner=superuser.pk, data={'first_name': 'Updated'}).status_code
        self.assertEqual(status, 403)
        status = account(both, 'post', owner=superuser.pk, data={'old_password':pw, 'new_password':'Aa1!' + rand()}).status_code
        self.assertEqual(status, 403)
        self.assertFalse(User.objects.get(pk=superuser.pk).first_name)
        status = exit_session(a)
        self.assertEqual(status, 204)
        self.assertEqual(self.get(both), 401)
        status = account(both, 'patch').status_code
        self.assertEqual(status, 401)

    def test_independent_android(self):
        u = person()
        a = self.login(u, self.android)
        b = self.login(u, self.android)
        ta = self.issue(a, self.android)
        tb = self.issue(b, self.android)
        status = exit_session(a)
        self.assertEqual(status, 204)
        self.assertEqual(self.get(ta), 401)
        status = refresh(self.android, ta['refresh_token'])[0]
        self.assertEqual(status, 400)
        self.assertEqual(self.get(tb), 200)
        status = refresh(self.android, tb['refresh_token'])[0]
        self.assertEqual(status, 200)

    def check_relogin(self, reason):
        user = person()
        start = timezone.now()
        remember = reason == 'week'
        with at(start):
            browser = self.login(user, remember=remember)
            old_id = browser.session['root']
            access = self.issue(browser, self.web)
            pending = self.ask(browser, self.web)
            admin = self.manager()
            if reason == 'lock':
                status = change_admin(admin, user, is_active=False).status_code
                self.assertEqual(status, 302)
                status = change_admin(admin, user).status_code
                self.assertEqual(status, 302)
            elif reason == 'role':
                status = change_admin(admin, user, role=User.LECTURER).status_code
                self.assertEqual(status, 302)
                user.refresh_from_db()
                self.assertEqual(user.role, User.LECTURER)
            elif reason == 'missing':
                LoginLink.objects.get(pk=old_id).delete()
            elif reason == 'revoked':
                LoginLink.objects.filter(pk=old_id).update(revoked=True)
        elapsed = {'day': 28800, 'week': 604800}.get(reason, 10)
        with at(after(start, elapsed)):
            other = self.issue(self.login(user), self.web)
            self.assertIn(self.get(access), [401, 403])
            status = exchange(self.web, pending)[0]
            self.assertEqual(status, 400)
            authorization = self.ask(browser, self.web, stop=True)
            self.assertIsNone(authorization["code"])
            path = '/accounts/login/'
            browser.get(path, secure=True)
            response = form_post(browser, path, dict(username=user.username, password=pw, client_id=self.web.client_id))
            self.assertEqual(response.status_code, 204)
            self.assertNotEqual(browser.session['root'], old_id)
            self.assertNotIn('approved', browser.session)
            authorization = self.ask(browser, self.web, stop=True)
            self.assertTrue(authorization["code"])
            fresh = self.issue(browser, self.web)
            self.assertEqual(self.get(fresh, expect=user), 200)
            self.assertIn(self.get(access), [401, 403])
            self.assertEqual(self.get(other, expect=user), 200)
            self.assertEqual(admin.get('/admin/', secure=True).status_code, 200)

    def test_relogin_8h(self):
        self.check_relogin('day')

    def test_relogin_7d(self):
        self.check_relogin('week')

    def test_relogin_lock(self):
        self.check_relogin('lock')

    def test_relogin_role(self):
        self.check_relogin('role')

    def test_relogin_missing(self):
        self.check_relogin('missing')

    def test_relogin_revoked(self):
        self.check_relogin('revoked')

    def test_client_policy(self):
        user = person()
        self.web.name = 'android'
        self.web.save()
        self.android.name = 'web'
        self.android.save()
        browser = self.login(user)
        token = self.issue(browser, self.web)
        self.assertNotIn('refresh_token', token)
        mobile = self.issue(self.login(user, self.android), self.android)
        self.assertIn('refresh_token', mobile)
        self.assertEqual(self.get(token), 200)
        self.assertEqual(self.get(mobile), 200)
        pending = self.ask(browser, self.web)
        wrong_id = self.web.client_id.upper()
        authorization = self.ask(browser, self.web, mut={'client_id':wrong_id}, stop=True)
        self.assertEqual(authorization["status"], 403)
        status = exchange(self.web, pending, client_id=wrong_id)[0]
        self.assertEqual(status, 400)
        for key, value in [('redirect_uris', self.web.redirect_uris + '/other'),
                           ('client_type', Application.CLIENT_CONFIDENTIAL),
                           ('skip_authorization', True), ('client_id', 'unknown-id')]:
            row = Application.objects.filter(pk=self.web.pk)
            row.update(**{key: value})
            self.assertEqual(self.get(token), 403)
            authorization = self.ask(browser, self.web, stop=True)
            self.assertFalse(authorization["code"])
            status = exchange(self.web, pending)[0]
            self.assertEqual(status, 400)
            row.update(**{key: getattr(self.web, key)})
        status = exchange(self.web, pending)[0]
        self.assertEqual(status, 200)

    def test_application_admin(self):
        path = '/admin/oauth2_provider/application/'
        admin = self.manager()
        staff = person(User.ADMIN)
        staff.user_permissions.set(Permission.objects.filter(content_type__app_label='oauth2_provider'))
        limited = newclient()
        signed = limited.login(username=staff.username, password=pw)
        self.assertTrue(signed)
        limited.get('/admin/', secure=True)
        data = dict(name='web', client_id='unconfigured', redirect_uris=self.web.redirect_uris,
                    client_type=Application.CLIENT_PUBLIC, registration_source=self.web.registration_source,
                    authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE, _save='Save')
        self.assertEqual(admin.get(path+'add/', secure=True).status_code, 200)
        added = form_post(admin, path+'add/', data)
        self.assertEqual(added.status_code, 302)
        obj = Application.objects.get(client_id=data['client_id'])
        edit_url = path+str(obj.pk)+'/change/'
        delete_url = path+str(obj.pk)+'/delete/'
        data['name'] = 'changed'
        for url in [path, path+'add/', edit_url, delete_url]:
            self.assertEqual(limited.get(url, secure=True).status_code, 403)
            status = form_post(limited, url, data).status_code
            self.assertEqual(status, 403)
        bulk = dict(action='delete_selected', _selected_action=str(obj.pk), post='yes', index='0')
        status = form_post(limited, path, bulk).status_code
        self.assertEqual(status, 403)
        status = form_post(admin, path, bulk).status_code
        self.assertEqual(status, 200)
        obj.refresh_from_db()
        self.assertEqual(obj.name, 'web')
        status = form_post(admin, edit_url, data).status_code
        self.assertEqual(status, 302)
        obj.refresh_from_db()
        self.assertEqual(obj.name, 'changed')
        c = newclient()
        c.get('/accounts/login/', secure=True)
        user = person()
        bad = form_post(c, '/accounts/login/', dict(username=user.username, password=pw, client_id=obj.client_id))
        self.assertEqual(bad.status_code, 403)
        status = form_post(admin, delete_url, {'post':'yes'}).status_code
        self.assertEqual(status, 302)
        self.assertFalse(Application.objects.filter(pk=obj.pk).exists())

    def test_server_session(self):
        user = person()
        a = self.login(user)
        other = self.issue(self.login(user), self.web)
        mobile = self.issue(self.login(user, self.android), self.android)
        token = self.issue(a, self.web)
        pending = self.ask(a, self.web)
        lost = newclient()
        authorization = self.ask(lost, self.web)
        self.assertTrue(authorization["login"])
        self.assertEqual(self.get(token), 200)
        ended = end_session(a.session)
        self.assertTrue(ended)
        self.assertEqual(self.get(token), 401)
        status = exchange(self.web, pending)[0]
        self.assertEqual(status, 400)
        authorization = self.ask(a, self.web)
        self.assertTrue(authorization["login"])
        self.assertEqual(self.get(other), 200)
        status = refresh(self.android, mobile['refresh_token'])[0]
        self.assertEqual(status, 200)
        admin = self.manager()
        ended = end_session(admin.session)
        self.assertFalse(ended)
        self.assertEqual(admin.get('/admin/', secure=True).status_code, 200)


    def test_direct_logins(self):
        for reason in ("expired", "missing", "revoked"):
            for admin in (False, True):
                user = person(User.LECTURER)
                browser = self.login(user)
                old = self.issue(browser, self.web)
                old_pk = browser.session["root"]
                root = LoginLink.objects.get(pk=old_pk)
                other = self.issue(self.login(user), self.web)
                if reason == "missing":
                    root.delete()
                elif reason == "revoked":
                    with transaction.atomic():
                        revoke_roots(LoginLink.objects.filter(pk=old_pk))
                else:
                    LoginLink.objects.filter(pk=old_pk).update(expires=timezone.now())
                path = "/admin/login/" if admin else "/accounts/login/"
                account = person(User.ADMIN) if admin else user
                response = form_post(browser, path, dict(
                    username=account.username, password=pw, client_id=self.web.client_id))
                self.assertEqual(response.status_code, 302 if admin else 204)
                self.assertEqual(browser.session["_auth_user_id"], str(account.pk))
                self.assertNotIn("approved", browser.session)
                self.assertIn(self.get(old), [401, 403])
                self.assertEqual(self.get(other), 200)
                if admin:
                    self.assertNotIn("root", browser.session)
                    self.assertEqual(browser.get("/admin/", secure=True).status_code, 200)
                else:
                    self.assertNotEqual(browser.session["root"], old_pk)
                    approval = self.ask(browser, self.web, stop=True)
                    self.assertTrue(approval["code"])

    def test_admin_with_stale_key(self):
        admin = self.manager()
        identity = admin.session["_auth_user_id"]
        session = admin.session
        session["root"] = 999999
        session["approved"] = [read]
        session.save()
        admin.get("/admin/login/", secure=True)
        self.assertEqual(admin.session["_auth_user_id"], identity)
        self.assertNotIn("root", admin.session)
        self.assertEqual(admin.get("/admin/", secure=True).status_code, 200)

    def test_active_application(self):
        admin = self.manager()
        user = person()
        for app in [self.web, self.android]:
            browser = self.login(user, app)
            token = self.issue(browser, app)
            base = f"/admin/oauth2_provider/application/{app.pk}/"
            data = dict(name=app.name, client_id=app.client_id, redirect_uris=app.redirect_uris,
                        client_type=app.client_type, registration_source=app.registration_source,
                        authorization_grant_type=app.authorization_grant_type, _save="Save")
            for change in [dict(client_id="changed"), dict(redirect_uris=app.redirect_uris+"/other"),
                           dict(client_type=Application.CLIENT_CONFIDENTIAL),
                           dict(authorization_grant_type=Application.GRANT_CLIENT_CREDENTIALS),
                           dict(skip_authorization="on")]:
                result = form_post(admin, base+"change/", {**data, **change})
                self.assertIn(result.status_code, [403, 200])
                if result.status_code == 200:
                    self.assertTrue(result.context["adminform"].form.errors)
                app.refresh_from_db()
                self.assertTrue(permitted(app))
            result = form_post(admin, base+"delete/", {"post": "yes"})
            self.assertEqual(result.status_code, 403)
            self.assertEqual(self.get(token), 200)
            ended = exit_session(browser)
            self.assertEqual(ended, 204)
            result = form_post(admin, base+"delete/", {"post": "yes"})
            self.assertEqual(result.status_code, 302)
            self.assertFalse(Application.objects.filter(pk=app.pk).exists())

    def test_unconfigured(self):
        admin = self.manager()
        browser = self.login(person())
        pending = self.ask(browser, self.web)
        with override_settings(OAUTH_CLIENTS={"web": (None, None), "android": (None, None)}):
            login_page = newclient().get("/accounts/login/", secure=True)
            self.assertEqual(login_page.status_code, 403)
            reply = self.ask(browser, self.web, stop=True)
            self.assertEqual(reply["status"], 403)
            status, _ = exchange(self.web, pending)
            self.assertEqual(status, 400)
            self.assertEqual(admin.get("/admin/", secure=True).status_code, 200)
            self.assertEqual(newclient().post("/users/", {}, secure=True).status_code, 400)

    def test_login_return(self):
        u = person()
        browser = newclient()
        verifier = rand()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query = dict(response_type="code", client_id=self.web.client_id, redirect_uri=self.web.redirect_uris,
                     scope=read, state=rand(), code_challenge=challenge, code_challenge_method="S256")
        response = browser.get("/o/authorize/", query, secure=True)
        self.assertEqual(response.status_code, 302)
        page = browser.get(response.url, secure=True)
        self.assertContains(page, 'name="remember"')
        self.assertNotContains(page, "checked")
        attrs = dict(username=u.username, password=pw, client_id=self.web.client_id)
        unsafe = form_post(browser, "/accounts/login/", dict(attrs, next="https://wrong.example.test/"))
        self.assertEqual(unsafe.status_code, 400)
        no_csrf = browser.post("/accounts/login/", attrs, secure=True)
        self.assertEqual(no_csrf.status_code, 403)
        result = form_post(browser, "/accounts/login/", dict(attrs, next=page.context["next"]))
        self.assertEqual(result.status_code, 302)
        approval = browser.get(result.url, secure=True)
        self.assertContains(approval, "authorizationForm")

    def test_routes_closed(self):
        for route in ["/probe/", "/exit/", "/contract/", "/o/applications/", "/o/authorized_tokens/"]:
            self.assertEqual(newclient().get(route, secure=True).status_code, 404)


@override_settings(OAUTH_CLIENTS=CLIENTS)
class OAuthTransactionTests(Scenario, TransactionTestCase):
    def test_profile_avatar(self):
        destroy = self.enterContext(patch("cloudinary.uploader.destroy", return_value={"result": "ok"}))
        user = person()
        token = self.issue(self.login(user), self.web, scope3)
        configure_upload(self)
        upload = self.enterContext(patch("cloudinary.uploader.upload_resource"))
        for data in [{"first_name": ["A", "B"]}, {"first_name": " ", "avatar": image_file()},
                     {"last_name": "A", "avatar": ""}, {"avatar": [image_file(), image_file()]},
                     {"avatar": image_file("PNG", 2097153)}, {"avatar": SimpleUploadedFile("a.jpg", b"bad")},
                     {"avatar": image_file("GIF")}, {"avatar": image_file(), "email": "a@example.org"}]:
            with self.subTest(fields=list(data)):
                self.assertEqual(account(token, "patch", data=data, multipart=True).status_code, 400)
        upload.assert_not_called()

        uploading = threading.Event()
        edited = threading.Event()

        def edit_last_name():
            self.assertTrue(uploading.wait(10))
            r = account(token, "patch", data={"last_name": "Trần"})
            edited.set()
            return r.status_code

        def upload_image(file, **options):
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual(file.tell(), 0)
            uploading.set()
            self.assertTrue(edited.wait(10))
            return cloudinary.CloudinaryResource("sample", version="1", format="png", type="upload",
                                                 resource_type="image")

        upload.side_effect = upload_image
        data = {"first_name": "Hà", "avatar": image_file("PNG", 2097152)}
        r, status = self.together(lambda: account(token, "patch", data=data, multipart=True), edit_last_name)
        self.assertEqual(status, 204)
        self.assertEqual((r.status_code, r.content), (204, b""))
        upload.assert_called_once()
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.last_name), ("Hà", "Trần"))
        self.assertEqual(account(token, "patch", data={"first_name": "Anh"}).status_code, 204)
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.last_name, user.avatar.public_id), ("Anh", "Trần", "sample"))
        self.assertEqual(account(token).json()["avatar"], "https://res.cloudinary.com/demo/image/upload/v1/sample.png")
        upload.side_effect = Error("private error")
        data = {"first_name": "Sai", "avatar": image_file("JPEG")}
        r = account(token, "patch", data=data, multipart=True)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(b"private error", r.content)
        upload.side_effect = None
        upload.return_value = cloudinary.CloudinaryResource("incomplete")
        data["avatar"] = image_file()
        self.assertEqual(account(token, "patch", data=data, multipart=True).status_code, 503)
        upload.return_value = cloudinary.CloudinaryResource("replacement", version="2", format="jpg",
                                                          type="upload", resource_type="image")
        with patch.object(User, "save", side_effect=IntegrityError()):
            data["avatar"] = image_file()
            self.assertEqual(account(token, "patch", data=data, multipart=True).status_code, 500)
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.avatar.public_id), ("Anh", "sample"))
        self.assertEqual(upload.call_count, 4)
        r = account(token, "patch", data={"avatar": image_file("JPEG")}, multipart=True)
        self.assertEqual((r.status_code, r.content), (204, b""))
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.avatar.public_id), ("Anh", "replacement"))
        self.assertEqual(upload.call_count, 5)
        destroy.assert_called_once_with("replacement", timeout=10)
        self.assertEqual(account(token).json()["avatar"], "https://res.cloudinary.com/demo/image/upload/v2/replacement.jpg")

    def test_permissions_during_upload(self):
        destroy = self.enterContext(patch("cloudinary.uploader.destroy", return_value={"result": "ok"}))
        configure_upload(self)
        for event in ["logout", "expire", "scope", "role", "lock", "root", "client"]:
            with self.subTest(event=event):
                user = person()
                browser = self.login(user)
                token = self.issue(browser, self.web, scope3)

                def upload(file, **options):
                    self.assertFalse(connection.in_atomic_block)
                    if event == "logout":
                        self.assertEqual(exit_session(browser), 204)
                    elif event == "expire":
                        AccessToken.objects.filter(user=user).update(expires=timezone.now())
                    elif event == "scope":
                        AccessToken.objects.filter(user=user).update(scope=read)
                    elif event == "role":
                        User.objects.filter(pk=user.pk).update(role=User.LECTURER)
                    elif event == "lock":
                        User.objects.filter(pk=user.pk).update(is_active=False)
                    elif event == "root":
                        LoginLink.objects.filter(user=user).update(revoked=True)
                    else:
                        Application.objects.filter(pk=self.web.pk).update(skip_authorization=True)
                    return cloudinary.CloudinaryResource("unused", type="upload", resource_type="image")

                with patch("cloudinary.uploader.upload_resource", side_effect=upload) as send:
                    data = {"first_name": "Sai", "avatar": image_file()}
                    r = account(token, "patch", data=data, multipart=True)
                    send.assert_called_once()
                self.assertIn(r.status_code, (401, 403))
                user.refresh_from_db()
                self.assertEqual(user.first_name, "")
                self.assertFalse(user.avatar)
                destroy.assert_called_once_with("unused", timeout=10)
                destroy.reset_mock()

    def test_password_rollback(self):
        user, other = person(), person(User.LECTURER)
        independent = self.issue(self.login(other), self.web)
        save = User.save
        revoke = RefreshToken.revoke_family

        def fail_after_save(instance, **kwargs):
            save(instance, **kwargs)
            self.assertTrue(connection.in_atomic_block)
            raise APIException("Lỗi sau lưu.")

        def fail_during_revoke(family):
            revoke(family)
            self.assertFalse(Grant.objects.filter(user=user).exists())
            self.assertFalse(AccessToken.objects.filter(user=user).exists())
            raise APIException("Lỗi khi thu hồi.")

        for fault in [patch.object(User, "save", fail_after_save),
                      patch.object(RefreshToken, "revoke_family", side_effect=fail_during_revoke)]:
            browser = self.login(user)
            token = self.issue(browser, self.web, scope3)
            pending = self.ask(browser, self.web)
            mobile = self.issue(self.login(user, self.android), self.android)
            with fault:
                result = account(token, "post", data={"old_password": pw, "new_password": "Aa1!" + rand()})
            self.assertEqual(result.status_code, 500)
            user.refresh_from_db()
            self.assertTrue(user.check_password(pw))
            for pair in [token, mobile, independent]:
                self.assertEqual(self.get(pair), 200)
            self.assertEqual(exchange(self.web, pending)[0], 200)
            self.assertTrue(self.ask(browser, self.web, stop=True)["code"])
            self.assertEqual(refresh(self.android, mobile["refresh_token"])[0], 200)
            with transaction.atomic():
                revoke_all(lock_user(user.pk))

    def test_password_race(self):
        user, other = person(), person(User.LECTURER)
        a, b = self.login(user), self.login(user)
        first = self.issue(a, self.web, scope3)
        second = self.issue(b, self.web, scope3)
        pending = self.ask(b, self.web)
        mobile = self.issue(self.login(user, self.android), self.android, scope3)
        independent = self.issue(self.login(other, self.android), self.android)
        choices = ["Aa1!" + rand(), "Aa1!" + rand()]

        def change_with(token, password):
            data = {"old_password": pw, "new_password": password}
            return account(token, "post", data=data).status_code

        results = self.together(lambda: change_with(first, choices[0]), lambda: change_with(mobile, choices[1]))
        self.assertEqual(results.count(204), 1)
        self.assertIn(results[1 - results.index(204)], (401, 403))
        user.refresh_from_db()
        self.assertTrue(user.check_password(choices[results.index(204)]))
        self.assertFalse(user.check_password(pw))
        for browser in [a, b]:
            self.assertFalse(self.ask(browser, self.web, stop=True)["code"])
        for pair in [first, second, mobile]:
            self.assertEqual(self.get(pair), 401)
        self.assertEqual(exchange(self.web, pending)[0], 400)
        self.assertEqual(refresh(self.android, mobile["refresh_token"])[0], 400)
        self.assertEqual(self.get(independent), 200)
        self.assertEqual(refresh(self.android, independent["refresh_token"])[0], 200)

    def test_reuse_race(self):
        u = person()
        for i in range(3):
            first = self.issue(self.login(u, self.android), self.android)
            def rotate():
                return refresh(self.android, first['refresh_token'])
            results = self.together(rotate, rotate)
            self.assertEqual(sorted(n for n, _ in results), [200, 400])
            successor = next(t for n, t in results if n == 200)
            self.assertEqual(self.get(first), 401)
            self.assertEqual(self.get(successor), 401)
            status = refresh(self.android, successor['refresh_token'])[0]
            self.assertEqual(status, 400)
            self.assertFalse(RefreshToken.objects.filter(user=u, revoked=None).exists())

    def test_rollback(self):
        for app in [self.web, self.android]:
            u = person()
            a = self.login(u, app)
            with patch.object(LoginLink.objects, 'create', side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    self.ask(a, app)
            self.assertFalse(Grant.objects.filter(user=u).exists())
            req = self.ask(a, app)
            with patch.object(LoginLink.objects, 'create', side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    exchange(app, req)
            self.assertTrue(Grant.objects.filter(user=u, code=req["code"], loginlink__parent__user=u).exists())
            self.assertFalse(AccessToken.objects.filter(user=u).exists())
            self.assertFalse(RefreshToken.objects.filter(user=u).exists())
            n, t = exchange(app, req)
            self.assertEqual(n, 200)
            self.assertEqual(self.get(t), 200)

    def test_dangling(self):
        u = person()
        a = self.login(u)
        r = self.ask(a, self.web)
        link = LoginLink.objects.get(grant__code=r["code"])
        with self.assertRaises(IntegrityError), transaction.atomic():
            LoginLink.objects.create(parent=link.parent, grant=link.grant)
        link.delete()
        status = exchange(self.web, r)[0]
        self.assertEqual(status, 400)
        t = self.issue(a, self.web)
        LoginLink.objects.filter(access__user=u).delete()
        self.assertIn(self.get(t), (401, 403))

    def test_prune(self):
        u = person()
        start = timezone.now()
        with at(start):
            a = self.login(u)
            t = self.issue(a, self.web)
            pending = self.ask(a, self.web)
            m = self.issue(self.login(u, self.android), self.android)
            n, next_m = refresh(self.android, m['refresh_token'])
            self.assertEqual(n, 200)
        with at(after(start, 603001)):
            prune(u.pk)
            self.assertFalse(Grant.objects.filter(user=u).exists())
            self.assertEqual(self.get(t), 401)
            status = exchange(self.web, pending)[0]
            self.assertEqual(status, 400)
            self.assertFalse(LoginLink.objects.filter(user=u, application=self.web).exists())
            self.assertTrue(RefreshToken.objects.filter(user=u, revoked__isnull=False).exists())
            status = refresh(self.android, m['refresh_token'])[0]
            self.assertEqual(status, 400)
            status = refresh(self.android, next_m['refresh_token'])[0]
            self.assertEqual(status, 400)
            prune(u.pk)
            self.assertEqual(RefreshToken.objects.filter(user=u).count(), 2)
        with at(after(start, 1207802)):
            prune(u.pk)
            self.assertFalse(LoginLink.objects.filter(user=u).exists())
            self.assertFalse(RefreshToken.objects.filter(user=u).exists())
            self.assertFalse(AccessToken.objects.filter(user=u).exists())
            status = refresh(self.android, next_m['refresh_token'])[0]
            self.assertEqual(status, 400)

    def test_revoke_races(self):
        admin = self.manager()
        for action in ['issue', 'code', 'refresh', 'patch']:
            for revoke_first in (False, True):
                u = person()
                app = self.android if action == 'refresh' else self.web
                a = self.login(u, app)
                second = tab(a)
                t = self.issue(a, app, scope3)
                req = self.ask(a, app)
                def use():
                    if action == 'issue':
                        return self.ask(second, app, stop=True)
                    if action == 'code':
                        return exchange(app, req)
                    if action == 'refresh':
                        return refresh(app, t['refresh_token'])
                    return account(t, 'patch', data={'first_name': 'Updated'}).status_code
                def stop():
                    if action == 'refresh':
                        return change_admin(admin, u, is_active=False).status_code
                    if action == 'patch':
                        return reset_admin(admin, u).status_code
                    return exit_session(a)
                held = threading.Event()
                started = threading.Event()
                def first():
                    with transaction.atomic():
                        lock_user(u.pk)
                        held.set()
                        ready = started.wait(10)
                        self.assertTrue(ready)
                        return stop() if revoke_first else use()
                def last():
                    ready = held.wait(10)
                    self.assertTrue(ready)
                    started.set()
                    return use() if revoke_first else stop()
                x, y = self.together(first, last)
                result, end = (y, x) if revoke_first else (x, y)
                self.assertEqual(end, (302 if action in ['refresh', 'patch'] else 204))
                self.assertEqual(self.get(t), 401)
                status = exchange(app, req)[0]
                self.assertEqual(status, 400)
                if action == 'issue':
                    self.assertNotEqual(bool(result["code"]), revoke_first)
                    if result["code"]:
                        status = exchange(app, result)[0]
                        self.assertEqual(status, 400)
                elif action == 'patch':
                    u.refresh_from_db()
                    self.assertIn(result, ([401, 403] if revoke_first else [204]))
                    self.assertEqual(u.first_name, '' if revoke_first else 'Updated')
                else:
                    self.assertEqual(result[0], (400 if revoke_first else 200))
                    if result[0] == 200:
                        self.assertEqual(self.get(result[1]), 401)
                        if app == self.android:
                            status = refresh(app, result[1]['refresh_token'])[0]
                            self.assertEqual(status, 400)
                self.assertFalse(AccessToken.objects.filter(user=u).exists())
                self.assertFalse(Grant.objects.filter(user=u).exists())
                self.assertFalse(RefreshToken.objects.filter(user=u, revoked=None).exists())

    def test_near_exchange(self):
        u = person()
        start = timezone.now()
        with at(start):
            c = self.login(u)
            self.issue(c, self.web)
        with at(after(start, 28799)):
            req = self.ask(c, self.web)
            original = LoginLink.objects.create
            def delayed(**kw):
                result = original(**kw)
                if 'access' in kw:
                    clock.return_value=after(start, 28800)
                return result
            with at(after(start, 28799)) as clock, patch.object(LoginLink.objects, 'create', side_effect=delayed):
                status = exchange(self.web, req)[0]
                self.assertEqual(status, 400)
            self.assertFalse(AccessToken.objects.filter(user=u, expires__gt=after(start, 1800)).exists())
        with at(after(start, 28801)):
            prune(u.pk)
            authorization = self.ask(c, self.web)
            self.assertFalse(authorization["code"])
            status = exchange(self.web, req)[0]
            self.assertEqual(status, 400)
            self.assertFalse(LoginLink.objects.filter(user=u).exists())

    def test_links_committed(self):
        user = person()
        browser = self.login(user)
        session = LoginLink.objects.get(pk=browser.session['root'])
        a = self.ask(browser, self.web)
        grant = Grant.objects.get(code=a["code"])
        child = LoginLink.objects.get(grant=grant)
        self.assertTrue(session.is_root())
        self.assertEqual(child.parent_id, session.pk)
        self.assertEqual(child.grant.user_id, session.user_id)
        self.assertEqual(child.grant.application_id, session.application_id)
        self.assertFalse(connection.in_atomic_block)
        for bad in [{}, {'user': user, 'application': self.web}, {'user': user, 'expires': session.expires},
                    {'parent': session}, {'parent': child, 'grant': grant},
                    {'user': user, 'expires': session.expires, 'application': self.web, 'grant': grant},
                    {'parent': session, 'grant': grant, 'family': uuid.uuid4()},
                    {'parent': session, 'access_id': -1}, {'parent': session, 'family': uuid.uuid4()}]:
            with self.assertRaises(ValidationError):
                LoginLink.objects.create(**bad)
        child.parent = child
        with self.assertRaises(ValidationError):
            child.save()
        for wrong in [self.login(person()), self.login(user, self.android)]:
            with self.assertRaises(ValidationError):
                LoginLink.objects.create(parent_id=wrong.session['root'], grant=grant)
        status, token = exchange(self.web, a)
        self.assertEqual(status, 200)
        self.assertFalse(LoginLink.objects.filter(pk=child.pk).exists())
        link = session.links.get()
        self.assertEqual(link.access.user_id, user.pk)
        self.assertEqual(link.access.application_id, session.application_id)
        self.assertIsNone(link.grant_id)
        self.assertIsNone(link.family)
        self.assertEqual(self.get(token), 200)
        mobile = self.login(user, self.android)
        pair = self.issue(mobile, self.android)
        family = RefreshToken.objects.get(token_checksum=checksum(pair['refresh_token'])).token_family
        self.assertEqual(LoginLink.objects.get(family=family).parent_id, mobile.session['root'])
        with self.assertRaises(ValidationError):
            LoginLink.objects.create(parent=session, family=family)
        with self.assertRaises(ValidationError):
            LoginLink.objects.create(parent_id=mobile.session['root'], access=link.access)
        self.assertFalse(LoginLink.objects.filter(parent__isnull=False, parent__parent__isnull=False).exists())
        self.assertFalse(LoginLink.objects.filter(parent__isnull=False, grant=None, access=None, family=None).exists())
        LoginLink.objects.filter(family=family).delete()
        status = refresh(self.android, pair['refresh_token'])[0]
        self.assertEqual(status, 400)
        self.assertEqual(self.get(pair), 403)

    def test_cost(self):
        for count in [1, 5, 20]:
            user = person()
            browser = self.login(user)
            tokens = [self.issue(browser, self.web) for _ in range(count)]
            self.assertEqual(LoginLink.objects.filter(parent__user=user).count(), count)
            status = measure('GET-'+str(count), lambda: self.get(tokens[-1]))
            self.assertEqual(status, 200)
            status = measure('logout-'+str(count), lambda: exit_session(browser))
            self.assertEqual(status, 204)
            self.assertFalse(AccessToken.objects.filter(user=user).exists())
            user = person()
            sessions = [self.login(user) for _ in range(count)]
            for client in sessions:
                self.issue(client, self.web)
            def stop():
                with transaction.atomic():
                    revoke_all(lock_user(user.pk))
            measure('all-'+str(count), stop)
            self.assertFalse(AccessToken.objects.filter(user=user).exists())
            self.assertFalse(LoginLink.objects.filter(user=user, revoked=False).exists())
            self.assertEqual(LoginLink.objects.filter(user=user, revoked=True).count(), count)
            with at(after(timezone.now(), 28801)):
                measure('prune-'+str(count), lambda: prune(user.pk))
            self.assertFalse(LoginLink.objects.filter(user=user).exists())


@override_settings(OAUTH_CLIENTS=CLIENTS)
class LogoutTests(Scenario, TestCase):
    path = "/accounts/logout/confirm/"

    def test_bound_session(self):
        user = person()
        a = self.login(user)
        b = self.login(user)
        token = self.issue(a, self.web)
        other = self.issue(b, self.web)
        second = self.issue(tab(a), self.web)
        pending = self.ask(a, self.web)
        data = {"label": token["session_label"]}
        self.assertEqual(token["session_label"], second["session_label"])
        self.assertNotEqual(token["session_label"], other["session_label"])
        page = a.get(self.path, secure=True)
        self.assertEqual(page.status_code, 200)
        for value in [data["label"], token["access_token"], a.session.session_key, pending["verifier"]]:
            self.assertNotContains(page, value)
        self.assertEqual(a.post(self.path, data, secure=True).status_code, 403)
        self.assertEqual(form_post(b, self.path, data).status_code, 403)
        self.assertEqual(form_post(a, self.path, {}).status_code, 403)
        self.assertEqual(self.get(token), 200)
        self.assertEqual(form_post(a, self.path, data).status_code, 200)
        self.assertEqual(self.get(token), 401)
        self.assertEqual(self.get(second), 401)
        self.assertEqual(exchange(self.web, pending)[0], 400)
        self.assertEqual(self.get(other), 200)
        self.assertTrue(self.ask(a, self.web)["login"])

    def test_bound_android(self):
        user = person()
        c = self.login(user, self.android)
        issued = self.issue(c, self.android)
        status, rotated = refresh(self.android, issued["refresh_token"])
        self.assertEqual(status, 200)
        self.assertEqual(issued["session_label"], rotated["session_label"])
        web = self.login(user)
        data = {"label": self.issue(web, self.web)["session_label"]}
        self.assertEqual(form_post(c, self.path, data).status_code, 403)
        data["label"] = rotated["session_label"]
        self.assertEqual(form_post(c, self.path, data).status_code, 200)
        self.assertEqual(refresh(self.android, rotated["refresh_token"])[0], 400)

    def test_no_substitute_for_login(self):
        user = person()
        c = self.login(user)
        data = {"label": self.issue(c, self.web)["session_label"]}
        for u in [None, person(User.ADMIN), person()]:
            browser = newclient()
            if u:
                browser.force_login(u)
            browser.get('/admin/login/', secure=True)
            browser.cookies['csrftoken'] = c.cookies['csrftoken'].value
            key = browser.cookies.get('sessionid')
            self.assertEqual(form_post(browser, self.path, data).status_code, 403)
            self.assertEqual(browser.cookies.get('sessionid'), key)
