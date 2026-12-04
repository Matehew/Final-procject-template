# Dobór narzędzi i parametrów skrawania (CNC)

Aplikacja Django, która na podstawie **materiału**, **danych katalogowych narzędzi**
i **geometrii zadania** dobiera narzędzie i wylicza parametry: obroty S, posuw F,
ap/ae, liczbę przejść, moc, moment i szacowany czas skrawania.

Obsługiwane operacje:

| Operacja | Dane wejściowe |
|---|---|
| Rowek / wybranie (fasolka, kieszeń) | szerokość, długość, głębokość |
| Frezowanie gabarytu (konturu) | wysokość ścianki, naddatek promieniowy, długość konturu |
| Planowanie | szerokość, długość, naddatek |
| Wiercenie | średnica, głębokość, liczba otworów |

## Uruchomienie

```bash
pip install -r requirements.txt
cd django_template
cp env.example .env
python manage.py migrate
python manage.py load_demo_data          # przykładowe materiały, maszyny, narzędzia
python manage.py createsuperuser         # do edycji bazy w /admin
python manage.py runserver
```

Kalkulator: http://127.0.0.1:8000/ · edycja bazy: http://127.0.0.1:8000/admin/

## Jak to działa

1. Materiał należy do grupy ISO (P, M, K, N, S, H) i ma współczynniki
   `kc1.1`, `mc` (siła skrawania) oraz mnożnik prędkości.
2. Każde narzędzie ma dane skrawania od producenta dla par *grupa ISO × operacja*:
   zakres `vc`, `fz` (dla wierteł `fn`), maksymalne `ap` i `ae` jako krotność D.
3. Silnik (`machining/engine.py`) odrzuca narzędzia, które nie pasują
   (za duża średnica, za krótkie, nie skrawają przez środek, inna średnica wiertła),
   a dla pozostałych liczy:
   `n = vc·1000/(π·D)`, `vf = fz·z·n`, liczbę przejść z `ap max`, kompensację
   pocienienia wióra przy małym `ae`, `kc = kc1.1·hm^-mc`, moc i moment.
4. Uwzględnia limity maszyny (obroty, posuw, moc) i sortuje wyniki wg czasu
   obróbki z karami za ryzyka (smukłość, ostrzeżenia).

## Dane producentów

Dane z `load_demo_data` są **orientacyjne** (typowe wartości podręcznikowe dla VHM),
producent nazywa się `DEMO`. Dane z katalogów własnych dostawców importuj z CSV:

```bash
python manage.py import_tools moj_katalog.csv
```

Wzór pliku: `django_template/machining/sample_data/tools_template.csv`
(jeden wiersz = narzędzie + dane dla jednej grupy ISO i operacji; separator `;` lub `,`).

## Testy

```bash
cd django_template && python manage.py test machining
```
