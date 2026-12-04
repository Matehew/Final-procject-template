"""Ładuje przykładową bazę materiałów, maszyn i narzędzi.

UWAGA: wartości to typowe, orientacyjne dane podręcznikowe dla narzędzi
z węglika spiekanego – NIE są to dane konkretnego producenta. Producent
nazywa się "DEMO". Do pracy produkcyjnej zaimportuj dane z katalogu swojego
dostawcy (python manage.py import_tools plik.csv) lub wpisz je w panelu admina.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from machining.models import (
    CuttingData, Machine, Manufacturer, Material, Operation, Tool, ToolType,
)

MATERIALS = [
    # name, designation, iso, HB, kc11, mc, vc_factor, notes
    ("S235JR", "1.0038", "P", 120, 1500, 0.25, 1.15, "Stal konstrukcyjna"),
    ("C45", "1.0503", "P", 200, 1700, 0.25, 1.0, "Stal węglowa do ulepszania, stan normalizowany"),
    ("42CrMo4 ulepszona", "1.7225", "P", 280, 1900, 0.25, 0.8, "~30 HRC"),
    ("40CrMnMoS8-6", "1.2312", "P", 300, 2000, 0.25, 0.75, "Stal na formy, ulepszona ~30 HRC"),
    ("X5CrNi18-10", "1.4301 / AISI 304", "M", 180, 2000, 0.21, 1.0, "Austenityczna stal nierdzewna"),
    ("X2CrNiMo17-12-2", "1.4404 / AISI 316L", "M", 180, 2050, 0.21, 0.9, ""),
    ("EN-GJL-250", "Żeliwo szare", "K", 200, 1100, 0.28, 1.0, ""),
    ("EN-GJS-500-7", "Żeliwo sferoidalne", "K", 200, 1350, 0.28, 0.85, ""),
    ("EN AW-6082 T6", "PA4", "N", 95, 700, 0.25, 1.0, "Stop aluminium"),
    ("EN AW-7075 T6", "PA9", "N", 150, 800, 0.25, 0.9, "Stop aluminium wysokowytrzymały"),
    ("CuZn39Pb3", "Mosiądz MO58", "N", 110, 700, 0.25, 0.6, ""),
    ("Ti6Al4V", "Grade 5", "S", 330, 1500, 0.23, 1.0, "Stop tytanu"),
    ("Stal hartowana 50 HRC", "np. 1.2379 / 1.2343", "H", 480, 3000, 0.25, 1.0, ""),
]

MACHINES = [
    ("Centrum pionowe 8000", 8000, 11, 10000),
    ("Centrum pionowe 12000", 12000, 15, 24000),
    ("Frezarka konwencjonalna", 3000, 4, 1500),
]

# Dane skrawania frezów VHM: iso -> operation -> (vc_min, vc_max, fz_per_mm_D, ap×D, ae×D)
# fz_per_mm_D: posuw na ostrze dla D=1 mm (skalowany liniowo ze średnicą, z ograniczeniem).
END_MILL_DATA = {
    "universal": {  # frez 4-ostrzowy do stali
        "P": {"slot": (80, 120, 0.0045, 1.0, 1.0), "contour": (120, 180, 0.0060, 2.0, 0.3), "face": (120, 180, 0.0060, 0.1, 0.75)},
        "M": {"slot": (50, 80, 0.0035, 0.75, 1.0), "contour": (70, 110, 0.0050, 1.5, 0.25), "face": (70, 110, 0.0050, 0.1, 0.75)},
        "K": {"slot": (100, 140, 0.0050, 1.0, 1.0), "contour": (130, 200, 0.0065, 2.0, 0.3), "face": (130, 200, 0.0065, 0.1, 0.75)},
        "S": {"slot": (30, 45, 0.0030, 0.5, 1.0), "contour": (45, 70, 0.0040, 1.5, 0.15), "face": (45, 70, 0.0040, 0.1, 0.5)},
        "H": {"slot": (40, 60, 0.0020, 0.1, 1.0), "contour": (60, 100, 0.0030, 1.0, 0.05), "face": (60, 100, 0.0030, 0.05, 0.5)},
    },
    "alu": {  # frez 3-ostrzowy, polerowany, do aluminium
        "N": {"slot": (300, 500, 0.0080, 1.0, 1.0), "contour": (400, 700, 0.0100, 2.0, 0.5), "face": (400, 700, 0.0100, 0.2, 0.75)},
        "P": {"slot": (70, 100, 0.0040, 0.75, 1.0), "contour": (100, 150, 0.0055, 1.5, 0.3), "face": (100, 150, 0.0055, 0.1, 0.75)},
    },
    "rough": {  # frez 3-ostrzowy z łamaczem wióra (zgrubny), stal/nierdzewka
        "P": {"slot": (70, 110, 0.0050, 1.0, 1.0), "contour": (100, 150, 0.0070, 2.0, 0.5)},
        "M": {"slot": (45, 70, 0.0040, 0.75, 1.0), "contour": (60, 90, 0.0055, 1.5, 0.4)},
        "K": {"slot": (90, 130, 0.0055, 1.0, 1.0), "contour": (120, 170, 0.0075, 2.0, 0.5)},
    },
}

END_MILLS = [
    # family, flutes, diameters, coating, name, cutting length ×D, reach ×D
    ("universal", 4, [4, 6, 8, 10, 12, 16], "AlTiN", "Frez VHM 4-ostrzowy uniwersalny", 2.0, 3.0),
    ("alu", 3, [4, 6, 8, 10, 12, 16, 20], "bez powłoki / polerowany", "Frez VHM 3-ostrzowy do aluminium", 2.5, 3.0),
    ("rough", 3, [6, 8, 10, 12, 16], "TiAlN", "Frez VHM 3-ostrzowy zgrubny z łamaczem wióra", 2.0, 2.5),
]

DRILL_DATA = {  # iso -> (vc_min, vc_max, fn_per_mm_D)
    "P": (80, 110, 0.020),
    "M": (40, 60, 0.015),
    "K": (90, 130, 0.025),
    "N": (150, 250, 0.030),
    "S": (25, 40, 0.012),
    "H": (35, 50, 0.010),
}
DRILL_DIAMETERS = [3.3, 4, 4.2, 5, 6, 6.8, 8, 8.5, 10, 10.2, 12, 14, 16]

FACE_MILLS = [(40, 4), (50, 5), (63, 6), (80, 7)]
FACE_MILL_DATA = {  # iso -> (vc_min, vc_max, fz, ap_mm)
    "P": (180, 260, 0.15, 3.0),
    "M": (140, 200, 0.12, 2.5),
    "K": (180, 280, 0.18, 3.0),
    "N": (500, 1200, 0.12, 5.0),
    "S": (40, 60, 0.10, 1.5),
    "H": (80, 120, 0.08, 0.5),
}


def scaled_fz(per_mm, d, cap_d=16):
    return round(per_mm * min(d, cap_d), 4)


class Command(BaseCommand):
    help = "Ładuje przykładowe (orientacyjne) materiały, maszyny i narzędzia producenta DEMO."

    @transaction.atomic
    def handle(self, *args, **options):
        for name, desig, iso, hb, kc, mc, vcf, notes in MATERIALS:
            Material.objects.update_or_create(
                name=name,
                defaults=dict(designation=desig, iso_group=iso, hardness_hb=hb,
                              kc11=kc, mc=mc, vc_factor=vcf, notes=notes),
            )
        for name, rpm, kw, feed in MACHINES:
            Machine.objects.update_or_create(
                name=name, defaults=dict(max_rpm=rpm, max_power_kw=kw, max_feed=feed)
            )

        demo, _ = Manufacturer.objects.get_or_create(name="DEMO")
        n_tools = 0

        for family, z, diameters, coating, name, lc, reach in END_MILLS:
            prefix = {"universal": "EM4U", "alu": "EM3A", "rough": "EM3R"}[family]
            for d in diameters:
                tool, _ = Tool.objects.update_or_create(
                    manufacturer=demo, catalog_number=f"{prefix}-{d:03g}",
                    defaults=dict(name=name, tool_type=ToolType.END_MILL, diameter=d,
                                  flutes=z, cutting_length=round(lc * d, 1),
                                  reach=round(reach * d, 1), coating=coating,
                                  center_cutting=True),
                )
                n_tools += 1
                for iso, ops in END_MILL_DATA[family].items():
                    for op, (vmin, vmax, fz_mm, ap, ae) in ops.items():
                        CuttingData.objects.update_or_create(
                            tool=tool, iso_group=iso, operation=op,
                            defaults=dict(vc_min=vmin, vc_max=vmax,
                                          fz=scaled_fz(fz_mm, d), ap_max=ap, ae_max=ae),
                        )

        for ratio, coolant in ((3, False), (5, True), (8, True)):
            for d in DRILL_DIAMETERS:
                tool, _ = Tool.objects.update_or_create(
                    manufacturer=demo, catalog_number=f"DR{ratio}D-{d:05.2f}",
                    defaults=dict(name=f"Wiertło VHM {ratio}×D" + (" z chłodzeniem wewn." if coolant else ""),
                                  tool_type=ToolType.DRILL, diameter=d, flutes=2,
                                  cutting_length=round((ratio + 1.5) * d, 1),
                                  max_depth_ratio=ratio, point_angle=140,
                                  internal_coolant=coolant, coating="TiAlN"),
                )
                n_tools += 1
                for iso, (vmin, vmax, fn_mm) in DRILL_DATA.items():
                    if ratio == 8:  # długie wiertła – nieco ostrożniej
                        vmin, vmax = vmin * 0.9, vmax * 0.9
                    CuttingData.objects.update_or_create(
                        tool=tool, iso_group=iso, operation=Operation.DRILL,
                        defaults=dict(vc_min=vmin, vc_max=vmax,
                                      fz=round(fn_mm * d, 3), ap_max=ratio, ae_max=1),
                    )

        for d, z in FACE_MILLS:
            tool, _ = Tool.objects.update_or_create(
                manufacturer=demo, catalog_number=f"FM45-{d:03d}",
                defaults=dict(name="Głowica 45° z płytkami", tool_type=ToolType.FACE_MILL,
                              diameter=d, flutes=z, cutting_length=6, reach=6,
                              center_cutting=False, coating="płytki CVD/PVD"),
            )
            n_tools += 1
            for iso, (vmin, vmax, fz, ap_mm) in FACE_MILL_DATA.items():
                CuttingData.objects.update_or_create(
                    tool=tool, iso_group=iso, operation=Operation.FACE,
                    defaults=dict(vc_min=vmin, vc_max=vmax, fz=fz,
                                  ap_max=round(ap_mm / d, 4), ae_max=0.8),
                )

        self.stdout.write(self.style.SUCCESS(
            f"Załadowano {len(MATERIALS)} materiałów, {len(MACHINES)} maszyny, {n_tools} narzędzi (DEMO)."
        ))
