import hmac
import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from ipaddress import ip_address
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from oauth2_provider.contrib.rest_framework import OAuth2Authentication
from rest_framework import parsers, renderers, serializers
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied, ValidationError
from rest_framework.response import Response

from .models import Enrollment, OnlineClass, Payment, PaymentEvent, User
from .permissions import DiscussionPermission
from .views import AtomicViewSet


SANDBOX = "https://sandbox.vnpaytest.vn/paymentv2/vpcpay.html"
DATE_FORMAT = "%Y%m%d%H%M%S"
LIFETIME = timedelta(minutes=15)


def configured():
    return (settings.VNPAY_PAYMENT_URL == SANDBOX
            and re.fullmatch("[A-Za-z0-9]{8}", settings.VNPAY_TMN_CODE)
            and settings.VNPAY_HASH_SECRET.strip()
            and re.fullmatch(r"https://[a-zA-Z0-9.-]+/api/payments/vnpay/return/", settings.VNPAY_RETURN_URL)
            and len(settings.VNPAY_RETURN_URL) <= 255
            and urlsplit(settings.VNPAY_RETURN_URL).hostname in settings.ALLOWED_HOSTS)


def checksum(fields):
    query = urlencode(sorted(fields.items()))
    return hmac.new(settings.VNPAY_HASH_SECRET.encode(), query.encode(), "sha512").hexdigest()


def checkout(order, address):
    created = timezone.localtime(order.created_at)
    fields = {
        "vnp_Version": "2.1.0", "vnp_Command": "pay", "vnp_TmnCode": settings.VNPAY_TMN_CODE,
        "vnp_Amount": str(int(order.amount) * 100), "vnp_CurrCode": "VND", "vnp_Locale": "vn",
        "vnp_OrderType": "other", "vnp_OrderInfo": "Hoc phi " + order.order_ref,
        "vnp_TxnRef": order.order_ref, "vnp_ReturnUrl": settings.VNPAY_RETURN_URL,
        "vnp_IpAddr": address, "vnp_CreateDate": created.strftime(DATE_FORMAT),
        "vnp_ExpireDate": (created + LIFETIME).strftime(DATE_FORMAT),
    }
    return settings.VNPAY_PAYMENT_URL + "?" + urlencode(sorted(fields.items())) + "&vnp_SecureHash=" + checksum(fields)


class PaymentSerializer(serializers.ModelSerializer):
    expired = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = ["id", "order_ref", "amount", "status", "created_at", "paid_at", "needs_review", "expired"]

    def get_expired(self, obj):
        return obj.status == "PENDING" and timezone.now() >= obj.created_at + LIFETIME


