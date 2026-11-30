# -*- coding: utf-8 -*-
r"""Patch ErFEL ATOC v0.1.5.4.6 / v0.1.6 -> v0.1.6.1 (naprawa: brak danych po 15.11.2026).

v0.1.6.1 (nowe): blad "Eksport SAP nie zawiera oczekiwanego naglowka Material/Total".
 - naglowki eksportu rozpoznawane takze po polsku/niemiecku (Materiał, Suma,
   Razem, Gniazdo robocze, Gesamt...), format listy ALV z '|' oraz ';',
 - daty RRRR.MM.DD i RRRR/MM/DD,
 - gdy eksport nadal nie pasuje: komunikat bledu pokazuje poczatek schowka,
   a pelna tresc zapisuje sie w diagnostics\bad_export_<od>_<do>.txt.

Uruchomienie (z katalogu projektu ErFel_ATOC_CLAR_WE):
    .venv\Scripts\python.exe patch_ErFEL_ATOC_v0.1.6.1.py

Co naprawia:
 1. Blad pierwszego dnia (np. 16.11) przerywal cala aktualizacje - zadne
    kolejne dni nie byly pobierane. Teraz blad jednego dnia jest zapisywany
    na liscie bledow, a pobieranie idzie dalej (stop dopiero po 3 kolejnych
    bledach bez zadnego sukcesu).
 2. Brak przycisku eksportu byl cicho zapisywany jako "brak produkcji" (zera).
    Takie dni nigdy nie byly pobierane ponownie (odswiezanie tylko 7 dni).
    Teraz: blad SAP = blad techniczny; dni zapisane jako zera z ostatnich
    31 dni sa automatycznie pobierane ponownie -> luka od 16.11 uzupelni sie
    sama przy "2. Aktualizuj caly raport".
 3. Wiersze z innym dniem w eksporcie (np. zmiana nocna) przerywaly pobieranie
    bledem "Dane schowka dotycza ...". Teraz sa pomijane i opisane w logu.
 4. Polaczenie SAP: CoInitialize w watku, GetObject("SAPGUI") jako standardowa
    metoda, ROT z Dispatch i QueryInterface, ponowne polaczenie po bledzie.
 5. Liczby z separatorem tysiecy (1.234), niewidoczne znaki w eksporcie,
    timeouty z config.json (sap.timeouts), wykrywanie nieodswiezonego schowka.
 6. "Aktualizuj caly raport" moze pobrac caly zakres jednym eksportem
    (checkbox), z automatycznym przejsciem dzien po dniu przy bledzie.
 7. Otwarty plik Excel nie ukrywa juz tego, ze dane zapisano w bazie.
 8. Odczyt pol Tkinter (tygodnie, checkbox) w watku glownym.

Bezpieczenstwo: kopia zapasowa w backup_patch_v0.1.6_<data>, kontrola skladni,
test importu i parsera; przy bledzie pliki sa automatycznie przywracane.
Nie zmienia: config.json, excel_report.py, aggregator.py, models.py, config.py,
bazy danych.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import ast
import py_compile
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
MARKER = "ERFEL_PATCH v0.1.6"

FILES = {
    "src/erfel/__init__.py": r'''__version__ = "0.1.6.1"
''',
    "src/erfel/parser.py": r'''import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from .models import DailyRecord

# v0.1.6: parser czyta caly eksport (jeden dzien albo caly zakres) i przypisuje
# wiersze do dni na podstawie kolumny daty. Wiersze z innych dni nie przerywaja
# juz pobierania, tylko sa pomijane i raportowane jako ostrzezenie w logu.

_DATE_PATTERNS = (
    (r"\d{2}\.\d{2}\.\d{4}", "%d.%m.%Y"),
    (r"\d{8}", "%Y%m%d"),
    (r"\d{4}-\d{2}-\d{2}", "%Y-%m-%d"),
    (r"\d{4}\.\d{2}\.\d{2}", "%Y.%m.%d"),
    (r"\d{4}/\d{2}/\d{2}", "%Y/%m/%d"),
)

# v0.1.6.1: nazwy kolumn w roznych jezykach logowania SAP (EN/PL/DE).
MATERIAL_NAMES = ("Material", "Materiał", "Materialnummer", "Material Number",
                  "Numer materiału", "Nr materiału", "Indeks")
MATERIAL_PREFIXES = ("material", "materiał")
TOTAL_NAMES = ("Total", "Suma", "Razem", "Ogółem", "Gesamt", "Summe", "Gesamtmenge",
               "Total quantity", "Ilość całkowita")
TOTAL_PREFIXES = ("total", "suma", "razem", "gesamt", "ogółem")
WORK_NAMES = ("Work Ctr", "Work Center", "WorkCtr", "Arbeitsplatz", "Arbeitspl.",
              "Gniazdo robocze", "Gn.rob.", "Stanowisko robocze")
WORK_PREFIXES = ("work c", "gniazdo", "arbeitspl", "stanowisko")

# Znaki niewidoczne, ktore SAP/Excel potrafia dolaczyc do komorek eksportu.
_INVISIBLE = "﻿​‌‍⁠\xa0"

HEADER_ERROR = "Nie znaleziono nagłówka z kolumnami Material i Total."


def _clean(value):
    value = value or ""
    for char in _INVISIBLE:
        value = value.replace(char, " ")
    return value.strip()


def _parse_date(value):
    value = _clean(value)
    # Akceptujemy tylko pelne, jednoznaczne formaty dat. Bez tej kontroli
    # kod wady 134045 byl interpretowany przez strptime jako 1340-04-05.
    for pattern, fmt in _DATE_PATTERNS:
        if not re.fullmatch(pattern, value):
            continue
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            return None
    return None


def _to_int(value):
    value = _clean(value).replace(" ", "")
    if not value:
        return 0
    negative = False
    # SAP zapisuje liczby ujemne jako "5-".
    if value.endswith("-") and len(value) > 1:
        negative = True
        value = value[:-1]
    # Separator tysiecy (1.234 / 1,234 / 1'234), np. przy wiekszej produkcji.
    if re.fullmatch(r"[-+]?\d{1,3}([.,']\d{3})+", value):
        value = re.sub(r"[.,']", "", value)
    if not re.fullmatch(r"[-+]?\d+", value):
        raise ValueError(f"Nieprawidłowa liczba całkowita: {value!r}")
    number = int(value)
    return -number if negative else number


def _find_column(clean, names, prefixes=()):
    lowered = [cell.lower() for cell in clean]
    for name in names:
        if name.lower() in lowered:
            return lowered.index(name.lower())
    for prefix in prefixes:
        for index, cell in enumerate(lowered):
            if cell.startswith(prefix):
                return index
    return None


@dataclass
class ExportData:
    """Wynik analizy calego eksportu SAP."""

    totals: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(lambda: [0, 0])))
    rows_per_day: dict = field(default_factory=lambda: defaultdict(int))
    matched_rows_per_day: dict = field(default_factory=lambda: defaultdict(int))
    other_materials: dict = field(default_factory=lambda: defaultdict(set))
    has_defect_column: bool = False

    @property
    def days(self):
        return set(self.rows_per_day)


def _split_rows(text):
    """Dzieli eksport na wiersze: tabulatory, lista ALV z '|' albo ';'."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\t" in text:
        return list(csv.reader(io.StringIO(text), delimiter="\t"))
    if "|" in text:
        rows = []
        for line in text.split("\n"):
            stripped = line.strip()
            if not stripped or set(stripped) <= set("-|+= "):
                continue
            if stripped.startswith("|"):
                stripped = stripped[1:]
            if stripped.endswith("|"):
                stripped = stripped[:-1]
            rows.append(stripped.split("|"))
        return rows
    if ";" in text:
        return list(csv.reader(io.StringIO(text), delimiter=";"))
    return list(csv.reader(io.StringIO(text), delimiter="\t"))


def _header_columns(clean):
    material_col = _find_column(clean, MATERIAL_NAMES, MATERIAL_PREFIXES)
    total_col = _find_column(clean, TOTAL_NAMES, TOTAL_PREFIXES)
    if material_col is None or total_col is None or material_col == total_col:
        return None
    return material_col, total_col


def has_export_header(text):
    """Czy tekst ze schowka wyglada na tabele raportu (kolumny materialu i sumy)."""
    if not text or not text.strip():
        return False
    return any(_header_columns([_clean(c) for c in row]) for row in _split_rows(text))


