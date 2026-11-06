from org.scope import can_access_brigade, visible_brigades, visible_seamstresses
from production.models import Client, Order
from production.scope import visible_orders


def names(qs):
    return sorted(str(x) for x in qs)


def test_admin_sees_everything(users, org):
    assert visible_brigades(users["admin"]).count() == 3
    assert visible_seamstresses(users["admin"]).count() == 3


def test_chief_sees_only_own_workshop(users, org):
    assert set(visible_brigades(users["chief"])) == {org["b1"], org["b2"]}
    assert set(visible_seamstresses(users["chief"])) == {org["anna"], org["olga"]}


def test_master_sees_only_own_brigade(users, org):
    assert set(visible_brigades(users["master"])) == {org["b1"]}
    assert set(visible_seamstresses(users["master"])) == {org["anna"]}
    assert not can_access_brigade(users["master"], org["b2"].pk)


def test_seamstress_sees_only_herself_and_her_brigades(users, org):
    assert set(visible_seamstresses(users["seamstress"])) == {org["anna"]}
    # Анна состоит в бригадах двух цехов
    assert set(visible_brigades(users["seamstress"])) == {org["b1"], org["b3"]}


def test_orders_scope_by_workshop(users, org):
    client = Client.objects.create(name="К")
    o1 = Order.objects.create(client=client, workshop=org["w1"], title="Заказ 1")
    o2 = Order.objects.create(client=client, workshop=org["w2"], title="Заказ 2")
    assert set(visible_orders(users["admin"])) == {o1, o2}
    assert set(visible_orders(users["chief"])) == {o1}
    assert set(visible_orders(users["master"])) == {o1}
    assert set(visible_orders(users["seamstress"])) == {o1, o2}
