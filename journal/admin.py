from django.contrib import admin

from .models import AuditLog, Period, PeriodClosure, WorkEntry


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


@admin.register(Period)
class PeriodAdmin(admin.ModelAdmin):
    """До появления экрана закрытия периода (этап 4) закрыть месяц можно здесь."""

    list_display = ("start_date", "end_date", "status", "closed_by", "closed_at")
    list_filter = ("status",)
    readonly_fields = ("start_date", "end_date", "closed_by", "closed_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        from django.utils import timezone

        if obj.status == "closed" and not obj.closed_at:
            obj.closed_by, obj.closed_at = request.user, timezone.now()
        if obj.status == "open":
            obj.closed_by, obj.closed_at = None, None
        super().save_model(request, obj, form, change)


@admin.register(PeriodClosure)
class PeriodClosureAdmin(admin.ModelAdmin):
    list_display = ("period", "workshop", "closed_by", "closed_at")
    list_filter = ("workshop",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
