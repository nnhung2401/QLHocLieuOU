import hashlib
import hmac
import secrets
import time
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qsl, urlencode, urlsplit

from django.db import DatabaseError, connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from oauth2_provider.models import AccessToken
from rest_framework.test import APIClient

from .admin import admin_site
from .models import Enrollment, OnlineClass, Payment, PaymentEvent, Subject, User
from .payments import SANDBOX
from .test_oauth import CLIENTS, Scenario, person


IPN = "/api/payments/vnpay/ipn/"
RETURN = "/api/payments/vnpay/return/"


@override_settings(OAUTH_CLIENTS=CLIENTS, VNPAY_TMN_CODE="TEST0001", VNPAY_PAYMENT_URL=SANDBOX,
                   VNPAY_RETURN_URL="https://testserver" + RETURN, ALLOWED_HOSTS=["testserver"])
class PaymentTests(Scenario, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.secret = secrets.token_hex(24)
        self.enterContext(override_settings(VNPAY_HASH_SECRET=self.secret))
        self.teacher = person(User.LECTURER)
        self.user = person()
        self.course = OnlineClass.objects.create(title="Lớp phí", fee=125000, teacher=self.teacher,
                                                 subject=Subject.objects.create(name="M"))
        self.detail = f"/classes/{self.course.pk}/"
        self.api = self.client_for(self.user)
        response = self.api.post(self.detail + "enroll/")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "PENDING")
        self.entry = Enrollment.objects.get()
        self.path = f"/enrollments/{self.entry.pk}/payments/"

    def client_for(self, user, scope="payment.read payment.write"):
        token = self.issue(self.login(user), self.web, "profile.read class.enroll class.read " + scope)
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION="Bearer " + token["access_token"])
        return api

    def create(self):
        result = self.api.post(self.path, {}, format="json")
        self.assertEqual(result.status_code, 201, result.content[:90])
        self.order = Payment.objects.get(pk=result.json()["id"])
        self.read = f"/payments/{self.order.pk}/"
        return result.json()

    def callback(self, **changes):
        fields = dict(TmnCode="TEST0001", Amount="12500000", BankCode="NCB", TransactionNo="123456",
                      ResponseCode="00", TransactionStatus="00", TxnRef=self.order.order_ref,
                      PayDate=timezone.localtime().strftime("%Y%m%d%H%M%S"), CardType="ATM",
                      OrderInfo="Hoc phi " + self.order.order_ref)
        fields.update(changes)
        query = {"vnp_" + k: v for k, v in fields.items() if v is not None}
        message = urlencode(sorted(query.items())).encode()
        query["vnp_SecureHash"] = hmac.new(self.secret.encode(), message, hashlib.sha512).hexdigest()
        return query

    def notify(self, **changes):
        return APIClient().get(IPN, self.callback(**changes), secure=True).json()["RspCode"]

    def check(self, status, active=False, review=False):
        self.order.refresh_from_db()
        self.entry.refresh_from_db()
        self.assertEqual(self.order.status, status)
        self.assertEqual(self.order.needs_review, review)
        self.assertEqual(bool(self.order.paid_at), status == "SUCCESS")
        self.assertEqual(self.entry.status, "ACTIVE" if active else "PENDING")

    def test_fee_and_retry(self):
        free = OnlineClass.objects.create(title="Miễn phí", teacher=self.teacher, subject=self.course.subject)
        path = f"/classes/{free.pk}/enroll/"
        key = self.api.post(path).json()["id"]
        self.assertEqual(self.api.post(f"/enrollments/{key}/payments/").status_code, 409)
        self.assertFalse(Payment.objects.exists())
        self.assertNotIn("materials", self.api.get(self.detail).json())
        for data in ({"amount": 1}, {"url": "https://example.invalid"}, {"mock": True}):
            self.assertEqual(self.api.post(self.path, data, format="json").status_code, 400)
        obj = self.create()
        self.assertEqual(urlsplit(obj["url"]).hostname, "sandbox.vnpaytest.vn")
        fields = dict(parse_qsl(urlsplit(obj["url"]).query))
        signature = fields.pop("vnp_SecureHash")
        self.assertEqual(signature, hmac.new(self.secret.encode(), urlencode(sorted(fields.items())).encode(),
                                              hashlib.sha512).hexdigest())
        self.assertEqual(fields["vnp_Amount"], "12500000")
        self.assertEqual(fields["vnp_ReturnUrl"], "https://testserver" + RETURN)
        self.assertNotIn(self.secret, str(obj))
        self.assertEqual(self.api.post(self.path).json(), obj)
        self.assertEqual(self.api.get(self.detail).json()["payment_id"], obj["id"])
        self.assertNotIn("url", self.api.get(self.read).json())
        OnlineClass.objects.filter(pk=self.course.id).update(fee=250000)
        self.assertEqual(self.api.post(self.path).json()["amount"], "125000")
        self.assertEqual(Payment.objects.count(), 1)

    def test_proxy(self):
        header = {"HTTP_X_FORWARDED_FOR": "192.0.2.15"}
        direct = self.api.post(self.path, **header)
        self.assertIn("vnp_IpAddr=127.0.0.1&", direct.json()["url"])
        with override_settings(SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
            proxied = self.api.post(self.path, **header)
            self.assertIn("vnp_IpAddr=192.0.2.15&", proxied.json()["url"])
            self.assertEqual(self.api.post(self.path, HTTP_X_FORWARDED_FOR="a,b").status_code, 503)
            self.assertEqual(Payment.objects.count(), 1)

    def test_owner(self):
        self.create()
        for user, scope, code in [(person(), "payment.read payment.write", 404),
                                  (self.teacher, "payment.read payment.write", 403),
                                  (self.user, "material.read", 403)]:
            client = self.client_for(user, scope)
            self.assertEqual(client.post(self.path).status_code, code)
            self.assertEqual(client.get(self.read).status_code, code)
        self.assertEqual(self.api.patch(self.read, {"status": "SUCCESS"}, format="json").status_code, 405)
        AccessToken.objects.update(expires=timezone.now())
        self.assertEqual(self.api.get(self.read).status_code, 401)
        self.assertEqual(self.api.post(self.path).status_code, 401)

    def test_missing(self):
        with override_settings(VNPAY_PAYMENT_URL="https://example.invalid/paymentv2/vpcpay.html"):
            self.assertEqual(self.api.post(self.path).status_code, 503)
        for name in ("VNPAY_PAYMENT_URL", "VNPAY_TMN_CODE", "VNPAY_HASH_SECRET", "VNPAY_RETURN_URL"):
            with override_settings(**{name: ""}):
                self.assertFalse(self.api.get(self.detail).json()["payment_available"])
                self.assertEqual(self.api.post(self.path).status_code, 503)
        self.assertEqual(self.api.post(self.path + "?mock=1").status_code, 400)
        self.assertFalse(Payment.objects.exists())
        self.course.active = False
        self.course.save()
        self.assertEqual(self.api.post(self.path).status_code, 404)

    def test_return(self):
        self.create()
        data = self.callback()
        data["next"] = "https://example.invalid"
        for active in (False, True):
            result = APIClient().get(RETURN, data, secure=True)
            self.assertEqual(result.url, "/app/?payment=check")
            if not active:
                self.check("PENDING")
                self.assertFalse(PaymentEvent.objects.exists())
                self.assertEqual(self.notify(), "00")
        self.check("SUCCESS", True)
        stamp = self.order.paid_at
        self.assertEqual(self.notify(), "02")
        self.assertEqual(self.notify(), "02")
        self.check("SUCCESS", True)
        self.assertEqual(stamp, self.order.paid_at)
        self.assertEqual(PaymentEvent.objects.count(), 2)
        self.assertEqual(self.api.post(self.path).status_code, 409)
        self.assertIn("materials", self.api.get(self.detail).json())
        self.assertEqual(self.api.post(self.detail + "enroll/").status_code, 200)

    def test_parallel(self):
        other = self.client_for(self.user)
        jobs = [lambda api=api: api.post(self.path).status_code for api in (self.api, other)]
        self.assertCountEqual(self.together(*jobs), [200, 201])
        self.order = Payment.objects.get()
        self.assertCountEqual(self.together(self.notify, self.notify), ["00", "02"])
        self.check("SUCCESS", True)
        self.assertEqual(PaymentEvent.objects.filter(outcome="APPLIED").count(), 1)

    def test_bad(self):
        self.create()
        client = APIClient()
        bad = self.callback()
        bad["vnp_Amount"] = "100"
        self.assertEqual(client.get(IPN, bad, secure=True).json()["RspCode"], "97")
        self.assertEqual(client.get(IPN, self.callback()).json()["RspCode"], "97")
        self.assertEqual(client.post(IPN, {}, secure=True).status_code, 405)
        self.assertEqual(client.get(IPN + "?vnp_Amount=1&" + urlencode(self.callback()), secure=True).json()["RspCode"], "97")
        for change in (dict(TmnCode="OTHER000"), dict(TransactionNo=None), dict(Amount="-1"),
                       dict(CardType="x" * 21), dict(TransactionStatus=None), dict(BankCode="")):
            with self.subTest(change=change):
                self.assertEqual(self.notify(**change), "97")
        self.assertEqual(self.notify(PayDate="20261232000000"), "99")
        self.assertEqual(self.notify(TxnRef="Unknown"), "01")
        self.assertFalse(PaymentEvent.objects.exists())
        self.assertEqual(self.notify(Amount="999"), "04")
        self.assertEqual(self.notify(), "99")
        self.check("PENDING", review=True)
        self.assertEqual(self.api.post(self.path).status_code, 409)

    def test_fail_cancel(self):
        for code, status in [("51", "FAILED"), ("24", "CANCELLED")]:
            self.create()
            self.assertEqual(self.notify(ResponseCode=code, TransactionStatus="02"), "00")
            self.check(status)
            self.assertNotIn("materials", self.api.get(self.detail).json())
        self.assertEqual(self.notify(), "02")
        self.check("CANCELLED", review=True)
        self.assertEqual(self.api.post(self.path).status_code, 409)

    def test_uncertain(self):
        self.create()
        self.assertEqual(self.notify(ResponseCode="07", TransactionStatus="04"), "99")
        self.check("PENDING", review=True)
        self.assertEqual(self.api.post(self.path).status_code, 409)

    def test_expired(self):
        self.create()
        Payment.objects.update(created_at=timezone.now() - timedelta(hours=1))
        self.assertTrue(self.api.get(self.read).json()["expired"])
        self.assertNotIn("url", self.api.post(self.path).json())
        self.check("PENDING", review=True)
        self.assertEqual(self.notify(), "00")
        self.check("SUCCESS", True)
        self.assertEqual(self.notify(ResponseCode="51", TransactionStatus="02"), "02")
        self.check("SUCCESS", True, True)

    def test_closed(self):
        self.create()
        self.course.active = False
        self.course.save()
        self.assertEqual(self.notify(), "00")
        self.check("SUCCESS", review=True)
        self.assertEqual(self.api.get(self.detail).status_code, 404)

    def test_rollback(self):
        self.create()
        with patch("learning.payments.PaymentEvent.objects.create", side_effect=DatabaseError):
            self.assertEqual(self.notify(), "99")
        self.check("PENDING")
        self.assertEqual(self.notify(), "00")
        self.check("SUCCESS", True)

    def test_other_order(self):
        self.create()
        self.assertEqual(self.notify(), "00")
        self.user = person()
        self.api = self.client_for(self.user)
        self.entry = Enrollment.objects.create(course=self.course, student=self.user, status="PENDING")
        self.path = f"/enrollments/{self.entry.id}/payments/"
        self.create()
        self.assertEqual(self.notify(TransactionNo="0123456"), "99")
        self.check("PENDING", review=True)
        self.assertEqual(Payment.objects.filter(status="SUCCESS").count(), 1)

    def test_admin(self):
        admin = person(User.ADMIN)
        admin.is_superuser = True
        admin.save()
        self.client.force_login(admin)
        self.create()
        self.notify()
        for model in (Payment, PaymentEvent):
            page = admin_site._registry[model]
            self.assertFalse(page.has_add_permission(None))
            self.assertFalse(page.has_delete_permission(None))
            self.assertFalse(page.has_change_permission(None))
        counts = []
        for n in (1, 20):
            if n > 1:
                Payment.objects.bulk_create([Payment(enrollment=self.entry, amount=1, order_ref=str(i),
                                                    status="FAILED") for i in range(19)])
            with CaptureQueriesContext(connection) as sql:
                start = time.perf_counter()
                response = self.client.get("/admin/learning/payment/", secure=True)
            self.assertEqual(response.status_code, 200)
            counts.append(len(sql))
            print("orders", n, len(sql), len(response.content), round(1000*(time.perf_counter()-start), 2))
        self.assertEqual(*counts)
        for term in (timezone.localdate().strftime("%m/%Y"), timezone.localdate().strftime("%d/%m/%Y"),
                     self.user.username, self.order.order_ref):
            self.assertContains(self.client.get("/admin/learning/payment/", {"q": term}, secure=True),
                                self.order.order_ref)
        self.assertEqual(self.client.get("/admin/learning/paymentevent/add/", secure=True).status_code, 403)

    def test_measure(self):
        def measure(name, fn):
            with CaptureQueriesContext(connection) as queries:
                start = time.perf_counter()
                response = fn()
            print(name, len(queries), len(response.content), round(1000 * (time.perf_counter() - start), 2))
            return response
        created = measure("create", lambda: self.api.post(self.path))
        self.order = Payment.objects.get(pk=created.json()["id"])
        result = measure("ipn", lambda: APIClient().get(IPN, self.callback(), secure=True))
        self.assertEqual(result.json()["RspCode"], "00")
        self.assertIn("materials", measure("access", lambda: self.api.get(self.detail)).json())

