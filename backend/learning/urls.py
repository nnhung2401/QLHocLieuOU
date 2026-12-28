from django.urls import include, path
from rest_framework.routers import DefaultRouter, SimpleRouter

from . import oauth, payments, plans, study, views

router = DefaultRouter()
router.include_format_suffixes = False
router.register("users", views.UserViewSet)

catalog = SimpleRouter()
catalog.register("", plans.PlanViewSet, basename="plan")
catalog.register("notifications", plans.NotificationViewSet, basename="notification")
catalog.register("", payments.PaymentViewSet, basename="payment")
catalog.register("", study.StudyViewSet, basename="study")
catalog.register("", views.QuizViewSet, basename="quiz")
catalog.register("", views.DiscussionViewSet, basename="discussion")
catalog.register("classes", views.ClassViewSet, basename="class")
catalog.register("subjects", views.SubjectViewSet, basename="subject")
catalog.register("topics", views.TopicViewSet, basename="topic")
catalog.register("levels", views.LevelViewSet, basename="level")
catalog.register("materials", views.MaterialViewSet, basename="material")

urlpatterns = [
    path("api/payments/vnpay/ipn/", payments.ipn),
    path("api/payments/vnpay/return/", payments.payment_return),
    path("", include(router.urls)),
    path("", include(catalog.urls)),
    path("accounts/login/", oauth.sign_in, name="login"),
    path("accounts/logout/", oauth.sign_out, name="logout"),
    path("accounts/logout/confirm/", oauth.confirm_logout),
    path("o/authorize/", oauth.Authorize.as_view()),
    path("o/token/", oauth.token),
    path("o/revoke_token/", oauth.revoke),
]
