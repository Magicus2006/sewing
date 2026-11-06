from django.contrib import admin

from .models import Brigade, Seamstress, SeamstressBrigade, Workshop


@admin.register(Workshop)
class WorkshopAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active")


@admin.register(Brigade)
class BrigadeAdmin(admin.ModelAdmin):
    list_display = ("name", "workshop", "is_active")
    list_filter = ("workshop", "is_active")


class MembershipInline(admin.TabularInline):
    model = SeamstressBrigade
    extra = 1


@admin.register(Seamstress)
class SeamstressAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone", "is_active")
    list_filter = ("is_active",)
    search_fields = ("full_name", "phone")
    inlines = [MembershipInline]
