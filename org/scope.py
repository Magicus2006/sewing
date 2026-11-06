"""Область видимости: что пользователь вправе видеть по цехам, бригадам и швеям.

Все экраны и экспорты берут данные только через эти функции, а не прячут кнопки.
"""
from .models import Brigade, Seamstress, Workshop


def visible_workshops(user):
    if user.role == "admin":
        return Workshop.objects.all()
    if user.role == "chief" and user.workshop_id:
        return Workshop.objects.filter(pk=user.workshop_id)
    if user.role == "master" and user.brigade_id:
        return Workshop.objects.filter(brigades=user.brigade_id)
    if user.role == "seamstress" and user.seamstress_id:
        return Workshop.objects.filter(
            brigades__memberships__seamstress_id=user.seamstress_id,
            brigades__memberships__is_active=True,
        ).distinct()
    return Workshop.objects.none()


def visible_brigades(user):
    if user.role == "admin":
        return Brigade.objects.all()
    if user.role == "chief" and user.workshop_id:
        return Brigade.objects.filter(workshop_id=user.workshop_id)
    if user.role == "master" and user.brigade_id:
        return Brigade.objects.filter(pk=user.brigade_id)
    if user.role == "seamstress" and user.seamstress_id:
        return Brigade.objects.filter(
            memberships__seamstress_id=user.seamstress_id, memberships__is_active=True
        ).distinct()
    return Brigade.objects.none()


def visible_seamstresses(user):
    if user.role == "admin":
        return Seamstress.objects.all()
    if user.role in ("chief", "master"):
        brigades = visible_brigades(user)
        return Seamstress.objects.filter(
            memberships__brigade__in=brigades, memberships__is_active=True
        ).distinct()
    if user.role == "seamstress" and user.seamstress_id:
        return Seamstress.objects.filter(pk=user.seamstress_id)
    return Seamstress.objects.none()


def can_access_brigade(user, brigade_id):
    return visible_brigades(user).filter(pk=brigade_id).exists()
