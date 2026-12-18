from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/admin/", include("accounts.admin_urls")),
    path("api/auth/", include("accounts.urls")),
    path("api/customer-portal/", include("businesses.portal_urls")),
    path("api/", include("core.urls")),
    path("api/", include("api.urls")),
]
