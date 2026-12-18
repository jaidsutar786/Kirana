from django.urls import include, path

urlpatterns = [
    path("", include("businesses.urls")),
]
