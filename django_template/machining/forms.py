from django import forms

from .models import Machine, Material, Operation


class JobForm(forms.Form):
    operation = forms.ChoiceField(label="Operacja", choices=Operation.choices)
    material = forms.ModelChoiceField(label="Materiał", queryset=Material.objects.all())
    machine = forms.ModelChoiceField(
        label="Maszyna (opcjonalnie)", queryset=Machine.objects.all(), required=False,
        help_text="Ogranicza obroty, posuw i moc do możliwości obrabiarki.",
    )

    width = forms.FloatField(label="Szerokość [mm]", min_value=0.1, required=False)
    length = forms.FloatField(label="Długość [mm]", min_value=0.1, required=False)
    depth = forms.FloatField(label="Głębokość / wysokość / naddatek [mm]", min_value=0.01, required=False)
    radial_stock = forms.FloatField(label="Naddatek promieniowy [mm]", min_value=0.01, required=False)
    contour_length = forms.FloatField(label="Długość konturu [mm]", min_value=0.1, required=False)
    hole_diameter = forms.FloatField(label="Średnica otworu [mm]", min_value=0.1, required=False)
    hole_count = forms.IntegerField(label="Liczba sztuk / otworów", min_value=1, initial=1, required=False)

    REQUIRED = {
        Operation.SLOT: ["width", "length", "depth"],
        Operation.CONTOUR: ["depth", "radial_stock", "contour_length"],
        Operation.FACE: ["width", "length", "depth"],
        Operation.DRILL: ["hole_diameter", "depth"],
    }

    def clean(self):
        cleaned = super().clean()
        op = cleaned.get("operation")
        for name in self.REQUIRED.get(op, []):
            if cleaned.get(name) in (None, ""):
                self.add_error(name, "Wymagane dla wybranej operacji.")
        if op == Operation.SLOT and cleaned.get("width") and cleaned.get("length"):
            if cleaned["length"] < cleaned["width"]:
                self.add_error("length", "Długość fasolki nie może być mniejsza niż szerokość.")
        if not cleaned.get("hole_count"):
            cleaned["hole_count"] = 1
        return cleaned