def parse_erfel_export(text, work_center, materials, defect_code):
    if not text or not text.strip():
        raise ValueError("Schowek jest pusty.")
    rows = _split_rows(text)
    header_idx = None
    index = None
    for i, row in enumerate(rows):
        clean = [_clean(c) for c in row]
        columns = _header_columns(clean)
        if columns is None:
            continue
        material_col, total_col = columns
        header_idx = i
        # Domyslnie data jest w pierwszej kolumnie (jak dotychczas). Szukamy
        # innej kolumny tylko wtedy, gdy pierwsza nie wyglada na kolumne daty.
        if clean and clean[0].lower().startswith(("date", "datum", "data")):
            date_col = 0
        else:
            date_col = _find_column(clean, ("Date", "Datum", "Data"), ("date", "datum", "data "))
        index = {
            "Material": material_col,
            "Total": total_col,
            "defect": _find_column(clean, (str(defect_code),)),
            "date": date_col if date_col is not None else 0,
            "work": _find_column(clean, WORK_NAMES, WORK_PREFIXES),
        }
        break
    if header_idx is None:
        raise ValueError(HEADER_ERROR)

    export = ExportData(has_defect_column=index["defect"] is not None)
    required = [value for value in index.values() if value is not None]
    for row in rows[header_idx + 1:]:
        if not row:
            continue
        row = list(row) + [""] * (max(required) + 1 - len(row))
        day = _parse_date(row[index["date"]])
        if day is None:
            continue
        work = _clean(row[index["work"]]) if index["work"] is not None else work_center
        if work != work_center:
            continue
        export.rows_per_day[day] += 1
        material = _clean(row[index["Material"]])
        if material not in materials:
            if material:
                export.other_materials[day].add(material)
            continue
        totals = export.totals[day][material]
        totals[0] += _to_int(row[index["Total"]])
        if index["defect"] is not None:
            totals[1] += _to_int(row[index["defect"]])
        export.matched_rows_per_day[day] += 1
    return export


def records_for_day(export, day, materials):
    status = "SUCCESS" if export.matched_rows_per_day.get(day) else "NO_DATA"
    by_material = export.totals.get(day, {})
    result = []
    for material, variant in materials.items():
        production, defects = by_material.get(material, (0, 0))
        rate = defects / production if production else 0.0
        result.append(DailyRecord(day, material, variant, production, defects, rate, status))
    return result


def parse_erfel_clipboard(text, expected_day, work_center, materials, defect_code,
                          strict_day=True):
    """Zgodnosc wsteczna: rekordy dla jednego dnia.

    Wiersze z innych dni sa pomijane. Parametr strict_day zostal zachowany
    dla zgodnosci wywolan, ale nie przerywa juz przetwarzania.
    """
    export = parse_erfel_export(text, work_center, materials, defect_code)
    return records_for_day(export, expected_day, materials)
''',
    "src/erfel/repository.py": r'''import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from .models import DailyRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_data (
 day TEXT NOT NULL, material TEXT NOT NULL, variant TEXT NOT NULL,
 production INTEGER NOT NULL, defects INTEGER NOT NULL, rate REAL NOT NULL,
 status TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(day, material));
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
 finished_at TEXT, planned INTEGER NOT NULL DEFAULT 0, success INTEGER NOT NULL DEFAULT 0,
 no_data INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL, message TEXT);
