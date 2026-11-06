import hashlib
import re
import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

PIN_LOCK_AFTER = 5  # неверных PIN подряд — блокировка устройства
PIN_REVOKE_AFTER = 10  # неверных PIN — токен устройства аннулируется
PIN_LOCK_MINUTES = 15


def normalize_phone(raw):
    """Телефон хранится только цифрами: '+7 (900) 123-45-67' -> '79001234567'."""
    return re.sub(r"\D", "", raw or "")


class Role(models.TextChoices):
    ADMIN = "admin", "Администратор"
    CHIEF = "chief", "Начальник цеха"
    MASTER = "master", "Мастер"
    SEAMSTRESS = "seamstress", "Швея"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, phone, password=None, **extra):
        phone = normalize_phone(phone)
        if not phone:
            raise ValueError("Телефон обязателен")
        user = self.model(phone=phone, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, phone, password=None, **extra):
        extra["role"] = Role.ADMIN
        return self.create_user(phone, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    phone = models.CharField("Телефон", max_length=20, unique=True)
    full_name = models.CharField("Имя", max_length=200)
    role = models.CharField("Роль", max_length=12, choices=Role.choices, default=Role.SEAMSTRESS)
    seamstress = models.ForeignKey(
        "org.Seamstress", verbose_name="Швея", null=True, blank=True, on_delete=models.PROTECT, related_name="users"
    )
    workshop = models.ForeignKey(
        "org.Workshop", verbose_name="Цех (для начальника цеха)", null=True, blank=True, on_delete=models.PROTECT
    )
    brigade = models.ForeignKey(
        "org.Brigade", verbose_name="Бригада (для мастера)", null=True, blank=True, on_delete=models.PROTECT
    )
    is_active = models.BooleanField("Активен", default=True)
    is_staff = models.BooleanField("Доступ в админку", default=False, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = UserManager()
    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"
        ordering = ["full_name"]

    def __str__(self):
        return f"{self.full_name} ({self.get_role_display()})"

    def clean(self):
        super().clean()
        if self.role == Role.CHIEF and not self.workshop_id:
            raise ValidationError({"workshop": "У начальника цеха должен быть указан цех."})
        if self.role == Role.MASTER and not self.brigade_id:
            raise ValidationError({"brigade": "У мастера должна быть указана бригада."})
        if self.role == Role.SEAMSTRESS and not self.seamstress_id:
            raise ValidationError({"seamstress": "У швеи должна быть указана карточка швеи."})

    def save(self, *args, **kwargs):
        self.phone = normalize_phone(self.phone)
        is_admin = self.role == Role.ADMIN
        self.is_staff = is_admin
        self.is_superuser = is_admin
        super().save(*args, **kwargs)

    # Удобные признаки роли для шаблонов и проверок.
    @property
    def is_admin_role(self):
        return self.role == Role.ADMIN

    @property
    def is_chief(self):
        return self.role == Role.CHIEF

    @property
    def is_master(self):
        return self.role == Role.MASTER

    @property
    def is_seamstress(self):
        return self.role == Role.SEAMSTRESS


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def validate_pin(pin):
    """Возвращает текст ошибки или None."""
    if not re.fullmatch(r"\d{4,6}", pin or ""):
        return "PIN должен состоять из 4–6 цифр."
    if len(set(pin)) == 1:
        return "PIN не должен состоять из одинаковых цифр."
    return None


class Device(models.Model):
    """Устройство, привязанное к пользователю: дальше вход только по PIN."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="devices")
    token_hash = models.CharField(max_length=64, unique=True)
    pin_hash = models.CharField(max_length=128)
    name = models.CharField("Устройство", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    failed_pin_count = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField("Действует", default=True)

    class Meta:
        verbose_name = "Устройство"
        verbose_name_plural = "Устройства"
        ordering = ["-last_used_at", "-created_at"]

    def __str__(self):
        return f"{self.user.full_name}: {self.name or 'устройство'}"

    @classmethod
    def issue(cls, user, pin, name=""):
        """Создаёт устройство и возвращает (device, открытый токен для cookie)."""
        token = secrets.token_urlsafe(32)
        device = cls.objects.create(
            user=user, token_hash=hash_token(token), pin_hash=make_password(pin), name=name[:200]
        )
        return device, token

    def reset_pin(self, pin):
        self.pin_hash = make_password(pin)
        self.failed_pin_count = 0
        self.locked_until = None
        self.is_active = True
        self.save(update_fields=["pin_hash", "failed_pin_count", "locked_until", "is_active"])

    def check_pin(self, pin):
        return check_password(pin, self.pin_hash)

    def is_locked(self, now=None):
        now = now or timezone.now()
        return bool(self.locked_until and self.locked_until > now)

    def register_failure(self, now=None):
        now = now or timezone.now()
        self.failed_pin_count += 1
        if self.failed_pin_count >= PIN_REVOKE_AFTER:
            self.is_active = False
        elif self.failed_pin_count >= PIN_LOCK_AFTER:
            self.locked_until = now + timedelta(minutes=PIN_LOCK_MINUTES)
        self.save(update_fields=["failed_pin_count", "locked_until", "is_active"])

    def register_success(self, now=None):
        self.failed_pin_count = 0
        self.locked_until = None
        self.last_used_at = now or timezone.now()
        self.save(update_fields=["failed_pin_count", "locked_until", "last_used_at"])
