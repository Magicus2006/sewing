from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html

from .calc import CalcError
from .forms import ReorderableFormSet, operation_form
from .models import Client, ItemOperation, Order, OrderItem, ProductTemplate, TemplateOperation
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
    try:
        recalculate_item(item)
    except CalcError as exc:
        messages.error(request, f"{item.name}: расценки не посчитаны: {exc}")
    return True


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
class OrderItemAdmin(admin.ModelAdmin):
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
            if fill_item_operations(request, item):
                filled += 1
            else:
                skipped += 1
        messages.success(request, f"Заполнено изделий: {filled}. Пропущено (операции уже есть или не выбрана техкарта): {skipped}.")

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        item = form.instance
        fill_item_operations(request, item)  # операции берутся из выбранной техкарты
        try:
            recalculate_item(form.instance)
        except CalcError as exc:
            messages.error(request, f"Расценки не пересчитаны: {exc}")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    show_change_link = True


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("title", "client", "workshop", "status", "due_date", "created_at")
    list_filter = ("status", "workshop")
    inlines = [OrderItemInline]

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # изделия, добавленные в заказ вместе с техкартой, получают операции при сохранении заказа
        for item in form.instance.items.select_related("template"):
            fill_item_operations(request, item)