"""


class Repository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            con.executescript(SCHEMA)

    def connect(self):
        return sqlite3.connect(self.path)

    def upsert_records(self, records):
        now = datetime.now().isoformat(timespec="seconds")
        rows = [
            (r.day.isoformat(), r.material, r.variant, r.production, r.defects, r.rate, r.status, now)
            for r in records
        ]
        with self.connect() as con:
            con.executemany("""INSERT INTO daily_data VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(day,material) DO UPDATE SET variant=excluded.variant,
            production=excluded.production, defects=excluded.defects, rate=excluded.rate,
            status=excluded.status, updated_at=excluded.updated_at""", rows)

    def all_records(self, year):
        with self.connect() as con:
            rows = con.execute(
                "SELECT day,material,variant,production,defects,rate,status,updated_at "
                "FROM daily_data WHERE substr(day,1,4)=? ORDER BY day,material",
                (str(year),),
            ).fetchall()
        return [
            DailyRecord(date.fromisoformat(r[0]), r[1], r[2], r[3], r[4], r[5], r[6],
                        datetime.fromisoformat(r[7]))
            for r in rows
        ]

    def stored_days(self, year):
        with self.connect() as con:
            return {
                date.fromisoformat(r[0])
                for r in con.execute(
                    "SELECT DISTINCT day FROM daily_data WHERE substr(day,1,4)=?", (str(year),)
                )
            }

    def no_data_days(self, date_from, date_to):
        """Dni, dla ktorych wszystkie zapisane rekordy maja status NO_DATA (same zera)."""
        with self.connect() as con:
            return {
                date.fromisoformat(r[0])
                for r in con.execute(
                    "SELECT day FROM daily_data WHERE day BETWEEN ? AND ? "
                    "GROUP BY day HAVING SUM(CASE WHEN status='NO_DATA' THEN 0 ELSE 1 END)=0",
                    (date_from.isoformat(), date_to.isoformat()),
                )
            }

    def last_production_day(self, year):
        with self.connect() as con:
            row = con.execute(
                "SELECT MAX(day) FROM daily_data WHERE substr(day,1,4)=? AND production>0",
                (str(year),),
            ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None


def plan_days(repo, today, refresh_last_days=7, refresh_no_data_days=31):
    """Dni do pobrania z SAP.

    v0.1.6: oprocz brakujacych dni i ostatnich `refresh_last_days` dni
    ponownie pobierane sa dni zapisane jako zera (NO_DATA) z ostatnich
    `refresh_no_data_days` dni. Dzieki temu dni, ktore wczesniej blednie
    zapisano jako "brak produkcji" (np. 16.11 i pozniej), naprawiaja sie same.
    """
    end = today - timedelta(days=1)
    start = date(today.year, 1, 1)
    if end < start:
        return []
    all_days = []
    current = start
    while current <= end:
        all_days.append(current)
        current += timedelta(days=1)
    stored = repo.stored_days(today.year)
    refresh_from = max(start, end - timedelta(days=max(refresh_last_days - 1, 0)))
    no_data = set()
    if refresh_no_data_days and refresh_no_data_days > 0:
        no_data_from = max(start, end - timedelta(days=refresh_no_data_days - 1))
        no_data = repo.no_data_days(no_data_from, end)
    return sorted({d for d in all_days if d not in stored or d >= refresh_from or d in no_data})
''',
    "src/erfel/sap.py": r'''import platform
import time
from datetime import date
from pathlib import Path

from .parser import has_export_header

# ERFEL_PATCH v0.1.6
# ERFEL_PATCH v0.1.6.1


class SapError(RuntimeError):
    pass


class SapNoDataError(SapError):
    """Raport wykonal sie poprawnie, ale dla dnia nie ma danych produkcyjnych."""

    def __init__(self, message="", explicit=True):
        super().__init__(message)
        # explicit=False: SAP nie potwierdzil braku danych komunikatem,
        # wynik jest tylko domniemany (brak przycisku eksportu).
        self.explicit = explicit


NO_DATA_PHRASES = (
    "no data",
    "no records",
    "no values",
    "no entries",
    "list contains no data",
    "brak danych",
    "brak rekord",
    "brak wpis",
    "nie znaleziono danych",
    "nie wybrano danych",
    "keine daten",
    "keine werte",
    "keine eintrage",
    "keine eintraege",
    "keine einträge",
)

SELECTION_FIELD = "wnd[0]/usr/ctxtS_DATUM-LOW"
EXPORT_BUTTON = "wnd[0]/tbar[1]/btn[14]"


class SapErfelClient:
    def __init__(self, config):
        self.config = config
        self.session = None
        self.current_stage = "start"
        self._com_initialized = False
        self._last_export = None
        self._last_range = None
        raw = getattr(config, "raw", None) or {}
        timeouts = (raw.get("sap", {}) or {}).get("timeouts", {}) or {}
        self.timeout_transaction = self._timeout(timeouts, "transaction", 30)
        self.timeout_report = self._timeout(timeouts, "report", 60)
        self.timeout_clipboard = self._timeout(timeouts, "clipboard", 15)

    @staticmethod
    def _timeout(values, key, default):
        try:
            return max(5, int(values.get(key, default)))
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------------ COM
    def connect(self):
        if platform.system() != "Windows":
            raise SapError("Integracja SAP GUI dziala tylko w systemie Windows.")

        self.current_stage = "laczenie z SAP GUI"
        try:
            import pythoncom
            import win32com.client
        except ImportError as exc:
            raise SapError(
                "Brakuje biblioteki pywin32. Uruchom: "
                ".venv\\Scripts\\python.exe -m pip install pywin32"
            ) from exc

        # connect() jest wywolywane z watku roboczego Tkinter. Kazdy watek,
        # ktory korzysta z COM, musi najpierw zainicjalizowac COM dla siebie.
        if not self._com_initialized:
            try:
                pythoncom.CoInitialize()
            except Exception:
                # Watek mial juz zainicjalizowany COM w innym trybie - mozna dzialac dalej.
                pass
            self._com_initialized = True

        errors = []
        gui = self._gui_from_rot(pythoncom, win32com.client, errors)

        # Standardowa metoda z dokumentacji SAP GUI Scripting: moniker "SAPGUI".
        if gui is None:
            for moniker_name in ("SAPGUI", "SAPGUISERVER"):
                try:
                    candidate = win32com.client.GetObject(moniker_name)
                    candidate.GetScriptingEngine
                    gui = candidate
                    break
                except Exception as exc:
                    errors.append(f"GetObject('{moniker_name}'): {exc}")

        # Zachowany fallback dla instalacji, ktore udostepniaja standardowa klase COM.
        if gui is None:
            for class_name in ("SAPGUI", "SAPGUISERVER"):
                try:
                    candidate = win32com.client.GetObject(Class=class_name)
                    if candidate is not None:
                        candidate.GetScriptingEngine
                        gui = candidate
                        break
                except Exception as exc:
                    errors.append(f"{class_name}: {exc}")

        if gui is None:
            raise SapError(
                "Nie znaleziono aktywnego obiektu SAP GUI. Uruchom SAP, "
                "zaloguj sie i pozostaw otwarte okno transakcji lub SAP Easy Access. "
                "Sprawdz tez, czy SAP GUI Scripting jest wlaczony. "
                "Szczegoly: " + " | ".join(errors)
            )

        try:
            app = gui.GetScriptingEngine
            sessions = []
            for connection_index in range(app.Children.Count):
                connection = app.Children(connection_index)
                for session_index in range(connection.Children.Count):
                    session = connection.Children(session_index)
                    if session is not None:
                        sessions.append(session)

            if not sessions:
                raise SapError("SAP jest uruchomiony, ale nie znaleziono zalogowanej sesji.")

            usable = []
            for session in sessions:
                try:
                    if session.Info.User and not session.Busy:
                        usable.append(session)
                except Exception:
                    pass
            self.session = (usable or sessions)[0]
            return self.session
        except SapError:
            raise
        except Exception as exc:
            raise SapError(f"Nie mozna odczytac sesji SAP GUI Scripting: {exc}") from exc

    @staticmethod
    def _gui_from_rot(pythoncom, client, errors):
        # SAP Business Client nie zawsze rejestruje SAPGUI jako standardowy ProgID.
        # W takiej konfiguracji obiekt trzeba odnalezc w Running Object Table (ROT).
        try:
            bind_context = pythoncom.CreateBindCtx(0)
            running_objects = pythoncom.GetRunningObjectTable()
            monikers = running_objects.EnumRunning()
        except Exception as exc:
            errors.append(f"ROT: {exc}")
            return None

        while True:
            try:
                batch = monikers.Next(1)
            except Exception as exc:
                errors.append(f"ROT: {exc}")
                return None
            if not batch:
                return None
            moniker = batch[0]
            try:
                display_name = moniker.GetDisplayName(bind_context, None)
            except Exception:
                continue
            if "SAPGUI" not in (display_name or "").upper():
                continue
            try:
                raw_object = running_objects.GetObject(moniker)
            except Exception as exc:
                errors.append(f"ROT {display_name}: {exc}")
                continue
            # Najpierw zwykly Dispatch (dziala na wiekszosci instalacji),
            # potem jawne IDispatch dla starszych wersji SAP GUI.
            wrappers = (
                lambda: client.Dispatch(raw_object),
                lambda: client.Dispatch(raw_object.QueryInterface(pythoncom.IID_IDispatch)),
            )
            for wrap in wrappers:
                try:
                    candidate = wrap()
                    candidate.GetScriptingEngine
                    return candidate
                except Exception as exc:
                    errors.append(f"ROT {display_name}: {exc}")
        return None

    # -------------------------------------------------------------- helpers
    def _wait(self, timeout):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if not self.session.Busy:
                    return
            except Exception:
                pass
            time.sleep(0.2)
        raise SapError(
            f"Przekroczono czas oczekiwania na SAP ({timeout} s) podczas etapu: {self.current_stage}."
        )

    def _find(self, element_id):
        try:
            return self.session.findById(element_id)
        except Exception:
            return None

    def _status_text(self):
        try:
            return (self.session.findById("wnd[0]/sbar").text or "").strip()
        except Exception:
            return ""

    def _status_type(self):
        try:
            return (self.session.findById("wnd[0]/sbar").messageType or "").strip().upper()
        except Exception:
            return ""

    def _popup_text(self):
        try:
            if self.session.Children.Count <= 1:
                return ""
            popup = self.session.findById("wnd[1]")
            parts = []
            for index in range(popup.Children.Count):
                try:
                    value = popup.Children(index).text
                    if value:
                        parts.append(str(value))
                except Exception:
                    pass
            return " ".join(parts).strip()
        except Exception:
            return ""

    def _close_popup(self):
        try:
            if self.session.Children.Count > 1:
                self.session.findById("wnd[1]").sendVKey(0)
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _is_no_data_message(text):
        normalized = (text or "").lower()
        return any(phrase in normalized for phrase in NO_DATA_PHRASES)

    @staticmethod
    def _clipboard_clear():
        import win32clipboard
        for _ in range(10):
            try:
                win32clipboard.OpenClipboard()
                win32clipboard.EmptyClipboard()
                win32clipboard.CloseClipboard()
                return True
            except Exception:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
                time.sleep(0.1)
        return False

    @staticmethod
    def _clipboard_read(timeout=15):
        import win32clipboard
        end = time.time() + timeout
        last_error = None
        while time.time() < end:
            try:
                win32clipboard.OpenClipboard()
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    text = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
                    win32clipboard.CloseClipboard()
                    if text and text.strip():
                        return text
                else:
                    win32clipboard.CloseClipboard()
            except Exception as exc:
                last_error = exc
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
            time.sleep(0.25)
        raise SapError(
            f"Schowek nie zawiera danych tekstowych po eksporcie. Szczegoly: {last_error}"
        )

    @staticmethod
    def _preview(text, limit=350):
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        preview = " / ".join(lines[:4]).replace("\t", " | ")
        return preview[:limit] + ("..." if len(preview) > limit else "")

    def _save_bad_export(self, text, date_from, date_to):
        try:
            folder = Path(self.config.base_dir) / "diagnostics"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"bad_export_{date_from:%Y-%m-%d}_{date_to:%Y-%m-%d}.txt"
            path.write_text(text or "", encoding="utf-8")
            return path
        except Exception:
            return None

    # ---------------------------------------------------------------- fetch
    def fetch_range(self, date_from: date, date_to: date):
        return self._fetch(date_from, date_to)

    def fetch_day(self, day: date):
        return self._fetch(day, day)

    def _find_export_button(self, timeout=3.0):
        end = time.time() + timeout
        while True:
            button = self._find(EXPORT_BUTTON)
            if button is not None:
                return button
            if time.time() >= end:
                return None
            time.sleep(0.3)

    def _fetch(self, date_from: date, date_to: date):
        if self.session is None:
            self.connect()
        session = self.session
        try:
            self.current_stage = f"otwieranie {self.config.transaction}"
            session.findById("wnd[0]/tbar[0]/okcd").text = "/n" + self.config.transaction
            session.findById("wnd[0]").sendVKey(0)
            self._wait(self.timeout_transaction)

            self.current_stage = "ustawianie Plant i wariantu raportu"
            session.findById("wnd[0]/usr/ctxtP_WERKS").text = self.config.plant
            session.findById("wnd[0]/usr/radP_AUS_T").select()
            session.findById("wnd[0]/tbar[1]/btn[8]").press()
            self._wait(self.timeout_transaction)

            self.current_stage = "ustawianie kolumn raportu"
            for field in ("P_DAT_C", "P_ARB_C", "P_SCH_C", "P_MAT_C", "P_FSC_C", "P_BAU_C"):
                session.findById(f"wnd[0]/usr/chk{field}").selected = True
            session.findById("wnd[0]/usr/chkP_SDATUM").selected = True

            self.current_stage = "ustawianie daty i Work Center"
            session.findById("wnd[0]/usr/ctxtS_DATUM-LOW").text = date_from.strftime("%d.%m.%Y")
            session.findById("wnd[0]/usr/ctxtS_DATUM-HIGH").text = date_to.strftime("%d.%m.%Y")
            session.findById("wnd[0]/usr/ctxtS_ARBPL-LOW").text = self.config.work_center

            self.current_stage = "wykonywanie raportu"
            session.findById("wnd[0]/tbar[1]/btn[8]").press()
            self._wait(self.timeout_report)

            popup_text = self._popup_text()
            status_text = self._status_text()
            message = " ".join(part for part in (popup_text, status_text) if part)
            if self._is_no_data_message(message):
                self._close_popup()
                raise SapNoDataError(message or "Brak danych dla wybranego dnia.")

            export_button = self._find_export_button()
            if export_button is None:
                # v0.1.6: brak przycisku eksportu NIE jest juz automatycznie
                # traktowany jako "brak produkcji". Wczesniej kazda zmiana ekranu
                # lub komunikat SAP powodowaly ciche zapisanie zer w bazie.
                self._close_popup()
                still_on_selection = self._find(SELECTION_FIELD) is not None
                status_type = self._status_type()
                single_weekend_day = date_from == date_to and date_from.weekday() >= 5
                if status_type in ("E", "A"):
                    raise SapError(f"SAP zglosil blad po wykonaniu raportu: {message}")
                if still_on_selection or single_weekend_day:
                    raise SapNoDataError(
                        message or "Raport nie zwrocil danych.", explicit=True
                    )
                # Dzien roboczy bez przycisku eksportu i bez komunikatu: zapisujemy 0,
                # ale oznaczamy jako podejrzane. Takie dni sa automatycznie pobierane
                # ponownie przy kolejnych aktualizacjach (repository.plan_days).
                raise SapNoDataError(
                    "Raport nie udostepnil przycisku eksportu (wnd[0]/tbar[1]/btn[14]). "
                    + (f"Komunikat SAP: {message}" if message else "SAP nie zwrocil komunikatu."),
                    explicit=False,
                )

            self.current_stage = "eksport do schowka"
            self._clipboard_clear()
            export_button.press()
            self._wait(self.timeout_clipboard)
            self._close_popup()
            text = self._clipboard_read(self.timeout_clipboard)
            if not has_export_header(text):
                saved = self._save_bad_export(text, date_from, date_to)
                raise SapError(
                    "Eksport SAP nie zawiera oczekiwanego naglowka Material/Total. "
                    f"Poczatek schowka: [{self._preview(text)}]"
                    + (f" Pelna tresc: {saved}" if saved else "")
                )
            requested = (date_from, date_to)
            if self._last_export is not None and text == self._last_export and requested != self._last_range:
                raise SapError(
                    "Schowek zawiera ten sam eksport co poprzednio - SAP nie odswiezyl danych "
                    f"dla zakresu {date_from} - {date_to}."
                )
            self._last_export = text
            self._last_range = requested
            return text
        except SapNoDataError:
            raise
        except SapError:
            raise
        except Exception as exc:
            try:
                transaction = getattr(session.Info, "Transaction", "unknown")
            except Exception:
                transaction = "unknown"
            status = self._status_text()
            # Sesja mogla zostac zamknieta - przy nastepnym dniu polacz od nowa.
            self.session = None
            suffix = f" Status SAP: {status}" if status else ""
            raise SapError(
                f"Blad SAP na etapie '{self.current_stage}', transakcja '{transaction}': {exc}.{suffix}"
            ) from exc
''',
    "src/erfel/service.py": r'''import logging
from datetime import date, timedelta
from .repository import Repository, plan_days
from .parser import parse_erfel_export, records_for_day
from .aggregator import build_periods
from .excel_report import build_excel
from .models import DailyRecord
from .sap import SapErfelClient, SapNoDataError

# v0.1.6:
# - blad pierwszego dnia nie przerywa juz calej aktualizacji (wczesniej jeden
#   problematyczny dzien, np. 16.11, blokowal pobranie wszystkich kolejnych dni),
# - po bledzie technicznym nastepuje ponowne polaczenie z SAP,
# - "Aktualizuj caly raport" moze pobrac caly zakres jednym eksportem,
# - otwarty plik Excel nie powoduje utraty informacji o pobranych danych.

MAX_CONSECUTIVE_ERRORS = 3
HEADER_ERRORS = ("Nie znaleziono naglowka", "Nie znaleziono nagłówka")


def _is_header_error(exc):
    return any(fragment in str(exc) for fragment in HEADER_ERRORS)


class AppService:
    def __init__(self, config, progress=lambda *args: None):
        self.config = config
        self.progress = progress
        self.repo = Repository(config.database_path)
        self.log_path = self._configure_logging()
        self.logger = logging.getLogger("erfel")
        self.suspicious_days = []

    def _configure_logging(self):
        log_dir = self.config.base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"erfel_{date.today():%Y%m%d}.log"
        logger = logging.getLogger("erfel")
        logger.setLevel(logging.INFO)
        current = [
            h for h in logger.handlers
            if isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == str(log_path.resolve())
        ]
        if not current:
            # Nowy plik logu dla nowego dnia (aplikacja moze byc otwarta kilka dni).
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()
            handler = logging.FileHandler(log_path, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
            logger.addHandler(handler)
        return log_path

    def _refresh_no_data_days(self):
        try:
            return int(self.config.raw.get("update", {}).get("refresh_no_data_days", 31))
        except (AttributeError, TypeError, ValueError):
            return 31

    def _zero_records(self, day):
        return [
            DailyRecord(day, material, variant, 0, 0, 0.0, "NO_DATA")
            for material, variant in self.config.materials.items()
        ]

    def _save_diagnostic(self, day, text, name=None):
        folder = self.config.base_dir / "diagnostics"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name or f"clipboard_{day:%Y-%m-%d}.txt")
        path.write_text(text, encoding="utf-8")
        return path

    def _parse(self, text):
        return parse_erfel_export(
            text, self.config.work_center, self.config.materials, self.config.defect_code
        )

    def _log_export_warnings(self, export, days):
        days = set(days)
        foreign = sorted(day for day in export.days if day not in days)
        if foreign:
            self.logger.warning(
                "EXPORT contains rows for other days (ignored) | days=%s",
                ", ".join(str(day) for day in foreign[:10]),
            )
        for day in sorted(days):
            if export.rows_per_day.get(day) and not export.matched_rows_per_day.get(day):
                self.logger.warning(
                    "EXPORT day=%s has %s rows for %s, but none for configured materials %s. "
                    "Found materials: %s",
                    day,
                    export.rows_per_day[day],
                    self.config.work_center,
                    ", ".join(self.config.materials),
                    ", ".join(sorted(export.other_materials.get(day, ()))) or "-",
                )
        if not export.has_defect_column:
            self.logger.info(
                "EXPORT has no column %s - defects counted as 0", self.config.defect_code
            )

    def _no_data(self, day, exc, label):
        if not getattr(exc, "explicit", True) and day.weekday() < 5:
            self.suspicious_days.append(day)
            self.logger.warning("%s suspicious no data (weekday) | day=%s | %s", label, day, exc)
        else:
            self.logger.info("%s no data | day=%s | %s", label, day, exc)
        return self._zero_records(day)

    def _fetch_day_records(self, client, day, label="DAY"):
        """Zwraca (rekordy, czy_brak_danych, sciezka_diagnostyczna)."""
        try:
            text = client.fetch_day(day)
        except SapNoDataError as exc:
            return self._no_data(day, exc, label), True, None
        diagnostic = self._save_diagnostic(day, text)
        try:
            export = self._parse(text)
        except ValueError as exc:
            if not _is_header_error(exc):
                raise
            self.logger.info(
                "%s no table header - saved zero records | day=%s | diagnostic=%s",
                label, day, diagnostic,
            )
            return self._zero_records(day), True, diagnostic
        self._log_export_warnings(export, [day])
        records = records_for_day(export, day, self.config.materials)
        no_data = all(record.status == "NO_DATA" for record in records)
        return records, no_data, diagnostic

    def test_single_day(self, day=None):
        day = day or (date.today() - timedelta(days=1))
        self.logger.info("TEST start | day=%s", day)
        client = SapErfelClient(self.config)
        client.connect()
        records, _, diagnostic = self._fetch_day_records(client, day, "TEST")
        self.repo.upsert_records(records)
        self.logger.info("TEST success | day=%s | records=%s", day, len(records))
        return records, diagnostic

    def _fetch_range(self, client, days):
        """Pobiera caly zakres jednym eksportem.

        Zwraca (successes, no_data_count, dni_do_pobrania_dzien_po_dniu).
        """
        first, last = days[0], days[-1]
        self.progress(0, len(days), first, f"Pobieranie zakresu {first} - {last}")
        try:
            text = client.fetch_range(first, last)
        except SapNoDataError as exc:
            if not getattr(exc, "explicit", True):
                self.logger.warning(
                    "RANGE no export button without SAP message - fallback to daily fetch | %s", exc
                )
                return 0, 0, list(days)
            for day in days:
                self.repo.upsert_records(self._zero_records(day))
            self.logger.info("RANGE no data | from=%s | to=%s | %s", first, last, exc)
            return len(days), len(days), []
        except Exception:
            # Eksport calego zakresu moze zawiesc mimo ze pojedyncze dni sa
            # dostepne w SAP. Zamiast konczyc bez zapisu, ponawiamy zakres
            # dzien po dniu, korzystajac z istniejacej i sprawdzonej sciezki.
            self.logger.exception(
                "RANGE failed - fallback to daily fetch | from=%s | to=%s", first, last
            )
            return 0, 0, list(days)

        self._save_diagnostic(first, text, f"clipboard_{first:%Y-%m-%d}_{last:%Y-%m-%d}.txt")
        try:
            export = self._parse(text)
        except ValueError:
            self.logger.exception("RANGE parse failed - fallback to daily fetch")
            return 0, 0, list(days)

        self._log_export_warnings(export, days)
        successes = 0
        no_data_count = 0
        for index, day in enumerate(days, 1):
            records = records_for_day(export, day, self.config.materials)
            self.repo.upsert_records(records)
            successes += 1
            if all(record.status == "NO_DATA" for record in records):
                no_data_count += 1
                self.progress(index, len(days), day, "Brak produkcji - zapisano 0")
            else:
                self.progress(index, len(days), day, "Zapisano")
        self.logger.info(
            "RANGE success | from=%s | to=%s | days=%s | no_data=%s",
            first, last, successes, no_data_count,
        )
        return successes, no_data_count, []

    def run(self, date_from=None, date_to=None, fetch_range_once=False, weeks_count=None):
        today = date.today()
        if date_from is not None or date_to is not None:
            if date_from is None or date_to is None:
                raise ValueError("Podaj obie daty zakresu.")
            if date_from > date_to:
                raise ValueError("Data od nie może być późniejsza niż data do.")
            yesterday = today - timedelta(days=1)
            if date_to > yesterday:
                raise ValueError("Zakres może kończyć się najpóźniej wczoraj.")
            days = []
            current_day = date_from
            while current_day <= date_to:
                days.append(current_day)
                current_day += timedelta(days=1)
        else:
            days = plan_days(
                self.repo, today, self.config.refresh_last_days, self._refresh_no_data_days()
            )
        days = sorted(days)
        self.suspicious_days = []
        self.logger.info(
            "UPDATE start | planned_days=%s | range_mode=%s | first=%s | last=%s",
            len(days), fetch_range_once, days[0] if days else "-", days[-1] if days else "-",
        )
        errors = []
        successes = 0
        no_data_count = 0

        if days:
            client = SapErfelClient(self.config)
            client.connect()
            pending = days
            if fetch_range_once and len(days) > 1:
                successes, no_data_count, pending = self._fetch_range(client, days)

            consecutive_errors = 0
            for index, day in enumerate(pending, 1):
                self.progress(index, len(pending), day, "Pobieranie")
                try:
                    records, no_data, _ = self._fetch_day_records(client, day)
                    self.repo.upsert_records(records)
                except Exception as exc:
                    message = str(exc)
                    errors.append((day, message))
                    consecutive_errors += 1
                    self.logger.exception("DAY error | day=%s | %s", day, message)
                    self.progress(index, len(pending), day, f"Blad: {message}")
                    # Wymus ponowne polaczenie z SAP przy nastepnym dniu.
                    client.session = None
                    if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                        if successes == 0:
                            raise RuntimeError(
                                f"Nie pobrano zadnych dni ({consecutive_errors} kolejne bledy). "
                                f"Pierwszy blad techniczny ({errors[0][0]}): {errors[0][1]}. "
                                f"Log: {self.log_path}"
                            ) from exc
                        remaining = pending[index:]
                        if remaining:
                            errors.append((
                                remaining[0],
                                f"Przerwano po {consecutive_errors} kolejnych bledach. "
                                f"Nie pobrano {len(remaining)} dni ({remaining[0]} - {remaining[-1]}).",
                            ))
                        self.logger.error(
                            "UPDATE stopped after %s consecutive errors", consecutive_errors
                        )
                        break
                    continue
                consecutive_errors = 0
                successes += 1
                if no_data:
                    no_data_count += 1
                    self.progress(index, len(pending), day, "Brak produkcji - zapisano 0")
                self.logger.info("DAY success | day=%s | records=%s", day, len(records))

        records = self.repo.all_records(today.year)
        if not records:
            raise RuntimeError(
                f"Baza nie zawiera danych. Excel nie zostal utworzony. Log: {self.log_path}"
            )
        if self.suspicious_days:
            errors.append((
                self.suspicious_days[0],
                "Dni robocze zapisane jako 0 bez komunikatu SAP (zostana pobrane ponownie "
                "przy nastepnej aktualizacji): "
                + ", ".join(str(day) for day in self.suspicious_days[:10]),
            ))
        path = self._build_report(records, weeks_count)
        self.logger.info(
            "UPDATE finish | successes=%s | no_data=%s | errors=%s | last_production_day=%s | excel=%s",
            successes, no_data_count, len(errors),
            self.repo.last_production_day(today.year), path,
        )
        return path, errors, no_data_count

    def _build_report(self, records, weeks_count=None):
        periods = build_periods(
            records, date.today(), self.config.min_weeks, weeks_count or self.config.max_weeks
        )
        try:
            return build_excel(
                self.config.excel_path, records, periods, self.config, self.config.base_dir / "backups"
            )
        except PermissionError as exc:
            raise RuntimeError(
                "Dane zostaly zapisane w bazie, ale nie mozna zapisac pliku Excel "
                f"{self.config.excel_path} - prawdopodobnie jest otwarty. Zamknij Excel "
                f"i kliknij 'Przebuduj Excel'. Szczegoly: {exc}"
            ) from exc

    def rebuild_excel(self, weeks_count=None):
        records = self.repo.all_records(date.today().year)
        if not records:
            raise RuntimeError("Baza danych jest pusta. Najpierw wykonaj test SAP lub aktualizacje.")
        return self._build_report(records, weeks_count)
''',
    "src/erfel/ui.py": r'''import os
import threading
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import ttk, messagebox
from .config import load_config
from .service import AppService

APP_VERSION = "0.1.6.1"


def _summary(prefix, result):
    path, errors, no_data = result
    text = (f"{prefix} Dni bez produkcji: {no_data}. "
            f"Bledy techniczne: {len(errors)}. Raport: {path}")
    if errors:
        text += " | " + "; ".join(f"{day}: {message}" for day, message in errors[:3])
    return text


def run_app():
    root = tk.Tk()
    root.title(f"ERFEL 134045 Reporter v{APP_VERSION}")
    root.geometry("820x500")
    try:
        config = load_config("config.json")
    except Exception as exc:
        messagebox.showerror("Konfiguracja", str(exc))
        return
    status = tk.StringVar(value="Najpierw wykonaj test SAP dla wczorajszego dnia.")
    detail = tk.StringVar(value=f"Raport: {config.excel_path}")
    progress = ttk.Progressbar(root, mode="determinate", length=740)
    ttk.Label(root, text="ERFEL 134045", font=("Segoe UI", 18, "bold")).pack(pady=(20, 5))
    ttk.Label(root, text="PH419005 (GAS) | PH418005 (PHEV) | Work Center 05BE1146").pack()
    ttk.Label(root, textvariable=status, wraplength=760).pack(pady=20)
    progress.pack()
    ttk.Label(root, textvariable=detail, wraplength=760).pack(pady=10)

    range_frame = ttk.LabelFrame(root, text="Ręczny zakres dat")
    range_frame.pack(pady=(8, 4))
    default_to = date.today() - timedelta(days=1)
    default_from = max(date(date.today().year, 1, 1), default_to - timedelta(days=6))
    date_from_var = tk.StringVar(value=default_from.strftime("%Y-%m-%d"))
    date_to_var = tk.StringVar(value=default_to.strftime("%Y-%m-%d"))
    ttk.Label(range_frame, text="Data od (RRRR-MM-DD):").grid(row=0, column=0, padx=5, pady=6)
    ttk.Entry(range_frame, textvariable=date_from_var, width=12).grid(row=0, column=1, padx=5, pady=6)
    ttk.Label(range_frame, text="Data do:").grid(row=0, column=2, padx=5, pady=6)
    ttk.Entry(range_frame, textvariable=date_to_var, width=12).grid(row=0, column=3, padx=5, pady=6)
    fast_range_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(
        range_frame,
        text="Pobierz cały zakres jednorazowo (szybciej, przy błędzie automatycznie dzień po dniu)",
        variable=fast_range_var,
    ).grid(row=1, column=0, columnspan=4, padx=5, pady=(0, 6), sticky="w")
    weeks_var = tk.IntVar(value=config.max_weeks)
    ttk.Label(range_frame, text="Ostatnie pełne tygodnie na wykresie:").grid(
        row=2, column=0, columnspan=2, padx=5, pady=(0, 6), sticky="w"
    )
    ttk.Spinbox(
        range_frame, from_=1, to=52, textvariable=weeks_var, width=5
    ).grid(row=2, column=2, padx=5, pady=(0, 6), sticky="w")

    frame = ttk.Frame(root)
    frame.pack(pady=10)
    buttons = []

    def weeks_value():
        try:
            return max(1, min(52, int(weeks_var.get())))
        except (tk.TclError, TypeError, ValueError):
            return config.max_weeks

    def set_buttons(state):
        for button in buttons:
            button.config(state=state)

    def update_progress(index, total, day, message):
        root.after(0, lambda: (
            progress.configure(maximum=max(total, 1), value=index),
            status.set(f"{day}: {message} ({index}/{total})")
        ))

    def run_background(action, success_message):
        set_buttons("disabled")

        def worker():
            try:
                result = action()
                root.after(0, lambda: status.set(success_message(result)))
                if isinstance(result, tuple) and len(result) == 3 and result[1]:
                    root.after(0, lambda: messagebox.showwarning(
                        "Uwaga", success_message(result)
                    ))
            except Exception as exc:
                root.after(0, lambda e=str(exc): messagebox.showerror("Blad", e))
                root.after(0, lambda e=str(exc): status.set("Operacja przerwana: " + e))
            finally:
                root.after(0, lambda: set_buttons("normal"))

        threading.Thread(target=worker, daemon=True).start()

    def test_sap():
        yesterday = date.today() - timedelta(days=1)
        run_background(
            lambda: AppService(config, update_progress).test_single_day(yesterday),
            lambda result: (
                f"Test SAP zakonczony. Zapisano {len(result[0])} rekordy. "
                + (f"Surowy eksport: {result[1]}" if result[1] else "Brak produkcji - zapisano zera.")
            ),
        )

    def update_all():
        weeks = weeks_value()
        fast = fast_range_var.get()
        run_background(
            lambda: AppService(config, update_progress).run(
                fetch_range_once=fast, weeks_count=weeks
            ),
            lambda result: _summary("Aktualizacja zakonczona.", result),
        )

    def update_range():
        try:
            date_from = datetime.strptime(date_from_var.get().strip(), "%Y-%m-%d").date()
            date_to = datetime.strptime(date_to_var.get().strip(), "%Y-%m-%d").date()
        except ValueError:
            messagebox.showerror("Zakres dat", "Wpisz daty w formacie RRRR-MM-DD, np. 2026-08-03.")
            return
        weeks = weeks_value()
        fast = fast_range_var.get()
        run_background(
            lambda: AppService(config, update_progress).run(
                date_from, date_to, fetch_range_once=fast, weeks_count=weeks,
            ),
            lambda result: _summary(f"Zakres {date_from} - {date_to} zakonczony.", result),
        )

    def open_report():
        if config.excel_path.exists():
            os.startfile(config.excel_path)
        else:
            messagebox.showwarning("Raport", "Plik raportu jeszcze nie istnieje.")

    def rebuild():
        try:
            path = AppService(config).rebuild_excel(weeks_count=weeks_value())
            status.set(f"Raport przebudowany: {path}")
        except Exception as exc:
            messagebox.showerror("Blad", str(exc))

    test_button = ttk.Button(frame, text="1. Test SAP za wczoraj", command=test_sap)
    update_button = ttk.Button(frame, text="2. Aktualizuj caly raport", command=update_all)
    range_button = ttk.Button(frame, text="Aktualizuj wybrany zakres", command=update_range)
    rebuild_button = ttk.Button(frame, text="Przebuduj Excel", command=rebuild)
    open_button = ttk.Button(frame, text="Otworz raport", command=open_report)
    close_button = ttk.Button(frame, text="Zamknij", command=root.destroy)
    buttons.extend([test_button, update_button, range_button, rebuild_button, open_button])
    for column, button in enumerate([test_button, update_button, range_button,
                                     rebuild_button, open_button, close_button]):
        button.grid(row=0, column=column, padx=4)
    ttk.Label(
        root,
        text=(
            "Wersja diagnostyczna nie tworzy pustego Excela. Gdy SAP zwroci blad, "
            "program wyswietli etap i zapisze log w folderze logs na Pulpicie."
        ),
        wraplength=760,
        foreground="#555555",
    ).pack(pady=15)
    root.mainloop()
''',
    "tests/test_parser.py": r'''from datetime import date
from pathlib import Path
from src.erfel.parser import parse_erfel_clipboard, parse_erfel_export, records_for_day, _to_int

MATERIALS = {"PH419005": "GAS", "PH418005": "PHEV"}
HEADER = "Date in Format YYYYMMDD\tWork Ctr\tShft\tMaterial\tTotal\t134045\n"


def test_sample():
    text = Path("tests/fixtures/ERFEL_dane_2026-08-03.txt").read_text(encoding="utf-8")
    rec = parse_erfel_clipboard(text, date(2026, 8, 3), "05BE1146", MATERIALS, "134045")
    by = {r.variant: r for r in rec}
    assert (by["PHEV"].production, by["PHEV"].defects) == (205, 0)
    assert (by["GAS"].production, by["GAS"].defects) == (185, 10)


def test_no_data_returns_zero_records():
    rec = parse_erfel_clipboard(HEADER, date(2026, 8, 3), "05BE1146", MATERIALS, "134045")
    assert all(r.production == 0 and r.defects == 0 and r.rate == 0 and r.status == "NO_DATA" for r in rec)


def test_rows_from_other_days_are_ignored_not_fatal():
    text = HEADER + "16.11.2026\t05BE1146\t3\tPH419005\t50\t1\n17.11.2026\t05BE1146\t1\tPH419005\t100\t2\n"
    rec = parse_erfel_clipboard(text, date(2026, 11, 17), "05BE1146", MATERIALS, "134045")
    gas = [r for r in rec if r.variant == "GAS"][0]
    assert (gas.production, gas.defects, gas.status) == (100, 2, "SUCCESS")


def test_range_export_split_by_day():
    text = HEADER + (
        "16.11.2026\t05BE1146\t1\tPH419005\t100\t1\n"
        "16.11.2026\t05BE1146\t1\tPH418005\t80\t0\n"
        "18.11.2026\t05BE1146\t2\tPH419005\t1.234\t3\n"
    )
    export = parse_erfel_export(text, "05BE1146", MATERIALS, "134045")
    d16 = {r.variant: r.production for r in records_for_day(export, date(2026, 11, 16), MATERIALS)}
    d17 = records_for_day(export, date(2026, 11, 17), MATERIALS)
    d18 = {r.variant: r.production for r in records_for_day(export, date(2026, 11, 18), MATERIALS)}
    assert d16 == {"GAS": 100, "PHEV": 80}
    assert all(r.status == "NO_DATA" for r in d17)
    assert d18["GAS"] == 1234


def test_unknown_material_reported():
    text = HEADER + "16.11.2026\t05BE1146\t1\tPH419006\t100\t1\n"
    export = parse_erfel_export(text, "05BE1146", MATERIALS, "134045")
    assert export.rows_per_day[date(2026, 11, 16)] == 1
    assert export.other_materials[date(2026, 11, 16)] == {"PH419006"}


def test_invisible_chars_and_numbers():
    text = "Date​\tWork Ctr​\tMaterial​\tTotal​\n16.11.2026​\t05BE1146\tPH419005\t12 \n"
    rec = parse_erfel_clipboard(text, date(2026, 11, 16), "05BE1146", MATERIALS, "134045")
    assert [r.production for r in rec if r.variant == "GAS"] == [12]
    assert _to_int("5-") == -5 and _to_int("1,234") == 1234 and _to_int("") == 0


def test_polish_headers():
    from src.erfel.parser import has_export_header
    text = ("Data\tGniazdo robocze\tZmiana\tMateriał\tSuma\t134045\n"
            "16.11.2026\t05BE1146\t1\tPH419005\t120\t2\n")
    assert has_export_header(text)
    rec = parse_erfel_clipboard(text, date(2026, 11, 16), "05BE1146", MATERIALS, "134045")
    assert [(r.production, r.defects) for r in rec if r.variant == "GAS"] == [(120, 2)]


def test_alv_pipe_list_format():
    text = ("--------------------------------------------\n"
            "| Date       | Work Ctr | Material | Total | 134045 |\n"
            "--------------------------------------------\n"
            "| 16.11.2026 | 05BE1146 | PH418005 |    90 |      1 |\n")
    rec = parse_erfel_clipboard(text, date(2026, 11, 16), "05BE1146", MATERIALS, "134045")
    assert [(r.production, r.defects) for r in rec if r.variant == "PHEV"] == [(90, 1)]


def test_garbage_has_no_header():
    from src.erfel.parser import has_export_header
    assert not has_export_header("C:\\Users\\x\\export.XLSX")
''',
    "tests/test_sap_connection_source.py": r'''from pathlib import Path


def test_connection_source_v016():
    source = Path("src/erfel/sap.py").read_text(encoding="utf-8")
    assert "GetObject(Class=class_name)" in source
    assert "pythoncom.CoInitialize()" in source
    assert 'GetObject(moniker_name)' in source
''',
    "tests/test_update_flow.py": r'''from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.erfel import service as service_module
from src.erfel.models import DailyRecord
from src.erfel.repository import Repository, plan_days
from src.erfel.sap import SapError, SapNoDataError

MATERIALS = {"PH419005": "GAS", "PH418005": "PHEV"}
HEADER = "Date in Format YYYYMMDD\tWork Ctr\tMaterial\tTotal\t134045\n"


def make_config(tmp_path):
    return SimpleNamespace(
        raw={"update": {"refresh_no_data_days": 31}}, transaction="YQERF02", plant="7031",
        work_center="05BE1146", materials=MATERIALS, defect_code="134045",
        refresh_last_days=7, min_weeks=10, max_weeks=15, base_dir=tmp_path,
        database_path=tmp_path / "db.sqlite", excel_path=tmp_path / "out.xlsx",
    )


def day_text(day, prod=100):
    return HEADER + f"{day:%d.%m.%Y}\t05BE1146\tPH419005\t{prod}\t1\n"


class FakeClient:
    behaviour = {}
    range_result = None
    calls = []

    def __init__(self, config):
        self.session = object()

    def connect(self):
        self.session = object()

    def fetch_day(self, day):
        FakeClient.calls.append(day)
        result = FakeClient.behaviour.get(day, "ok")
        if isinstance(result, Exception):
            raise result
        return day_text(day)

    def fetch_range(self, first, last):
        FakeClient.calls.append((first, last))
        if isinstance(FakeClient.range_result, Exception):
            raise FakeClient.range_result
        return FakeClient.range_result


@pytest.fixture
def svc(tmp_path, monkeypatch):
    FakeClient.behaviour = {}
    FakeClient.range_result = None
    FakeClient.calls = []
    monkeypatch.setattr(service_module, "SapErfelClient", FakeClient)
    return service_module.AppService(make_config(tmp_path))


def test_first_day_error_does_not_block_following_days(svc):
    d1, d2, d3 = date(2026, 11, 16), date(2026, 11, 17), date(2026, 11, 18)
    FakeClient.behaviour = {d1: SapError("blad 16.11")}
    path, errors, no_data = svc.run(d1, d3)
    assert [e[0] for e in errors] == [d1]
    stored = {r.day for r in svc.repo.all_records(2026) if r.production}
    assert stored == {d2, d3}


def test_three_errors_at_start_abort(svc):
    days = [date(2026, 11, 16) + timedelta(days=i) for i in range(5)]
    FakeClient.behaviour = {d: SapError("x") for d in days}
    with pytest.raises(RuntimeError):
        svc.run(days[0], days[-1])


def test_range_mode_splits_days(svc):
    d1, d3 = date(2026, 11, 16), date(2026, 11, 18)
    FakeClient.range_result = HEADER + day_text(d1)[len(HEADER):] + day_text(d3, 50)[len(HEADER):]
    path, errors, no_data = svc.run(d1, d3, fetch_range_once=True)
    assert errors == [] and no_data == 1
    assert FakeClient.calls == [(d1, d3)]


def test_range_failure_falls_back_to_daily(svc):
    d1, d3 = date(2026, 11, 16), date(2026, 11, 18)
    FakeClient.range_result = SapError("range broken")
    path, errors, no_data = svc.run(d1, d3, fetch_range_once=True)
    assert errors == [] and FakeClient.calls[1:] == [d1, d1 + timedelta(days=1), d3]


def test_implicit_no_data_on_weekday_is_flagged(svc):
    d1 = date(2026, 11, 16)
    FakeClient.behaviour = {d1: SapNoDataError("brak przycisku", explicit=False)}
    path, errors, no_data = svc.run(d1, d1)
    assert no_data == 1 and errors and "Dni robocze" in errors[0][1]


def test_plan_days_refetches_zero_days(tmp_path):
    repo = Repository(tmp_path / "db.sqlite")
    today = date(2026, 11, 30)
    for i in range(1, 30):
        day = date(2026, 11, i)
        status = "NO_DATA" if day >= date(2026, 11, 16) else "SUCCESS"
        prod = 0 if status == "NO_DATA" else 10
        repo.upsert_records([DailyRecord(day, m, v, prod, 0, 0.0, status) for m, v in MATERIALS.items()])
    for i in range(1, 11):
        for d in range(1, 32):
            try:
                day = date(2026, i, d)
            except ValueError:
                continue
            repo.upsert_records([DailyRecord(day, m, v, 10, 0, 0.0, "SUCCESS") for m, v in MATERIALS.items()])
    old = plan_days(repo, today, 7, 0)
    new = plan_days(repo, today, 7, 31)
    assert old[0] == date(2026, 11, 23)
    assert new[0] == date(2026, 11, 16) and new[-1] == date(2026, 11, 29)
''',
    "tests/test_sap_fetch.py": r'''from datetime import date
from types import SimpleNamespace

import pytest

from src.erfel import sap as sap_module
from src.erfel.sap import SapErfelClient, SapError, SapNoDataError


class Element(SimpleNamespace):
    def press(self):
        if getattr(self, "on_press", None):
            self.on_press()
    def select(self): pass
    def sendVKey(self, key): pass


class Session:
    def __init__(self, missing=(), status="", status_type="", missing_after_execute=()):
        self.missing = set(missing)
        self.after = set(missing_after_execute)
        self.executes = 0
        self.Busy = False
        self.Children = SimpleNamespace(Count=1)
        self.Info = SimpleNamespace(Transaction="YQERF02")
        self.status = Element(text=status, messageType=status_type)

    def findById(self, element_id):
        if element_id in self.missing:
            raise RuntimeError("control not found")
        if element_id == "wnd[0]/sbar":
            return self.status
        if element_id == "wnd[0]/tbar[1]/btn[8]":
            return Element(on_press=self._execute)
        return Element(text="", selected=False)

    def _execute(self):
        self.executes += 1
        if self.executes == 2:
            self.missing |= self.after


def client(session):
    config = SimpleNamespace(raw={"sap": {"timeouts": {"report": 5}}}, transaction="YQERF02",
                             plant="7031", work_center="05BE1146")
    c = SapErfelClient(config)
    c.session = session
    return c


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SapErfelClient, "_find_export_button",
                        lambda self, timeout=0: self._find(sap_module.EXPORT_BUTTON))


def test_no_button_on_selection_screen_is_no_data():
    s = Session(missing={sap_module.EXPORT_BUTTON})
    with pytest.raises(SapNoDataError) as info:
        client(s).fetch_day(date(2026, 11, 17))
    assert info.value.explicit


def test_no_button_weekday_result_screen_is_suspicious():
    s = Session(missing={sap_module.EXPORT_BUTTON},
                missing_after_execute={sap_module.SELECTION_FIELD})
    with pytest.raises(SapNoDataError) as info:
        client(s).fetch_day(date(2026, 11, 17))
    assert not info.value.explicit


def test_sap_error_message_is_technical_error():
    s = Session(missing={sap_module.EXPORT_BUTTON}, status="Brak uprawnien", status_type="E")
    with pytest.raises(SapError) as info:
        client(s).fetch_day(date(2026, 11, 17))
    assert not isinstance(info.value, SapNoDataError)


def test_no_data_message():
    s = Session(status="Brak danych dla podanych kryteriów", status_type="S")
    with pytest.raises(SapNoDataError):
        client(s).fetch_day(date(2026, 11, 22))


def test_preview_shows_clipboard_start():
    p = SapErfelClient._preview("Datum\tMat\n\n1\t2\n")
    assert p == "Datum | Mat / 1 | 2"
''',
}

REQUIRED_EXISTING = [
    "src/erfel/models.py",
    "src/erfel/aggregator.py",
    "src/erfel/excel_report.py",
    "src/erfel/config.py",
    "src/erfel/sap.py",
    "src/erfel/service.py",
    "src/erfel/ui.py",
    "config.json",
]

CONFIG_NAMES = ["work_center", "materials", "defect_code", "refresh_last_days", "min_weeks",
                "max_weeks", "base_dir", "database_path", "excel_path", "transaction", "plant"]

SELF_TEST = r"""
import sys
from datetime import date
from src.erfel.parser import parse_erfel_export, records_for_day
from src.erfel.repository import plan_days
from src.erfel.sap import SapErfelClient, SapNoDataError
m = {"PH419005": "GAS", "PH418005": "PHEV"}
t = ("Date in Format YYYYMMDD\tWork Ctr\tMaterial\tTotal\t134045\n"
     "16.11.2026\t05BE1146\tPH419005\t1.234\t3\n"
     "17.11.2026\t05BE1146\tPH418005\t90\t0\n")
