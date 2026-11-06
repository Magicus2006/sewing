from django.core.cache import cache

LIMIT = 10
WINDOW = 15 * 60


def _key(phone):
    return f"pwlogin:{phone}"


def is_blocked(phone):
    return cache.get(_key(phone), 0) >= LIMIT


def register_failure(phone):
    key = _key(phone)
    cache.set(key, cache.get(key, 0) + 1, WINDOW)


def reset(phone):
    cache.delete(_key(phone))
