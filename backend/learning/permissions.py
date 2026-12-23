from django.db import transaction
from django.utils import timezone
from oauth2_provider.contrib.rest_framework import TokenMatchesOASRequirements
from oauth2_provider.models import AccessToken, RefreshToken

from .models import LoginLink
from .oauth import is_web, lock_user, permitted, valid


class Owner(TokenMatchesOASRequirements):
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        current = request.user
        if request.method != "GET":
            if not transaction.get_connection().in_atomic_block:
                return False
            current = lock_user(current.pk)
            request.user = current
        access = AccessToken.objects.select_related('application').filter(
            pk=request.auth.pk, user=current, expires__gt=timezone.now()).first()
        if not access or not permitted(access.application):
            return False
        if request.query_params.get('id', str(current.pk)) != str(current.pk):
            return False
        roots = LoginLink.objects.filter(user=current, application=access.application)
        web = is_web(access.application)
        if web:
            root = roots.filter(links__access=access).first()
        else:
            refresh = RefreshToken.objects.filter(access_token=access, revoked=None, user=current, application=access.application).first()
            if not refresh or not refresh.token_family:
                return False
            root = roots.filter(links__family=refresh.token_family).first()
        return valid(root, current, web)
