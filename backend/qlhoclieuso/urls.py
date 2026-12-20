from django.urls import path

from learning.admin import admin_site

urlpatterns = [
    path("admin/", admin_site.urls),
]
