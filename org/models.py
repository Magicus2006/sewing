from django.db import models


class Workshop(models.Model):
    name = models.CharField("Название", max_length=100, unique=True)
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name = "Цех"
        verbose_name_plural = "Цеха"
        ordering = ["name"]

    def __str__(self):
        return self.name


class Brigade(models.Model):
    workshop = models.ForeignKey(Workshop, verbose_name="Цех", on_delete=models.PROTECT, related_name="brigades")
    name = models.CharField("Название", max_length=100)
    is_active = models.BooleanField("Активна", default=True)

    class Meta:
        verbose_name = "Бригада"
        verbose_name_plural = "Бригады"
        ordering = ["workshop__name", "name"]
        constraints = [models.UniqueConstraint(fields=["workshop", "name"], name="uniq_brigade_name_in_workshop")]

    def __str__(self):
        return f"{self.name} ({self.workshop})"


class Seamstress(models.Model):
    full_name = models.CharField("ФИО", max_length=200)
    phone = models.CharField("Телефон", max_length=20, blank=True)
    is_active = models.BooleanField("Работает", default=True)
    brigades = models.ManyToManyField(
        Brigade, through="SeamstressBrigade", related_name="seamstresses", verbose_name="Бригады"
    )

    class Meta:
        verbose_name = "Швея"
        verbose_name_plural = "Швеи"
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


class SeamstressBrigade(models.Model):
    """Швея может состоять в нескольких бригадах."""

    seamstress = models.ForeignKey(Seamstress, on_delete=models.CASCADE, related_name="memberships")
    brigade = models.ForeignKey(Brigade, on_delete=models.CASCADE, related_name="memberships")
    is_active = models.BooleanField("Состоит в бригаде", default=True)

    class Meta:
        verbose_name = "Членство в бригаде"
        verbose_name_plural = "Членство в бригадах"
        constraints = [models.UniqueConstraint(fields=["seamstress", "brigade"], name="uniq_seamstress_brigade")]

    def __str__(self):
        return f"{self.seamstress} → {self.brigade}"
