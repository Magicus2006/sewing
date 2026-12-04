"""Номера изделий: префикс из двух букв (привязан к клиенту) и порядковый номер, например ВК01, ВК02.

Русские и латинские буквы выглядят одинаково (А и A, В и B, К и K), но это разные символы.
Чтобы не получить «одинаковые» на вид номера, префикс не может смешивать алфавиты,
а уникальность проверяется с учётом таких двойников.
"""
import re

from .models import Client, OrderItem

CYR = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЭЮЯ"           # без Ё, Й, Ы, Ъ, Ь: на них префикс не начинается
LAT = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
NUMBER_RE = re.compile(r"^([A-Z]{2}|[А-ЯЁ]{2})(\d{2,})$")
LEGAL_FORMS = {"ООО", "ОАО", "ЗАО", "ПАО", "АО", "ИП", "НКО", "ТОО", "LLC", "LTD", "INC", "OOO", "ZAO", "OAO"}

# кириллица -> похожая латиница
_LOOKALIKE = str.maketrans("АВЕКМНОРСТУХ", "ABEKMHOPCTYX")


def fold(value):
    """Вид «для сравнения»: русские буквы-двойники заменены латинскими."""
    return (value or "").upper().translate(_LOOKALIKE)


def split_number(number):
    """'ВК07' -> ('ВК', 7); None, если номер не подходит под формат."""
    m = NUMBER_RE.match((number or "").strip().upper())
    return (m.group(1), int(m.group(2))) if m else None


def prefix_taken(prefix, exclude_client_id=None):
    qs = Client.objects.exclude(prefix="")
    if exclude_client_id:
        qs = qs.exclude(pk=exclude_client_id)
    return any(fold(p) == fold(prefix) for p in qs.values_list("prefix", flat=True))


def number_taken(number, exclude_item_id=None):
    qs = OrderItem.objects.exclude(number__isnull=True)
    if exclude_item_id:
        qs = qs.exclude(pk=exclude_item_id)
    target = fold(number)
    return any(fold(n) == target for n in qs.values_list("number", flat=True))


def suggest_prefix(client):
    """Префикс по названию клиента: первые две буквы (без «ООО», «ИП» и т. п.), при совпадении подбирается другая пара."""
    words = [w for w in re.findall(r"[A-Za-zА-Яа-яЁё]+", client.name or "") if w.upper() not in LEGAL_FORMS]
    letters = [c for c in "".join(words).upper() if c in CYR or c in LAT]
    alphabet = LAT if letters and letters[0] in LAT else CYR
    letters = [c for c in letters if c in alphabet]
    candidates = []
    for i in range(len(letters)):
        for j in range(i + 1, len(letters)):
            candidates.append(letters[i] + letters[j])
    if letters:
        candidates += [letters[0] + c for c in alphabet]
    candidates += [a + b for a in alphabet for b in alphabet]
    for cand in candidates:
        if not prefix_taken(cand, exclude_client_id=client.pk):
            return cand
    return alphabet[0] * 2


def next_number(client, prefix=None):
    """Следующий свободный номер для префикса клиента: самый большой из существующих плюс один, минимум две цифры."""
    prefix = prefix or client.prefix or suggest_prefix(client)
    last = 0
    for number in OrderItem.objects.filter(number__isnull=False).values_list("number", flat=True):
        parts = split_number(number)
        if parts and fold(parts[0]) == fold(prefix):
            last = max(last, parts[1])
    return f"{prefix}{last + 1:02d}"
