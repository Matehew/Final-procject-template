# ErFEL ATOC – patch v0.1.6 (brak danych po 15.11.2026)

## Instalacja
1. Skopiuj `patch_ErFEL_ATOC_v0.1.6.py` do katalogu `ErFel_ATOC_CLAR_WE` (obok `main.py`).
2. W tym katalogu uruchom: `.venv\Scripts\python.exe patch_ErFEL_ATOC_v0.1.6.py`
3. Patch robi kopię `backup_patch_v0.1.6_<data>`, sprawdza składnię i parser; przy błędzie sam przywraca pliki.

## Przyczyny problemu znalezione w kodzie v0.1.5.4.6
| # | Błąd | Skutek |
|---|------|--------|
| 1 | `service.run()`: błąd techniczny pierwszego dnia (`successes == 0`) przerywał całą aktualizację | jeden problematyczny dzień (16.11) blokował pobranie wszystkich kolejnych |
| 2 | `sap._fetch()`: brak przycisku eksportu był zawsze traktowany jako „brak produkcji” | dni zapisywane po cichu jako 0 (`NO_DATA`) |
| 3 | `repository.plan_days()`: odświeżane tylko ostatnie 7 dni | dni błędnie zapisane jako 0 nigdy nie były pobierane ponownie |
| 4 | `parser`: wiersz z innym dniem w eksporcie (np. zmiana nocna) = wyjątek | przerwanie pobierania dnia |
| 5 | szybki zakres: każdy brak przycisku eksportu = zera dla **całego** zakresu | cały zakres 16.11–… zapisany jako 0 |
| 6 | `connect()`: tylko ROT + `GetObject(Class=…)` | „Nieprawidłowy ciąg klasy” na części instalacji; brak ponownego łączenia po błędzie |
| 7 | test `test_sap_connection_source.py` niezgodny z kodem | test zawsze failował |

## Po instalacji
- **2. Aktualizuj cały raport** – dni zapisane jako 0 z ostatnich 31 dni zostaną pobrane ponownie (luka od 16.11 uzupełni się sama).
- Opcjonalnie w `config.json` → `"update": {"refresh_no_data_days": 31}` (domyślnie 31).
- Jeśli dalej brakuje danych: log `logs\erfel_RRRRMMDD.log` pokaże teraz m.in. ostrzeżenie, gdy w eksporcie są inne numery materiałów niż PH419005/PH418005 (np. zmiana numeru materiału lub Work Center od 16.11).

## v0.1.6.1 – błąd „Eksport SAP nie zawiera oczekiwanego naglowka Material/Total”
Zastępuje v0.1.6 (można instalować na v0.1.5.4.6 lub v0.1.6):
`.venv\Scripts\python.exe patch_ErFEL_ATOC_v0.1.6.1.py`
- nagłówki po polsku/niemiecku (Materiał, Suma, Razem, Gniazdo robocze, Gesamt…), lista ALV z `|`, separator `;`;
- jeśli eksport nadal nie pasuje, komunikat błędu pokazuje początek schowka, a cały tekst trafia do `diagnostics\bad_export_<od>_<do>.txt`.
