from django import forms
from django.contrib import admin

from .models import Device, User, normalize_phone


class UserCreateForm(forms.ModelForm):
    password1 = forms.CharField(label="Пароль", widget=forms.PasswordInput, min_length=6)
    password2 = forms.CharField(label="Повтор пароля", widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ("phone", "full_name", "role", "seamstress", "workshop", "brigade")

    def clean_phone(self):
        phone = normalize_phone(self.cleaned_data["phone"])
        if User.objects.filter(phone=phone).exists():
            raise forms.ValidationError("Пользователь с таким телефоном уже есть.")
        return phone

    def clean(self):
        data = super().clean()
        if data.get("password1") != data.get("password2"):
            raise forms.ValidationError("Пароли не совпадают.")
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class UserChangeForm(forms.ModelForm):
    new_password = forms.CharField(
        label="Новый пароль", widget=forms.PasswordInput, required=False, min_length=6,
        help_text="Оставьте пустым, чтобы не менять. Пароль выдаёт администратор.",
    )

    class Meta:
        model = User
        fields = ("phone", "full_name", "role", "seamstress", "workshop", "brigade", "is_active")

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("new_password"):
            user.set_password(self.cleaned_data["new_password"])
        if commit:
            user.save()
        return user


class DeviceInline(admin.TabularInline):
    model = Device
    extra = 0
    can_delete = False
    fields = ("name", "created_at", "last_used_at", "failed_pin_count", "locked_until", "is_active")
    readonly_fields = ("name", "created_at", "last_used_at", "failed_pin_count", "locked_until")


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone", "role", "workshop", "brigade", "is_active")
    list_filter = ("role", "is_active")
    search_fields = ("full_name", "phone")
    inlines = [DeviceInline]

    def get_form(self, request, obj=None, **kwargs):
        kwargs["form"] = UserChangeForm if obj else UserCreateForm
        return super().get_form(request, obj, **kwargs)

    def get_fields(self, request, obj=None):
        if obj:
            return ("phone", "full_name", "role", "seamstress", "workshop", "brigade", "is_active", "new_password")
        return ("phone", "full_name", "role", "seamstress", "workshop", "brigade", "password1", "password2")

    def get_inlines(self, request, obj):
        return [DeviceInline] if obj else []


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    """Отзыв устройства: снимите галочку «Действует»."""

    list_display = ("user", "name", "last_used_at", "failed_pin_count", "is_active")
    list_filter = ("is_active",)
    readonly_fields = ("user", "name", "created_at", "last_used_at", "failed_pin_count", "locked_until")
    fields = readonly_fields + ("is_active",)

    def has_add_permission(self, request):
        return False
