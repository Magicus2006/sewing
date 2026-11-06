import pytest
from django.core.cache import cache

from accounts.models import Role, User
from org.models import Brigade, Seamstress, SeamstressBrigade, Workshop


@pytest.fixture(autouse=True)
def _fast_hashers(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def org(db):
    w1 = Workshop.objects.create(name="Цех 1")
    w2 = Workshop.objects.create(name="Цех 2")
    b1 = Brigade.objects.create(workshop=w1, name="Бригада А")
    b2 = Brigade.objects.create(workshop=w1, name="Бригада Б")
    b3 = Brigade.objects.create(workshop=w2, name="Бригада В")
    anna = Seamstress.objects.create(full_name="Анна")
    olga = Seamstress.objects.create(full_name="Ольга")
    vera = Seamstress.objects.create(full_name="Вера")
    SeamstressBrigade.objects.create(seamstress=anna, brigade=b1)
    SeamstressBrigade.objects.create(seamstress=anna, brigade=b3)  # Анна работает в двух цехах
    SeamstressBrigade.objects.create(seamstress=olga, brigade=b2)
    SeamstressBrigade.objects.create(seamstress=vera, brigade=b3)
    return dict(w1=w1, w2=w2, b1=b1, b2=b2, b3=b3, anna=anna, olga=olga, vera=vera)


@pytest.fixture
def users(org):
    return dict(
        admin=User.objects.create_user("70000000001", "secret1", full_name="Админ", role=Role.ADMIN),
        chief=User.objects.create_user("70000000002", "secret1", full_name="Начальник", role=Role.CHIEF, workshop=org["w1"]),
        master=User.objects.create_user("70000000003", "secret1", full_name="Мастер", role=Role.MASTER, brigade=org["b1"]),
        seamstress=User.objects.create_user("70000000004", "secret1", full_name="Анна", role=Role.SEAMSTRESS, seamstress=org["anna"]),
    )
