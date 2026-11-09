from django.urls import path

from . import views

urlpatterns = [
    path("payroll/", views.statement, name="payroll_statement"),
    path("payroll/close/", views.close_or_reopen, name="payroll_close"),
    path("payroll/pay/", views.pay, name="payroll_pay"),
    path("payroll/payouts/", views.payouts, name="payroll_payouts"),
    path("payroll/payouts/<int:pk>/cancel/", views.payout_cancel, name="payroll_payout_cancel"),
    path("my/money/", views.my_money, name="my_money"),
]
