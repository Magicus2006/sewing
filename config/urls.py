from django.contrib import admin
from django.urls import path

from accounts import views as acc
from config import pwa

urlpatterns = [
    path("", acc.home, name="home"),
    path("login/", acc.entry, name="entry"),
    path("login/password/", acc.login_password, name="login_password"),
    path("login/pin/", acc.login_pin, name="login_pin"),
    path("login/set-pin/", acc.set_pin, name="set_pin"),
    path("logout/", acc.logout_view, name="logout"),
    path("manifest.webmanifest", pwa.manifest),
    path("sw.js", pwa.service_worker),
    path("admin/", admin.site.urls),
]
