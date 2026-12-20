from rest_framework import generics, parsers, permissions, renderers, viewsets

from .models import User
from .serializers import UserSerializer


class UserViewSet(viewsets.ViewSet, generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    parser_classes = [parsers.MultiPartParser, parsers.JSONParser]
    renderer_classes = [renderers.JSONRenderer]
    permission_classes = [permissions.AllowAny]
    http_method_names = ["post", "options"]
