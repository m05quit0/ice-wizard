# Фикстура источника MET Norway

`forecast_sample.json` — выдержка ответа `api.met.no/weatherapi/locationforecast/2.0/compact`
(Москва, 55.75583/37.61778): оболочка (`type`/`geometry`/`properties`), `properties.meta.units`,
сетка сроков, состав величин в `data.instant.details` и блоки осадков
(`next_1_hours`/`next_6_hours`/`next_12_hours`) повторяют живой ответ на запрос источника
(проверено 2026-11-11), **значения вымышлены**. Структура и единицы — факт источника, поэтому
фикстуру можно публиковать: MET Norway отдаёт данные под CC BY 4.0/NLOD, то есть распространение
разрешено при указании источника (в отличие от rp5.ru, где дальнейшая передача запрещена, R-2).

Данные источника уже в СИ — `properties.meta.units` перечисляет `celsius`, `m/s`, `%`, `mm`,
`hPa`, — а время сроков записано с `Z`, то есть сразу в UTC. Приводится только облачность и
влажность: проценты → доля 0…1 (FR-06).

Что именно повторяет фикстура:

* **сетка 1 ч → 6 ч.** 20 сроков: 15 с шагом час (`2026-11-11T15:00Z` … `2026-11-12T05:00Z`), затем
  5 с шагом 6 часов (`06:00Z`, `12:00Z`, `18:00Z`, `2026-11-13T00:00Z`, `06:00Z`) — как в живом
  ответе, где сроки через час кончаются на третьи сутки. Часы между шестичасовыми сроками остаются
  разрывом ряда: переносить значение нельзя (P7);
* **осадки — суммой за интервал.** `next_1_hours` — за час, `next_6_hours` — за 6 часов; сумма
  берётся как есть и относится к сроку (решение от 2026-11-11, вариант «A»), поэтому часовой ряд в
  хвосте прогноза разрежен, а суммарная масса осадков за окно верна;
* **все случаи разбора:** снег (`lightsnow`, `snow`), смешанные осадки (`lightsleet`, `sleet`),
  дождь (`rain`, `lightrain`), код без осадков (`clearsky`, `fair`, `partlycloudy`, `cloudy`),
  сумма есть при коде не про осадки (`cloudy` 0.5 мм — в живом ответе так бывает: 0.1 мм),
  срок **без блоков осадков вовсе** (в живом ответе был один такой), срок с **пустыми** `details`
  у часового блока (`next_1_hours` без суммы — берётся сумма шестичасового), `next_12_hours` с
  пустыми `details` (как в живом ответе), пропуски `null` (температура, влажность, облачность),
  крайние значения облачности (0.0 и 100.0);
* **чего в ответе нет:** высоты снежного покрова и коротковолновой радиации (они есть в варианте
  `complete`, который источник отдаёт 62 КБ вместо 39 КБ, но для FR-07 не нужен) — эти величины
  остаются пропуском; точки росы и ярусов облачности в `compact` тоже нет.

Сеть в тестах не используется: HTTP-сессия подменяется, поэтому проверяется именно разбор —
единицы и UTC, тип и масса снега, обработка пропусков (P7) и окно прогноза от подменённого часа.

## Как перепроверить схему по живому ответу

Схема источника может измениться, поэтому её стоит иногда сверять с живым ответом: состав величин,
сетку сроков и единицы сравнивают с фикстурой (сама фикстура при этом не меняется). MET Norway
требует `User-Agent` с контактом, поэтому в примере он подставлен явно; сверка — из корня
репозитория:

```python
import json
import pathlib
import sys

import requests

from icewizard.providers.met_no import FORECAST_URL

sys.stdout.reconfigure(errors="replace")  # консоль Windows иначе не выведет не-ASCII из ответа

ua = "ice-wizard/0.1 (ice forecast; contact@example.org)"  # свой контакт, источник его требует
payload = requests.get(
    FORECAST_URL, params={"lat": "55.75583", "lon": "37.61778"}, headers={"User-Agent": ua}, timeout=15
).json()
fixture = json.loads(
    pathlib.Path("tests/fixtures/met_no/forecast_sample.json").read_text(encoding="utf-8")
)
live_terms = payload["properties"]["timeseries"]
fixed_terms = fixture["properties"]["timeseries"]
live_keys = sorted(live_terms[0]["data"]["instant"]["details"])
fixed_keys = sorted(fixed_terms[0]["data"]["instant"]["details"])
print("величины совпадают:", live_keys == fixed_keys, live_keys)
print("единицы:", payload["properties"]["meta"]["units"])
steps = [
    (b["time"], a["time"]) for a, b in zip(live_terms, live_terms[1:])
]  # первые два срока: шаг в часах
print("сроков:", len(live_terms), "первые шаги:", steps[:3])
print("блоки осадков у срока:", sorted(key for key in live_terms[0]["data"] if "hours" in key))
```

Схема совпадает, если величины и блоки осадков печатаются теми же, что описаны выше
(`air_temperature`, `wind_speed`, `cloud_area_fraction`, `relative_humidity`,
`air_pressure_at_sea_level`, `next_1_hours`/`next_6_hours`/`next_12_hours`), а `units` — те же
(`celsius`, `m/s`, `%`, `mm`, `hPa`).
