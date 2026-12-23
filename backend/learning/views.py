from rest_framework import generics, parsers, permissions, renderers, viewsets

from .models import User
from .serializers import UserSerializer


class UserViewSet(viewsets.ViewSet, generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    parser_classes = [parsers.MultiPartParser, parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    http_method_names = ["post", "options"]

    def get_permissions(self):
        if self.action in ("create", "metadata"):
            return [permissions.AllowAny()]
        self.http_method_not_allowed(self.request)
