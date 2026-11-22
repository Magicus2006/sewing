from django.urls import path

from . import views

urlpatterns = [
    path("reports/", views.index, name="reports_index"),
    path("reports/orders/", views.orders_report, name="report_orders"),
    path("reports/remaining/", views.remaining_report, name="report_remaining"),
    path("reports/wages/", views.wages_report, name="report_wages"),
]
