from collections import defaultdict

from django.db import migrations
from django.db.models import Sum


def refresh_existing_orders(apps, schema_editor):
    """Сверяем только неотгруженные заказы с фактической выработкой."""
    db = schema_editor.connection.alias
    orders = apps.get_model("production", "Order").objects.using(db).exclude(status="shipped")
    entries = apps.get_model("journal", "WorkEntry").objects.using(db)
    homework = apps.get_model("payroll", "HomeworkWork").objects.using(db)
    done = defaultdict(int)
    pending = set()
    for qs, key, quantity in (
        (entries, "item_operation_id", "qty"),
        (homework, "contract__operations__item_operation_id", "quantity"),
    ):
        rows = qs.exclude(status="cancelled").values(key, "status").annotate(count=Sum(quantity))
        for row in rows.iterator():
            if row[key] is None:
                continue
            if row["status"] == "pending":
                pending.add(row[key])
            else:
                done[row[key]] += row["count"]

    started = set()
    incomplete = set()
    for order_id, qty, op_id in orders.values_list("pk", "items__qty", "items__operations__pk").iterator():
        if op_id in done or op_id in pending:
            started.add(order_id)
        if op_id is None or op_id in pending or done.get(op_id, 0) < qty:
            incomplete.add(order_id)
    orders.filter(pk__in=started & incomplete).exclude(status="in_progress").update(status="in_progress")
    orders.filter(pk__in=started - incomplete).exclude(status="done").update(status="done")


class Migration(migrations.Migration):
    dependencies = [
        ("payroll", "0005_submission_ids"),
        ("production", "0005_techcard_revision"),
        ("journal", "0003_periodclosure"),
    ]

    operations = [migrations.RunPython(refresh_existing_orders, migrations.RunPython.noop)]
