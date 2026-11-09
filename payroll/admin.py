from django.contrib import admin

from .models import Payout


@admin.register(Payout)
class PayoutAdmin(admin.ModelAdmin):
    """Только просмотр: выплаты вносятся и отменяются в приложении, чтобы велась история."""

    list_display = ("pay_date", "seamstress", "kind", "amount", "method", "period", "workshop", "is_cancelled")
    list_filter = ("kind", "is_cancelled", "workshop")
    search_fields = ("seamstress__full_name",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
