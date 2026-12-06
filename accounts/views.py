import time
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from org.scope import visible_brigades, visible_seamstresses
from payroll.services import reminders
from production.models import OrderStatus
from production.scope import visible_orders
from production.utils import deadline_info

from . import throttle
from .models import Device, User, hash_token, normalize_phone, validate_pin

DEVICE_COOKIE = "device_token"
PIN_SETUP_SESSION_KEY = "pin_setup_user_id"
PIN_SETUP_TIME_KEY = "pin_setup_at"
PIN_SETUP_MAX_AGE = 10 * 60
BACKEND = "django.contrib.auth.backends.ModelBackend"


def _device_from_request(request):
    token = request.COOKIES.get(DEVICE_COOKIE)
    if not token:
        return None
    return (
        Device.objects.select_related("user")
        .filter(token_hash=hash_token(token), is_active=True, user__is_active=True)
        .first()
    )


def _set_device_cookie(response, token):
    response.set_cookie(
        DEVICE_COOKIE,
        token,
        max_age=365 * 24 * 60 * 60,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="Lax",
    )


def entry(request):
    """Точка входа: на привязанном устройстве просим PIN, иначе пароль."""
    if request.user.is_authenticated:
        return redirect("home")
    if _device_from_request(request):
        return redirect("login_pin")
    return redirect("login_password")


@require_http_methods(["GET", "POST"])
def login_password(request):
    if request.user.is_authenticated:
        return redirect("home")
    error = None
    phone_value = ""
    if request.method == "POST":
        phone_value = request.POST.get("phone", "")
        phone = normalize_phone(phone_value)
        password = request.POST.get("password", "")
        if throttle.is_blocked(phone):
            error = "Слишком много попыток. Подождите 15 минут или обратитесь к администратору."
        else:
            user = authenticate(request, username=phone, password=password)
            if user is None or not user.is_active:
                throttle.register_failure(phone)
                error = "Неверный телефон или пароль."
            else:
                throttle.reset(phone)
                request.session.cycle_key()
                request.session[PIN_SETUP_SESSION_KEY] = user.pk
                request.session[PIN_SETUP_TIME_KEY] = time.time()
                return redirect("set_pin")
    return render(request, "accounts/login_password.html", {"error": error, "phone": phone_value})


@require_http_methods(["GET", "POST"])
def set_pin(request):
    user_id = request.session.get(PIN_SETUP_SESSION_KEY)
    started = request.session.get(PIN_SETUP_TIME_KEY, 0)
    if not user_id or time.time() - started > PIN_SETUP_MAX_AGE:
        request.session.pop(PIN_SETUP_SESSION_KEY, None)
        request.session.pop(PIN_SETUP_TIME_KEY, None)
        return redirect("login_password")
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        return redirect("login_password")

    error = None
    if request.method == "POST":
        pin = request.POST.get("pin", "")
        pin2 = request.POST.get("pin2", "")
        error = validate_pin(pin)
        if error is None and pin != pin2:
            error = "PIN и повтор не совпадают."
        if error is None:
            device = _device_from_request(request)
            token = request.COOKIES.get(DEVICE_COOKIE)
            if device is not None and device.user_id == user.pk:
                device.reset_pin(pin)
            else:
                device, token = Device.issue(user, pin, request.META.get("HTTP_USER_AGENT", ""))
            device.register_success()
            request.session.pop(PIN_SETUP_SESSION_KEY, None)
            request.session.pop(PIN_SETUP_TIME_KEY, None)
            login(request, user, backend=BACKEND)
            response = redirect("home")
            _set_device_cookie(response, token)
            return response
    return render(request, "accounts/set_pin.html", {"error": error, "user_name": user.full_name})


@require_http_methods(["GET", "POST"])
def login_pin(request):
    if request.user.is_authenticated:
        return redirect("home")
    device = _device_from_request(request)
    if device is None:
        return redirect("login_password")

    error = None
    now = timezone.now()
    if device.is_locked(now):
        minutes = int((device.locked_until - now).total_seconds() // 60) + 1
        error = f"Устройство заблокировано. Попробуйте через {minutes} мин. или войдите по паролю."
    elif request.method == "POST":
        pin = request.POST.get("pin", "")
        if device.check_pin(pin):
            device.register_success(now)
            request.session.cycle_key()
            login(request, device.user, backend=BACKEND)
            return redirect("home")
        device.register_failure(now)
        if not device.is_active:
            response = redirect("login_password")
            response.delete_cookie(DEVICE_COOKIE)
            return response
        if device.is_locked(now):
            error = "Слишком много неверных PIN. Устройство заблокировано на 15 минут."
        else:
            error = "Неверный PIN."
    return render(request, "accounts/login_pin.html", {"error": error, "user_name": device.user.full_name})


@require_http_methods(["POST"])
def logout_view(request):
    """Выход сохраняет привязку устройства: следующий вход по PIN."""
    logout(request)
    return redirect("entry")


@login_required
def home(request):
    user = request.user
    context = {
        "seamstress_count": visible_seamstresses(user).count(),
        "order_count": visible_orders(user).count(),
        "brigades": list(visible_brigades(user).select_related("workshop")),
        "reminders": reminders(user),
    }

    # Администратору показываем только заказы, срок которых требует внимания.
    # Период предупреждения согласован с deadline_info: сегодня или ближайшие 3 дня.
    if user.is_admin_role:
        today = timezone.localdate()
        candidates = (
            visible_orders(user)
            .filter(
                status__in=(OrderStatus.NEW, OrderStatus.IN_PROGRESS),
                due_date__isnull=False,
                due_date__lte=today + timedelta(days=3),
            )
            .select_related("client", "workshop")
            .order_by("due_date", "-created_at")
        )
        problem_orders = []
        overdue_count = 0
        due_soon_count = 0
        for order in candidates:
            deadline = deadline_info(order.due_date, order.status, today)
            if deadline["state"] == "overdue":
                overdue_count += 1
                issue_title = "Просрочен"
                issue_text = deadline["text"]
                issue_level = "critical"
            elif deadline["state"] == "today":
                due_soon_count += 1
                issue_title = "Срок сегодня"
                issue_text = "Проверьте оставшиеся работы."
                issue_level = "warning"
            else:
                due_soon_count += 1
                issue_title = "Скоро срок"
                issue_text = deadline["text"]
                issue_level = "warning"
            problem_orders.append({
                "order": order,
                "deadline": deadline,
                "issue_title": issue_title,
                "issue_text": issue_text,
                "issue_level": issue_level,
            })

        context.update({
            "admin_dashboard": True,
            "problem_orders": problem_orders[:8],
            "problem_count": len(problem_orders),
            "overdue_count": overdue_count,
            "due_soon_count": due_soon_count,
        })

    return render(request, "accounts/home.html", context)
