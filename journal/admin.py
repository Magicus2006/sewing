from django.contrib import admin

from .models import AuditLog, WorkEntry


@admin.register(WorkEntry)
class WorkEntryAdmin(admin.ModelAdmin):
    """Только просмотр: записи вносятся и меняются через приложение, чтобы велась история."""

    list_display = ("entry_date", "seamstress", "brigade", "item_operation", "qty", "amount", "status")
    list_filter = ("status", "brigade", "entry_date")
    search_fields = ("seamstress__full_name",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("at", "user", "table_name", "row_id", "action")
    list_filter = ("table_name", "action")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
