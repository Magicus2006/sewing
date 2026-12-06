from django.urls import path

from . import views\nfrom .homeworkers import order_homeworkers

urlpatterns = [\n    path("orders/<int:order_pk>/homeworkers/", order_homeworkers, name="order_homeworkers"),
    path("payroll/", views.statement, name="payroll_statement"),
    path("payroll/export/", views.statement_export, name="payroll_export"),
    path("payroll/print/", views.statement_print, name="payroll_print"),
    path("payroll/close/", views.close_or_reopen, name="payroll_close"),
    path("payroll/pay/", views.pay, name="payroll_pay"),
    path("payroll/payouts/", views.payouts, name="payroll_payouts"),
    path("payroll/payouts/<int:pk>/cancel/", views.payout_cancel, name="payroll_payout_cancel"),
    path("my/money/", views.my_money, name="my_money"),
]
