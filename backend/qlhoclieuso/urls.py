from django.urls import include, path

from learning.admin import admin_site

urlpatterns = [
    path("admin/", admin_site.urls),
    path("", include("learning.urls")),
]
