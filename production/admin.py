from django.contrib import admin, messages

from .calc import CalcError
from .models import Client, ItemOperation, Order, OrderItem, ProductTemplate, TemplateOperation
from .services import recalculate_item


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "phone")
    search_fields = ("name", "phone")


class TemplateOperationInline(admin.TabularInline):
    model = TemplateOperation
    extra = 1


@admin.register(ProductTemplate)
class ProductTemplateAdmin(admin.ModelAdmin):
    list_display = ("code", "name")
    inlines = [TemplateOperationInline]


class ItemOperationInline(admin.TabularInline):
    model = ItemOperation
    extra = 0
    readonly_fields = ("rate",)


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("name", "order", "qty", "customer_price")
    inlines = [ItemOperationInline]

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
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
    list_display = ("title", "client", "workshop", "status", "due_date")
    list_filter = ("status", "workshop")
    inlines = [OrderItemInline]