class PaymentViewSet(AtomicViewSet):
    authentication_classes = [OAuth2Authentication]
    permission_classes = [DiscussionPermission]
    parser_classes = [parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    required_alternate_scopes = {"GET": [["payment.read"]], "POST": [["payment.write"]]}

    def initial(self, request, *args, **kwargs):
        if request.method not in self.allowed_methods:
            raise MethodNotAllowed(request.method)
        super().initial(request, *args, **kwargs)
        if request.user.role != User.STUDENT:
            raise PermissionDenied()
        if request.query_params or request.data != {}:
            raise ValidationError("Không gửi thông tin giao dịch từ thiết bị.")

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    @action(detail=False, url_path="payments/(?P<pk>[1-9][0-9]{0,17})")
    def status(self, request, pk):
        order = get_object_or_404(Payment, pk=pk, enrollment__student=request.user)
        return Response(PaymentSerializer(order).data)

    @action(detail=False, methods=["post"], url_path="enrollments/(?P<pk>[1-9][0-9]{0,17})/payments")
    def pay(self, request, pk):
        entries = Enrollment.objects.filter(student=request.user)
        course_id = get_object_or_404(entries, pk=pk).course_id
        course = get_object_or_404(OnlineClass.objects.select_for_update(), pk=course_id, active=True)
        entry = get_object_or_404(entries.select_for_update(), pk=pk, course=course)
        if entry.status != "PENDING" or not course.fee:
            return Response({"detail": "Ghi danh không cần thanh toán."}, status=409)
        orders = Payment.objects.filter(enrollment=entry)
        if orders.filter(needs_review=True).exists() or orders.filter(status="SUCCESS").exists():
            return Response({"detail": "Cần đối soát giao dịch trước."}, status=409)
        order = orders.select_for_update().filter(status="PENDING").first()
        if order and timezone.now() >= order.created_at + LIFETIME:
            order.needs_review = True
            order.save(update_fields=["needs_review"])
            return Response(PaymentSerializer(order).data)
        try:
            address = ip_address(request.META.get("REMOTE_ADDR"))
            if settings.SECURE_PROXY_SSL_HEADER and address.is_loopback:
                address = ip_address(request.META.get("HTTP_X_FORWARDED_FOR"))
            address = str(address)
        except ValueError:
            address = None
        if not configured() or not address:
            return Response({"detail": "Chưa thể kết nối thanh toán."}, status=503)
        created = order is None
        if created:
            if course.fee * 100 >= 10**12:
                raise ValidationError("Số tiền vượt giới hạn cổng thanh toán.")
            order = orders.create(enrollment=entry, amount=course.fee, order_ref=uuid.uuid4().hex)
        return Response({**PaymentSerializer(order).data, "url": checkout(order, address)},
                        status=201 if created else 200)


def reply(code):
    messages = {"00": "Confirm Success", "01": "Order not found", "02": "Order already confirmed",
                "04": "Invalid amount", "97": "Invalid signature", "99": "Unknown error"}
    return JsonResponse({"RspCode": code, "Message": messages[code]})


def verified(query):
    if not configured() or any(len(values) != 1 for _, values in query.lists()):
        return None
    data = query.dict()
    signature = data.pop("vnp_SecureHash", "")
    if not re.fullmatch("[0-9a-fA-F]{128}", signature) or not hmac.compare_digest(checksum(data), signature.lower()):
        return None
    patterns = {
        "TmnCode": "[a-zA-Z0-9]{8}", "Amount": "[0-9]{1,12}", "BankCode": "[a-zA-Z0-9]{3,20}",
        "OrderInfo": "[a-zA-Z0-9 ]{1,255}", "TransactionNo": "[0-9]{1,15}",
        "ResponseCode": "[0-9]{2}", "TransactionStatus": "[0-9]{2}", "TxnRef": "[a-zA-Z0-9]{1,100}",
    }
    if data.get("vnp_TmnCode") != settings.VNPAY_TMN_CODE:
        return None
    fields = {key.removeprefix("vnp_"): value for key, value in data.items() if key.startswith("vnp_")}
    if len(fields) != len(data) or set(fields) - set(patterns) - {"BankTranNo", "PayDate", "CardType"}:
        return None
    if not all(re.fullmatch(pattern, fields.get(key, "")) for key, pattern in patterns.items()):
        return None
    for key, pattern in (("CardType", "[a-zA-Z]{2,20}"), ("BankTranNo", "[a-zA-Z0-9]{1,255}")):
        if key in fields and not re.fullmatch(pattern, fields[key]):
            return None
    return fields


@transaction.atomic
def record(fields):
    ref = fields["TxnRef"]
    order = Payment.objects.select_related("enrollment").filter(order_ref=ref).first()
    if not order or order.order_ref != ref:
        return reply("01")
    course = OnlineClass.objects.select_for_update().get(pk=order.enrollment.course_id)
    entry = Enrollment.objects.select_for_update().get(pk=order.enrollment_id, course=course)
    # Cùng khóa khi hai lớp nhận một mã thu. Không ép mã cổng duy nhất trên mọi giao dịch.
    Payment.objects.select_for_update().order_by("id").only("id").first()
    order = Payment.objects.select_for_update().get(pk=order.pk, enrollment=entry)
    amount = Decimal(fields["Amount"]) / 100
    provider = str(int(fields["TransactionNo"]))
    code, status = fields["ResponseCode"], fields["TransactionStatus"]
    result = code + "/" + status
    event = dict(payment=order, amount=amount, provider_ref=provider, result=result)
    if amount != order.amount:
        response = "04"
    elif fields["OrderInfo"] != "Hoc phi " + ref:
        response = "99"
    elif order.status != "PENDING":
        if PaymentEvent.objects.filter(**event, outcome="APPLIED").exists():
            PaymentEvent.objects.get_or_create(**event, outcome="REPEAT")
            return reply("02")
        response = "02"
    elif order.needs_review and PaymentEvent.objects.filter(payment=order, outcome="REVIEW").exists():
        response = "99"
    else:
        response = "00"
        if code == status == "00" and int(provider) > 0:
            duplicate = Payment.objects.filter(provider_ref=provider, status="SUCCESS").exists()
            if duplicate:
                response = "99"
            else:
                order.status = "SUCCESS"
                order.paid_at = fields.get("PayDate") or timezone.now()
                order.needs_review = not course.active or entry.status == "ACTIVE"
                if not order.needs_review:
                    entry.status = "ACTIVE"
                    entry.save(update_fields=["status"])
        elif status == "02" and code in {"09", "10", "11", "12", "13", "24", "51", "65", "75", "79"}:
            order.status = "CANCELLED" if code == "24" else "FAILED"
            order.needs_review = False
        else:
            response = "99"
    if response == "00":
        order.method = fields.get("CardType") or fields["BankCode"]
        order.provider_ref = provider
        order.save()
        PaymentEvent.objects.create(**event, outcome="APPLIED")
    else:
        order.needs_review = True
        order.save(update_fields=["needs_review"])
        PaymentEvent.objects.get_or_create(**event, outcome="REVIEW")
    return reply(response)


@never_cache
@require_GET
def ipn(request):
    if not request.is_secure():
        return reply("97")
    fields = verified(request.GET)
    if not fields:
        return reply("97")
    try:
        if "PayDate" in fields:
            value = fields["PayDate"]
            if not re.fullmatch("[0-9]{14}", value):
                return reply("99")
            fields["PayDate"] = timezone.make_aware(datetime.strptime(value, DATE_FORMAT))
        return record(fields)
    except (ValueError, DatabaseError):
        return reply("99")


@never_cache
@require_GET
def payment_return(request):
    return HttpResponseRedirect("/app/?payment=check")

