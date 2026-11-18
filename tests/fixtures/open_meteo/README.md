# Фикстуры источника Open-Meteo

`archive_sample.json` — выдержка ответа `archive-api.open-meteo.com/v1/archive`: состав колонок, имена
величин, единицы (`hourly_units`) и способ записи времени повторяют живой ответ на запрос источника
(проверено 2026-11-06), **значения вымышлены**. `forecast_sample.json` — ответ
`api.open-meteo.com/v1/forecast`: структура сверена с живым прогнозом 2026-11-10 — состав колонок,
единицы и запись времени те же, что у архива (параллельные колонки одинаковой длины плюс `time`);
**значения тоже вымышлены**.

Запрос источника — с `timezone=GMT` и `wind_speed_unit=ms`, поэтому `hourly.time` записан без зоны
(это UTC), ветер приходит в м/с, облачность и влажность — в процентах, осадки — в миллиметрах,
высота снега — в метрах. Колонки `snowfall` в фикстурах нет: источник её не запрашивает, потому что
это высота снега в сантиметрах, а не масса (масса снега считается из компонент осадков).

Фикстуры проверяют ровно то, что зависит от источника:

* `archive_sample.json` (8 часов, 2024-11-01): снег (`precipitation` без `rain`/`showers`), смешанные
  осадки (часть пришлась на `rain`), дожди (`rain` + `showers`), сухие часы, пропуск температуры и
  пропуск компонент осадков (`null` — это «не измерено», а не ноль).
* `forecast_sample.json` (8 часов, 2024-11-01): тёплый дождливый период без снега, состав колонок — как
  у архива. Интервал совпадает с архивом, потому что окно прогноза в тестах считаётся от подменённого
  текущего часа: так проверка идёт без ожидания и без сети.

Сеть в тестах не используется: HTTP-сессия подменяется, поэтому проверяется именно разбор —
приведение к СИ и UTC, вывод типа и массы снега, обработка пропусков (P7).

## Как перепроверить схему по живому ответу

Схема источника может со временем измениться, поэтому её стоит иногда сверять с живым ответом: набор
колонок и единицы ответа сравниваются с фикстурами (сами фикстуры при этом не меняются). Сверка — из
корня репозитория:

```python
import json
import pathlib
import sys

import requests

from icewizard.providers.open_meteo import ARCHIVE_URL, BASE_PARAMS, FORECAST_URL

sys.stdout.reconfigure(errors="replace")  # консоль Windows иначе не выведет °C и W/m²


def check(name: str, url: str, dates: dict[str, str]) -> None:
    params = {"latitude": "55.75583", "longitude": "37.61778", **BASE_PARAMS, **dates}
    payload = requests.get(url, params=params, timeout=15).json()
    fixture = json.loads(
        pathlib.Path(f"tests/fixtures/open_meteo/{name}_sample.json").read_text(encoding="utf-8")
    )
    live = sorted(key for key in payload["hourly"] if key != "time")
    fixed = sorted(key for key in fixture["hourly"] if key != "time")
    print(name, "колонки совпадают:", live == fixed, "единицы:", payload["hourly_units"])


check("forecast", FORECAST_URL, {"forecast_days": "2"})
check("archive", ARCHIVE_URL, {"start_date": "2026-11-08", "end_date": "2026-11-09"})
```

Схема совпадает, если и для прогноза, и для архива печатается `колонки совпадают: True`, а `hourly_units` —
те же, что описаны выше (`°C`, `m/s`, `%`, `mm`, `m`, `hPa`, `W/m²`).