e = parse_erfel_export(t, "05BE1146", m, "134045")
r = {x.variant: (x.production, x.defects) for x in records_for_day(e, date(2026, 11, 16), m)}
assert r == {"GAS": (1234, 3), "PHEV": (0, 0)}, r
assert SapNoDataError("x", explicit=False).explicit is False
print("SELFTEST OK")
"""

IMPORT_TEST = "import src.erfel.service, src.erfel.ui; print('IMPORT OK')"


def abort(message):
    print(f"ANULOWANO: {message}. Nic nie zmieniono.")
    raise SystemExit(1)


def run_python(code):
    return subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                          capture_output=True, text=True)


def main():
    for rel in REQUIRED_EXISTING:
        if not (ROOT / rel).is_file():
            abort(f"brak pliku {rel} - uruchom patch z katalogu glownego projektu")

    sap_now = (ROOT / "src/erfel/sap.py").read_text(encoding="utf-8")
    ui_now = (ROOT / "src/erfel/ui.py").read_text(encoding="utf-8")
    if MARKER in sap_now and 'APP_VERSION = "0.1.6.1"' in ui_now:
        print("OK: patch v0.1.6.1 jest juz zastosowany. Nie wykonano zmian.")
        raise SystemExit(0)

    # Kontrola zgodnosci plikow, ktorych patch nie zmienia.
    models = (ROOT / "src/erfel/models.py").read_text(encoding="utf-8")
    tree = ast.parse(models)
    daily = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "DailyRecord"), None)
    if daily is None:
        abort("brak klasy DailyRecord w models.py")
    fields = [n.target.id for n in daily.body if isinstance(n, ast.AnnAssign)]
    if fields[:7] != ["day", "material", "variant", "production", "defects", "rate", "status"]:
        abort(f"nieoczekiwane pola DailyRecord: {fields}")
    config_src = (ROOT / "src/erfel/config.py").read_text(encoding="utf-8")
    missing = [name for name in CONFIG_NAMES if f"def {name}" not in config_src]
    if missing or "raw" not in config_src:
        abort(f"config.py nie ma wymaganych pol: {missing}")
    if "def build_excel" not in (ROOT / "src/erfel/excel_report.py").read_text(encoding="utf-8"):
        abort("brak build_excel w excel_report.py")
    if "def build_periods" not in (ROOT / "src/erfel/aggregator.py").read_text(encoding="utf-8"):
        abort("brak build_periods w aggregator.py")

    # Kontrola skladni nowych plikow przed jakakolwiek zmiana.
    with tempfile.TemporaryDirectory() as tmp:
        for rel, content in FILES.items():
            if rel.endswith(".py"):
                ast.parse(content, filename=rel)
                staged = Path(tmp) / rel.replace("/", "_")
                staged.write_text(content, encoding="utf-8")
                py_compile.compile(str(staged), doraise=True)

    backup = ROOT / ("backup_patch_v0.1.6.1_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    created = []
    for rel in FILES:
        source = ROOT / rel
        if source.exists():
            target = backup / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        else:
            created.append(source)

    def rollback(reason):
        for rel in FILES:
            saved = backup / rel
            if saved.exists():
                shutil.copy2(saved, ROOT / rel)
        for path in created:
            if path.exists():
                path.unlink()
        print(f"BLAD: {reason}")
        print("Przywrocono pliki z kopii zapasowej. Projekt jest w stanie sprzed patcha.")
        raise SystemExit(2)

    try:
        for rel, content in FILES.items():
            path = ROOT / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            if rel.endswith(".py"):
                py_compile.compile(str(path), doraise=True)
    except Exception as exc:
        rollback(f"zapis plikow nie powiodl sie: {exc}")

    result = run_python(SELF_TEST)
    if result.returncode != 0 or "SELFTEST OK" not in result.stdout:
        rollback("test parsera/polaczenia nie powiodl sie:\n" + result.stdout + result.stderr)

    result = run_python(IMPORT_TEST)
    if result.returncode != 0:
        third_party = any(name in result.stderr for name in ("openpyxl", "tkinter", "_tkinter"))
        if "ModuleNotFoundError" in result.stderr and third_party:
            print("UWAGA: test importu pominiety - ten Python nie ma openpyxl/tkinter.")
            print("       Uruchom patch przez .venv\\Scripts\\python.exe, aby sprawdzic pelny import.")
        else:
            rollback("import service/ui nie powiodl sie:\n" + result.stderr)

    print("OK: zastosowano patch ErFEL_ATOC v0.1.6.1.")
    print(f"Kopia zapasowa: {backup}")
    print("")
    print("CO DALEJ:")
    print(" 1. Uruchom aplikacje (python main.py), upewnij sie, ze SAP jest zalogowany.")
    print(" 2. Kliknij '1. Test SAP za wczoraj' - sprawdza polaczenie.")
    print(" 3. Kliknij '2. Aktualizuj caly raport' - dni zapisane jako zera od 16.11")
    print("    zostana pobrane ponownie automatycznie (ostatnie 31 dni).")
    print("    Alternatywnie: zakres 2026-11-16 .. wczoraj i 'Aktualizuj wybrany zakres'.")
    print(" 4. Jesli nadal brak danych - wyslij plik logs\\erfel_RRRRMMDD.log oraz")
    print("    diagnostics\\clipboard_2026-11-16.txt (szczegoly: jakie materialy/dni sa w eksporcie).")
    try:
        import pytest  # noqa: F401
        tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=str(ROOT),
                               capture_output=True, text=True)
        last = (tests.stdout.strip().splitlines() or ["?"])[-1]
        print(f"Testy: {last}")
    except ImportError:
        pass


if __name__ == "__main__":
    main()
