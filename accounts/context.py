def nav(request):
    """Данные для верхнего меню: число записей, ожидающих подтверждения."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or user.role == "seamstress":
        return {"nav_pending": 0}
    from journal.services import pending_count

    return {"nav_pending": pending_count(user)}
