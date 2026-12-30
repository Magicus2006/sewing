from django.contrib import admin, messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html

from journal.services import refresh_order_status

from .calc import CalcError
from .forms import ReorderableFormSet, operation_form
from .history import ensure_baseline, record_revision
from .models import Client, ItemOperation, Order, OrderItem, ProductTemplate, TechCardRevision, TemplateOperation
from .services import copy_template_operations, recalculate_item, template_totals
from .utils import format_hms


def fill_item_operations(request, item):
    """Заполняет операции изделия из его техкарты, если их нет. Возвращает True при заполнении."""
    if item.operations.exists() or not item.template_id:
        return False
    if not item.template.operations.exists():
        messages.warning(request, f"В техкарте «{item.template}» нет операций: добавьте их в разделе «Техкарты».")
        return False
    copy_template_operations(item)
    recalculate_item(item)
    return True


class ItemCalculationAdmin(admin.ModelAdmin):
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Исключение должно выйти из транзакции Django admin, чтобы откатить форму и все строки.
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except CalcError as exc:
            messages.error(request, f"Изменения не сохранены. {exc}")
            return redirect(request.path)


def _save_item(request, item):
    if not fill_item_operations(request, item) and item.operations.exists():
        recalculate_item(item)
    record_revision(item, request.user, "Правка в админке")


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "prefix", "phone")
    search_fields = ("name", "phone", "prefix")


class TemplateOperationInline(admin.TabularInline):
    model = TemplateOperation
    form = operation_form(TemplateOperation)
    formset = ReorderableFormSet
    extra = 1

    class Media:
        js = ("js/techcard_reorder.js",)


@admin.register(ProductTemplate)
class ProductTemplateAdmin(admin.ModelAdmin):
    """Техкарта: список операций с замерами времени или фиксированной суммой."""

    list_display = ("code", "name", "totals_short", "ratesheet_link")
    readonly_fields = ("totals",)
    inlines = [TemplateOperationInline]

    @admin.display(description="Итого по операциям")
    def totals(self, obj):
        if not obj or not obj.pk:
            return "Появится после сохранения техкарты."
        t = template_totals(obj)
        text = f"операций: {t['count']}, общее время на единицу: {format_hms(t['seconds'])}"
        if t["fixed"]:
            text += f", сумма фиксированных цен: {t['fixed']} ₽"
        return text

    @admin.display(description="Операций / время")
    def totals_short(self, obj):
        t = template_totals(obj)
        return f"{t['count']} / {format_hms(t['seconds'])}"

    @admin.display(description="Таблица расценок")
    def ratesheet_link(self, obj):
        return format_html('<a href="{}">Открыть</a>', reverse("techcard_ratesheet", args=[obj.pk]))


class ItemOperationInline(admin.TabularInline):
    model = ItemOperation
    form = operation_form(ItemOperation)
    extra = 0
    readonly_fields = ("rate",)


@admin.register(OrderItem)
class OrderItemAdmin(ItemCalculationAdmin):
    list_display = ("number", "name", "order", "qty", "customer_price", "operations_count")
    search_fields = ("number", "name")
    inlines = [ItemOperationInline]
    actions = ["fill_from_techcard"]

    @admin.display(description="Операций")
    def operations_count(self, obj):
        return obj.operations.count()

    @admin.action(description="Заполнить операции из техкарты (только изделиям без операций)")
    def fill_from_techcard(self, request, queryset):
        filled = skipped = 0
        for item in queryset.select_related("template"):
            try:
                with transaction.atomic():
                    if fill_item_operations(request, item):
                        record_revision(item, request.user, "Заполнено из техкарты")
                        refresh_order_status(item.order)
                        filled += 1
                    else:
                        skipped += 1
            except CalcError as exc:
                messages.error(request, f"{item.name}: {exc}")
                skipped += 1
        messages.success(request, f"Заполнено изделий: {filled}. Пропущено (операции уже есть или не выбрана техкарта): {skipped}.")

    def save_model(self, request, obj, form, change):
        Order.objects.select_for_update().get(pk=obj.order_id)
        if change:
            ensure_baseline(OrderItem.objects.get(pk=obj.pk), request.user)
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        item = form.instance
        _save_item(request, item)
        refresh_order_status(item.order)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    show_change_link = True


@admin.register(Order)
class OrderAdmin(ItemCalculationAdmin):
    list_display = ("title", "client", "workshop", "status", "due_date", "created_at")
    list_filter = ("status", "workshop")
    inlines = [OrderItemInline]

    def save_related(self, request, form, formsets, change):
        for formset in formsets:
            for row in formset.initial_forms:
                if row.has_changed() and not row.cleaned_data.get("DELETE"):
                    ensure_baseline(OrderItem.objects.get(pk=row.instance.pk), request.user)
        super().save_related(request, form, formsets, change)
        changed_ids = {
            row.instance.pk for formset in formsets for row in formset.forms
            if row.has_changed() and row.instance.pk
        }
        changed = any(formset.deleted_objects for formset in formsets)
        for item in form.instance.items.select_related("template"):
            if item.pk in changed_ids or (item.template_id and not item.operations.exists()):
                _save_item(request, item)
                changed = True
        if changed:
            refresh_order_status(form.instance)


@admin.register(TechCardRevision)
class TechCardRevisionAdmin(admin.ModelAdmin):
    """История техкарт только для чтения: версии не правятся и не удаляются."""

    list_display = ("item", "number", "created_at", "created_by", "note")
    list_filter = ("created_at",)
    search_fields = ("item__name", "item__number", "note")
    readonly_fields = ("item", "number", "created_at", "created_by", "note", "snapshot")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
