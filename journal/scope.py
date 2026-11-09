from org.models import SeamstressBrigade
from production.models import Order

from .models import WorkEntry


def visible_entries(user):
    """Записи выработки в пределах области видимости."""
    qs = WorkEntry.objects.select_related(
        "seamstress", "brigade__workshop", "item_operation__item__order__client"
    )
    if user.role == "admin":
        return qs
    if user.role == "chief" and user.workshop_id:
        return qs.filter(brigade__workshop_id=user.workshop_id)
    if user.role == "master" and user.brigade_id:
        return qs.filter(brigade_id=user.brigade_id)
    if user.role == "seamstress" and user.seamstress_id:
        return qs.filter(seamstress_id=user.seamstress_id)
    return qs.none()


def manageable_entries(user):
    """Записи, которые пользователь может подтверждать, править и отменять (все, кроме роли швеи)."""
    if user.role == "seamstress":
        return WorkEntry.objects.none()
    return visible_entries(user)


def is_member(seamstress_id, brigade_id):
    return SeamstressBrigade.objects.filter(
        seamstress_id=seamstress_id, brigade_id=brigade_id, is_active=True, seamstress__is_active=True
    ).exists()


def can_enter_for(user, seamstress, brigade):
    """Вправе ли пользователь внести выработку за швею в бригаде."""
    if not is_member(seamstress.pk, brigade.pk):
        return False
    if user.role == "admin":
        return True
    if user.role == "chief":
        return brigade.workshop_id == user.workshop_id
    if user.role == "master":
        return brigade.pk == user.brigade_id
    if user.role == "seamstress":
        return seamstress.pk == user.seamstress_id
    return False


def active_orders_for_workshops(workshop_ids):
    return Order.objects.filter(workshop_id__in=workshop_ids, status__in=["new", "in_progress"]).select_related("client")
