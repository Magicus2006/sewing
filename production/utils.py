def format_hms(seconds):
    """3173 -> '0:52:53'."""
    seconds = int(seconds or 0)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def deadline_info(due_date, status, today):
    """Срок сдачи заказа: текст, состояние (none, ok, soon, today, overdue, closed) и число дней (может быть отрицательным).

    У готового и отгруженного заказа просрочки не бывает: срок просто показывается.
    """
    if not due_date:
        return {"state": "none", "text": "срок не задан", "days": None}
    shown = due_date.strftime("%d.%m.%Y")
    if status in ("done", "shipped"):
        return {"state": "closed", "text": f"срок {shown}", "days": None}
    days = (due_date - today).days
    if days < 0:
        return {"state": "overdue", "text": f"просрочено на {-days} дн.", "days": days, "date": shown}
    if days == 0:
        return {"state": "today", "text": "срок сегодня", "days": 0, "date": shown}
    return {"state": "soon" if days <= 3 else "ok", "text": f"осталось {days} дн.", "days": days, "date": shown}
