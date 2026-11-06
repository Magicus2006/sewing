from org.scope import visible_brigades, visible_workshops

from .models import Order


def visible_orders(user):
    """Заказы в пределах области видимости: цех начальника, цех бригады мастера и швеи."""
    if user.role == "admin":
        return Order.objects.all()
    if user.role in ("chief", "master", "seamstress"):
        return Order.objects.filter(workshop__in=visible_workshops(user))
    return Order.objects.none()
