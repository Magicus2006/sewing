from django.contrib import admin
from django.urls import include, path

from accounts import views as acc
from config import pwa
from production import views as prod

urlpatterns = [
    path("", acc.home, name="home"),
    path("login/", acc.entry, name="entry"),
    path("login/password/", acc.login_password, name="login_password"),
    path("login/pin/", acc.login_pin, name="login_pin"),
    path("login/set-pin/", acc.set_pin, name="set_pin"),
    path("logout/", acc.logout_view, name="logout"),
    path("orders/", prod.order_list, name="order_list"),
    path("orders/<int:pk>/", prod.order_detail, name="order_detail"),
    path("orders/<int:order_pk>/items/add/", prod.item_add, name="item_add"),
    path("orders/<int:order_pk>/items/<int:item_pk>/techcard/", prod.item_techcard_edit, name="item_techcard_edit"),
    path("orders/<int:order_pk>/items/<int:item_pk>/history/", prod.item_techcard_history, name="item_techcard_history"),
    path("orders/<int:order_pk>/items/<int:item_pk>/history/<int:rev_pk>/restore/", prod.item_techcard_restore, name="item_techcard_restore"),
    path("items/ops-source/", prod.item_ops_source, name="item_ops_source"),
    path("orders/<int:order_pk>/items/<int:item_pk>/", prod.item_detail, name="item_detail"),
    path("orders/<int:order_pk>/items/<int:item_pk>/ratesheet/", prod.item_ratesheet, name="item_ratesheet"),
    path("calculator/", prod.shop_calculator, name="shop_calculator"),
    path("techcards/", prod.techcard_list, name="techcard_list"),
    path("techcards/<int:pk>/ratesheet/", prod.techcard_ratesheet, name="techcard_ratesheet"),
    path("import/", prod.import_upload, name="import_upload"),
    path("import/preview/", prod.import_preview, name="import_preview"),
    path("", include("journal.urls")),
    path("", include("payroll.urls")),
    path("", include("reports.urls")),
    path("manifest.webmanifest", pwa.manifest),
    path("sw.js", pwa.service_worker),
    path("admin/", admin.site.urls),
]
