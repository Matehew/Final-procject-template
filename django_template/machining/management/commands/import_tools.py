"""Import narzędzi i danych skrawania z pliku CSV (np. przepisanego z katalogu producenta).

Jeden wiersz = narzędzie + jeden zestaw danych skrawania (grupa ISO × operacja).
To samo narzędzie może występować w wielu wierszach. Separator: przecinek lub średnik.
Wzór pliku: machining/sample_data/tools_template.csv
"""

import csv
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from machining.models import CuttingData, IsoGroup, Manufacturer, Operation, Tool, ToolType

REQUIRED = [
    "manufacturer", "catalog_number", "name", "tool_type", "diameter", "flutes",
    "cutting_length", "iso_group", "operation", "vc_min", "vc_max", "fz", "ap_max",
]


def _float(value, default=None):
    if value is None or str(value).strip() == "":
        return default
    return float(str(value).replace(",", "."))


def _bool(value, default=False):
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in {"1", "true", "tak", "t", "yes", "y"}


class Command(BaseCommand):
    help = "Importuje narzędzia i dane skrawania z pliku CSV."

    def add_arguments(self, parser):
        parser.add_argument("csv_file", type=Path)

    @transaction.atomic
    def handle(self, csv_file: Path, **options):
        if not csv_file.exists():
            raise CommandError(f"Brak pliku {csv_file}")
        text = csv_file.read_text(encoding="utf-8-sig")
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;")
        reader = csv.DictReader(text.splitlines(), dialect=dialect)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise CommandError(f"Brak kolumn: {', '.join(missing)}")

        tools, rows = set(), 0
        for line_no, row in enumerate(reader, start=2):
            try:
                if row["tool_type"] not in ToolType.values:
                    raise ValueError(f"tool_type musi być jednym z {ToolType.values}")
                if row["iso_group"] not in IsoGroup.values:
                    raise ValueError(f"iso_group musi być jednym z {IsoGroup.values}")
                if row["operation"] not in Operation.values:
                    raise ValueError(f"operation musi być jednym z {Operation.values}")
                manufacturer, _ = Manufacturer.objects.get_or_create(name=row["manufacturer"].strip())
                tool, _ = Tool.objects.update_or_create(
                    manufacturer=manufacturer,
                    catalog_number=row["catalog_number"].strip(),
                    defaults=dict(
                        name=row["name"].strip(),
                        tool_type=row["tool_type"],
                        diameter=_float(row["diameter"]),
                        flutes=int(row["flutes"]),
                        cutting_length=_float(row["cutting_length"]),
                        reach=_float(row.get("reach")),
                        corner_radius=_float(row.get("corner_radius"), 0),
                        center_cutting=_bool(row.get("center_cutting"), True),
                        coating=(row.get("coating") or "").strip(),
                        internal_coolant=_bool(row.get("internal_coolant")),
                        point_angle=_float(row.get("point_angle")),
                        max_depth_ratio=_float(row.get("max_depth_ratio")),
                    ),
                )
                CuttingData.objects.update_or_create(
                    tool=tool, iso_group=row["iso_group"], operation=row["operation"],
                    defaults=dict(
                        vc_min=_float(row["vc_min"]), vc_max=_float(row["vc_max"]),
                        fz=_float(row["fz"]), ap_max=_float(row["ap_max"]),
                        ae_max=_float(row.get("ae_max"), 1.0),
                    ),
                )
            except (ValueError, TypeError) as exc:
                raise CommandError(f"Wiersz {line_no}: {exc}") from exc
            tools.add(tool.pk)
            rows += 1
        self.stdout.write(self.style.SUCCESS(f"Zaimportowano {rows} wierszy danych dla {len(tools)} narzędzi."))
