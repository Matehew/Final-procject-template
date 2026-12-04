"""Modele danych: materiały, narzędzia, dane skrawania producentów i maszyny."""

from django.db import models


class IsoGroup(models.TextChoices):
    """Grupy materiałów obrabianych wg ISO 513 (używane w katalogach producentów)."""

    P = "P", "P – stale niestopowe i stopowe"
    M = "M", "M – stale nierdzewne"
    K = "K", "K – żeliwa"
    N = "N", "N – metale nieżelazne (Al, Cu)"
    S = "S", "S – superstopy i tytan"
    H = "H", "H – materiały utwardzone"


class Operation(models.TextChoices):
    SLOT = "slot", "Rowek / wybranie (fasolka, kieszeń)"
    CONTOUR = "contour", "Frezowanie gabarytu (konturu)"
    FACE = "face", "Planowanie"
    DRILL = "drill", "Wiercenie"


class ToolType(models.TextChoices):
    END_MILL = "end_mill", "Frez walcowo-czołowy"
    FACE_MILL = "face_mill", "Głowica / frez czołowy"
    DRILL = "drill", "Wiertło"


class Material(models.Model):
    name = models.CharField("nazwa", max_length=100, unique=True)
    designation = models.CharField(
        "oznaczenie (W.Nr / EN / AISI)", max_length=100, blank=True
    )
    iso_group = models.CharField("grupa ISO", max_length=1, choices=IsoGroup.choices)
    hardness_hb = models.PositiveIntegerField("twardość [HB]", null=True, blank=True)
    kc11 = models.FloatField(
        "kc1.1 [N/mm²]",
        help_text="Właściwa siła skrawania dla grubości wióra 1 mm.",
    )
    mc = models.FloatField(
        "mc", default=0.25, help_text="Wykładnik grubości wióra (zwykle 0,2–0,3)."
    )
    vc_factor = models.FloatField(
        "współczynnik prędkości",
        default=1.0,
        help_text=(
            "Mnożnik vc względem wartości katalogowej dla grupy ISO "
            "(np. 0,8 dla twardszego gatunku w obrębie grupy)."
        ),
    )
    notes = models.TextField("uwagi", blank=True)

    class Meta:
        ordering = ["iso_group", "name"]
        verbose_name = "materiał"
        verbose_name_plural = "materiały"

    def __str__(self):
        label = self.name
        if self.designation:
            label += f" ({self.designation})"
        return label


class Manufacturer(models.Model):
    name = models.CharField("nazwa", max_length=100, unique=True)
    website = models.URLField("strona", blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "producent"
        verbose_name_plural = "producenci"

    def __str__(self):
        return self.name


class Tool(models.Model):
    manufacturer = models.ForeignKey(
        Manufacturer, on_delete=models.PROTECT, related_name="tools",
        verbose_name="producent",
    )
    catalog_number = models.CharField("nr katalogowy", max_length=100)
    name = models.CharField("nazwa", max_length=200)
    tool_type = models.CharField("typ", max_length=20, choices=ToolType.choices)
    diameter = models.FloatField("średnica D [mm]")
    flutes = models.PositiveSmallIntegerField("liczba ostrzy z")
    cutting_length = models.FloatField(
        "długość części roboczej [mm]",
        help_text="Maks. głębokość skrawania jednym przejściem (ap) lub głębokość wiercenia.",
    )
    reach = models.FloatField(
        "wysięg / długość użytkowa [mm]",
        null=True, blank=True,
        help_text="Maks. głębokość, na jaką narzędzie może wejść (z szyjką). Puste = długość robocza.",
    )
    corner_radius = models.FloatField("promień naroża [mm]", default=0)
    center_cutting = models.BooleanField(
        "skrawa przez środek", default=True,
        help_text="Czy frez może zagłębiać się pionowo / po rampie.",
    )
    coating = models.CharField("powłoka", max_length=50, blank=True)
    internal_coolant = models.BooleanField("chłodzenie wewnętrzne", default=False)
    point_angle = models.FloatField(
        "kąt wierzchołkowy [°]", null=True, blank=True, help_text="Tylko wiertła."
    )
    max_depth_ratio = models.FloatField(
        "maks. L/D wiercenia", null=True, blank=True,
        help_text="Tylko wiertła, np. 3, 5, 8 (×D).",
    )
    notes = models.TextField("uwagi", blank=True)

    class Meta:
        ordering = ["tool_type", "diameter", "manufacturer__name"]
        unique_together = [("manufacturer", "catalog_number")]
        verbose_name = "narzędzie"
        verbose_name_plural = "narzędzia"

    def __str__(self):
        return f"{self.manufacturer} {self.catalog_number} – {self.name} Ø{self.diameter:g}"

    @property
    def usable_depth(self):
        """Maksymalna głębokość, na jaką narzędzie może wejść w materiał."""
        if self.tool_type == ToolType.DRILL and self.max_depth_ratio:
            return self.max_depth_ratio * self.diameter
        return max(self.reach or 0, self.cutting_length)


class CuttingData(models.Model):
    """Zalecane dane skrawania z katalogu producenta: narzędzie × grupa ISO × operacja."""

    tool = models.ForeignKey(
        Tool, on_delete=models.CASCADE, related_name="cutting_data",
        verbose_name="narzędzie",
    )
    iso_group = models.CharField("grupa ISO", max_length=1, choices=IsoGroup.choices)
    operation = models.CharField("operacja", max_length=10, choices=Operation.choices)
    vc_min = models.FloatField("vc min [m/min]")
    vc_max = models.FloatField("vc max [m/min]")
    fz = models.FloatField(
        "fz [mm/ostrze]",
        help_text="Posuw na ostrze. Dla wierteł: posuw na obrót fn [mm/obr].",
    )
    ap_max = models.FloatField(
        "ap max [×D]", help_text="Maks. głębokość skrawania jako wielokrotność D."
    )
    ae_max = models.FloatField(
        "ae max [×D]", default=1.0,
        help_text="Maks. szerokość skrawania jako wielokrotność D (rowek = 1,0).",
    )

    class Meta:
        unique_together = [("tool", "iso_group", "operation")]
        verbose_name = "dane skrawania"
        verbose_name_plural = "dane skrawania"

    def __str__(self):
        return f"{self.tool.catalog_number} / {self.iso_group} / {self.get_operation_display()}"

    @property
    def vc_nominal(self):
        return (self.vc_min + self.vc_max) / 2


class Machine(models.Model):
    name = models.CharField("nazwa", max_length=100, unique=True)
    max_rpm = models.PositiveIntegerField("maks. obroty [obr/min]")
    max_power_kw = models.FloatField("moc wrzeciona [kW]")
    max_feed = models.PositiveIntegerField("maks. posuw roboczy [mm/min]", default=10000)
    efficiency = models.FloatField("sprawność napędu η", default=0.8)

    class Meta:
        ordering = ["name"]
        verbose_name = "maszyna"
        verbose_name_plural = "maszyny"

    def __str__(self):
        return f"{self.name} ({self.max_rpm} obr/min, {self.max_power_kw:g} kW)"
