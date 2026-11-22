from django import forms
from django.db.models import F, Max
from django.forms.models import BaseInlineFormSet

from .calc import MODE_FIXED, MODE_TIME


class HMSWidget(forms.MultiWidget):
    """Время в трёх полях: часы, минуты, секунды. В базе хранится в секундах."""

    def __init__(self, attrs=None):
        base = {"min": 0, "style": "width:4.5em;margin-right:.35em", "inputmode": "numeric"}
        widgets = [
            forms.NumberInput(attrs=base | {"placeholder": "ч", "aria-label": "часы", "max": 999}),
            forms.NumberInput(attrs=base | {"placeholder": "мин", "aria-label": "минуты", "max": 59}),
            forms.NumberInput(attrs=base | {"placeholder": "сек", "aria-label": "секунды", "max": 59}),
        ]
        super().__init__(widgets, attrs)

    def decompress(self, value):
        if value in (None, ""):
            return [None, None, None]
        value = int(value)
        return [value // 3600, value % 3600 // 60, value % 60]


class HMSField(forms.MultiValueField):
    widget = HMSWidget

    def __init__(self, **kwargs):
        fields = (
            forms.IntegerField(min_value=0, max_value=999, required=False),
            forms.IntegerField(min_value=0, max_value=59, required=False),
            forms.IntegerField(min_value=0, max_value=59, required=False),
        )
        kwargs.setdefault("required", False)
        super().__init__(fields=fields, require_all_fields=False, **kwargs)

    def compress(self, data_list):
        hours, minutes, seconds = [v or 0 for v in (data_list or [])] + [0] * (3 - len(data_list or []))
        return hours * 3600 + minutes * 60 + seconds


class ReorderableFormSet(BaseInlineFormSet):
    """Формсет операций, который позволяет менять номера местами.

    Ограничение «один номер на техкарту» проверяется в базе при каждой записи, поэтому перестановка 1 и 2
    упёрлась бы в чужой ещё не обновлённый номер. Перед сохранением измененные (и удаляемые) строки
    уводятся на временные номера, затем форма записывает им окончательные.
    """

    TEMP_SHIFT = 10000

    def save(self, commit=True):
        if commit and self.instance.pk:
            moving = [
                f.instance.pk
                for f in self.initial_forms
                if f.instance.pk and f.is_valid() and ("seq" in f.changed_data or f.cleaned_data.get("DELETE"))
            ]
            if moving:
                self.model.objects.filter(pk__in=moving).update(seq=F("seq") + self.TEMP_SHIFT)
        return super().save(commit)


def next_seq(operation, parent_field):
    """Следующий номер операции: на единицу больше самого большого номера в той же техкарте или изделии."""
    parent_id = getattr(operation, f"{parent_field}_id")
    last = 0
    if parent_id:
        last = type(operation).objects.filter(**{parent_field + "_id": parent_id}).aggregate(m=Max("seq"))["m"] or 0
    return last + 1


class OperationFormMixin:
    """Общая проверка операции: по времени нужно время замера, для фикса нужна сумма."""

    def clean(self):
        data = super().clean()
        mode = data.get("mode")
        if mode == MODE_FIXED:
            if data.get("fixed_rate") is None:
                self.add_error("fixed_rate", "Укажите фиксированную сумму за штуку.")
        elif mode == MODE_TIME:
            if not data.get("sample_time_sec"):
                self.add_error("sample_time_sec", "Укажите время замера.")
            data["fixed_rate"] = None
        return data


def operation_form(model):
    parent_field = "template" if model.__name__ == "TemplateOperation" else "item"

    class Form(OperationFormMixin, forms.ModelForm):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            seq = self.fields["seq"]
            seq.required = False
            seq.widget.attrs.update({"placeholder": "авто", "style": "width:4.5em"})
            seq.help_text = "Если оставить пустым, номер проставится автоматически."

        def validate_unique(self):
            # номер уникален в пределах техкарты, но его проверяет формсет по всем строкам сразу:
            # проверка строки по базе не дала бы поменять операции местами
            pass

        def save(self, commit=True):
            # новая операция без номера получает следующий за последним номером техкарты (изделия)
            if self.instance.seq is None:
                self.instance.seq = next_seq(self.instance, parent_field)
            return super().save(commit)

        sample_time_sec = HMSField(
            label="Время замера (ч / мин / сек)",
            help_text="Для фикс. суммы время нужно только для расчёта загрузки, его можно не указывать.",
        )

        class Meta:
            fields = "__all__"

    Form.Meta.model = model
    return Form
