"""Источник NOAA ISD (NCEI Global Hourly): архив наблюдений станции по её файлам за год.

Файлы установлены живой проверкой 2026-11-11:

    GET https://noaa-global-hourly-pds.s3.amazonaws.com/2024/27612099999.csv

Ключ — ``<год>/<USAF><WBAN>.csv``: файл станции за год целиком (ВДНХ: 2709 строк за 2005,
43 за 2024, 1,1 МБ и 17 650 байт соответственно). Адрес ``https://www.ncei.noaa.gov/data/global-hourly/``
отвечает ``301`` на этот же бакет, поэтому запросы идут к S3-хосту напрямую, а имя станции
строится по номеру ВМО: пять цифр с ведущими нулями, служебный ноль, ``99999`` вместо WBAN
(``27612`` → ``27612099999``; так же выглядят 4-значные номера в самом списке ключей —
``2907`` → ``02907099999``). Проверено на трёх станциях: ВДНХ, Пулково (``26063``) и Мурманск
(``22113``) — имена и координаты из шапки файла отвечают станциям конфигурации.

Время в поле ``DATE`` — UTC без зоны (``2024-01-10T03:00:00``; срок 03:00 отвечает сводке
``AAXX 01031``), поэтому зона станции источнику не нужна, а пересчёт времени не делается
(FR-06). Величины уже в СИ: ``TMP`` и ``DEW`` — десятые доли °C, ``SLP`` — десятые гПа,
``WND`` — ``направление,качество,тип,скорость,качество`` со скоростью в десятых долях м/с,
``VIS``/``CIG`` — метры. Остальные поля — группы наблюдений:

* ``AA1`` — осадки: ``период (ч), сумма в десятых долях мм, качество, …``. У срока
  2005-01-03 06:00 ``AA1 = 12,0020`` отвечает группа ``60022`` исходной сводки SYNOP в
  ``REM`` (2 мм за 12 часов), то есть сумма взята в десятых долях мм, а период — 12 часов
  (у станций вне США; часть сроков даёт 6 часов, ``99`` — «период не указан»);
* ``AJ1`` — высота снежного покрова: ``см, качество, …, та же высота в десятых долях мм, …``.
  У срока 2005-01-01 06:00 ``AJ1 = 0014`` отвечает группа ``43014`` (14 см), а у Пулкова
  ``0005`` ↔ ``43005`` (5 см) с четвёртым подполем ``000500`` — пара «сантиметры ↔ десятые
  доли миллиметра» подтверждает масштаб;
* ``MW1`` — настоящая погода: код ``ww`` таблицы 4677 ВМО (``71`` — снег, ``80`` — ливневой
  дождь, ``83`` — ливень дождя со снегом, ``36`` — низовая метель), сверено с текстом сводки
  в ``REM`` (``-SHRA`` ↔ ``80``, ``-SHSN`` ↔ ``85``, ``-SHRASN`` ↔ ``83``, ``DRSN`` ↔ ``36``);
* ``GA1``…``GA3`` — ярусы облачности: ``покрытие в октантах, качество, высота, …, тип``.
  Отдельного поля «общая облачность» в файле нет, поэтому доля считается суммой ярусов с
  ограничением восьми октантов; покрытие ``9`` — не пропуск, а «небо закрыто» (в живом файле
  такие сроки отвечают сводкам с ``VV004``);
* ``REM`` — исходный текст сводки (SYNOP/METAR), ``EQD`` — качество величин: для ряда не нужны.

Осадки берутся суммой за интервал и относятся к часу наблюдения, в часовую интенсивность не
пересчитываются — тот же вариант «A», что у met-no (решение владельца от 2026-11-11). Периоды
сумм у сроков одного часа перекрываются (12 и 6 часов у SYNOP, час у METAR), поэтому сумма
часа — самая точная из сроков, а не их сумма; масса снега равна воде осадков только у снега,
у смешанных осадков доля снега не указана и не домысливается (P7). Влажность источником не
отдаётся: она считается по точке росы формулой Магнуса и помечена как производная величина.

Границы источника, о которых отчёт молчать не должен (P7):

* **задержка публикации**: файл за год появляется не сразу — в проверке 2026-11-11 за 2026 год
  файла не было вовсе, а самый свежий был за 2025 (поэтому отсутствие файла — не сбой, а
  «года ещё нет», см. :meth:`icewizard.providers.http.Fetcher.optional_text`);
* **станции РФ после 2020 года в ISD редки**: у ВДНХ 2709 сроков за 2005, 1486 за 2020, затем
  27 (2023), 43 (2024) и 13 (2025) — источник годится как страховка и сверка старой истории, но
  не заменяет rp5 для текущего сезона;
* **условия использования**: набор бесплатный и без ключа, но ``readme`` NCEI оговаривает, что
  неамериканские наблюдения в ISD подпадают под резолюцию 40 ВМО и не могут передаваться
  дальше ⇒ для передачи данных третьим лицам этот источник не безусловен (R-8).

Прогноза источник не даёт (это архив наблюдений), поэтому :meth:`NoaaIsdProvider.fetch_forecast`
сообщает об этом ошибкой с подсказкой: прогноз берётся у rp5, met-no или open-meteo (FR-03).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from math import exp
from typing import Any

from . import register_provider
from .attribution import attribution
from .base import (
    HourlyPoint,
    HourlySeries,
    NoDataError,
    PrecipType,
    ProviderError,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    combine_precip_types,
    hour_key,
    to_utc,
)
from .http import DEFAULT_RETRIES, DEFAULT_TIMEOUT_S, DEFAULT_USER_AGENT, Fetcher

#: Строка ``providers[].type`` для этого источника (ключ в реестре провайдеров).
PROVIDER_TYPE = "noaa-isd"

#: Хранилище выгрузок NCEI Global Hourly: ключ ``<год>/<USAF><WBAN>.csv`` (проверено 2026-11-11).
#: Адрес ``https://www.ncei.noaa.gov/data/global-hourly/`` отвечает 301 на этот же бакет.
BULK_URL = "https://noaa-global-hourly-pds.s3.amazonaws.com"

#: WBAN станций вне США: у них его нет, и источник пишет ``99999``.
FOREIGN_WBAN = "99999"

#: Разрядность номера ВМО в коде станции ISD: пять цифр (ведущие нули) плюс служебный ноль.
WMO_DIGITS = 5

#: Длина кода станции ISD: USAF (6 знаков) + WBAN (5 знаков).
STATION_ID_LENGTH = 11

#: Свободный параметр записи: полный код станции ISD вместо вывода из номера ВМО.
ISD_STATION_OPTION = "station_id"

#: Поля, без которых разбор невозможен: их отсутствие значит «состав файла изменился».
REQUIRED_COLUMNS: tuple[str, ...] = (
    "STATION",
    "DATE",
    "TMP",
    "WND",
    "SLP",
    "AA1",
    "AJ1",
    "GA1",
    "MW1",
)

#: Коды «значения нет»: пусто и лестница девяток, которой источник помечает пропуски (P7).
MISSING_CODES: frozenset[str] = frozenset({"", "9", "99", "999", "9999", "99999", "999999"})

#: Октантов в полной облачности: покрытие яруса делится на эту величину (FR-06).
OKTAS = 8.0

#: Предел окна архива, лет: файл запрашивается целиком за год и бывает в мегабайты.
MAX_WINDOW_YEARS = 10

#: Погрешность сравнения сумм осадков, кг/м²: ниже — «осадков этого вида не было».
PRECIP_EPSILON = 1e-3

#: Коэффициенты формулы Магнуса (Sonntag) для упругости насыщенного пара над водой, гПа:
#: ``e(T) = 6.112·exp(17.62·T/(243.12+T))``. Множитель ``6.112`` в отношении ``e(Td)/e(T)``
#: сокращается, поэтому в расчёте остаются только эти два коэффициента.
MAGNUS_B = 17.62
MAGNUS_C = 243.12

#: Код настоящей погоды (``MW1``, таблица 4677 ВМО) → вид осадков. Верхняя граница «осадков в
#: срок нет» взята у самого источника: ``00–49`` — «no precipitation at the station at the time
#: of observation», сюда попадают и метели (``36``…``39``).
WW_NO_PRECIP_LIMIT = 49

#: Дождь и морось, включая переохлаждённые (``50``…``67``), ливни дождя (``80``…``82``) и
#: грозы, коды которых не называют крупу или град (``90``…``92``, ``95``, ``98``).
WW_RAIN: frozenset[int] = frozenset(range(50, 68)) | {80, 81, 82, 90, 91, 92, 95, 98}

#: Снег (``70``…``79``) и ливневой снег (``85``, ``86``).
WW_SNOW: frozenset[int] = frozenset(range(70, 80)) | {85, 86}

#: Дождь со снегом: ``68``/``69`` — дождь со снегом, ``83``/``84`` — ливни дождя со снегом.
WW_MIXED: frozenset[int] = frozenset({68, 69, 83, 84})

#: Крупа и град (``87``…``89``, ``93``, ``94``, ``96``, ``97``, ``99``): вид — ни «дождь», ни
#: «снег», поэтому он остаётся неизвестным, как град у rp5 (P7).
WW_UNKNOWN: frozenset[int] = frozenset({87, 88, 89, 93, 94, 96, 97, 99})

#: Маркеры пропуска в ``MW1``: пустое поле и лестница девяток длиннее кода (``999`` и дальше).
#: Сам код ``99`` — это гроза с градом, а не пропуск, поэтому лестницу берём отдельным набором.
WW_MISSING: frozenset[str] = frozenset({"", "999", "9999", "99999", "999999"})


def station_id(code: str) -> str:
    """Код станции ISD (``USAF``+``WBAN``) по номеру ВМО или по готовому коду (FR-03).

    Источник адресует файлы одиннадцатизначным кодом станции, поэтому номер ВМО приводится к
    нему тем же правилом, что и у самого источника: пять цифр с ведущими нулями, служебный
    ноль, ``99999`` вместо WBAN (``27612`` → ``27612099999``, ``2907`` → ``02907099999`` —
    проверено 2026-11-11). Принимается и готовый код: 6 знаков — это USAF без WBAN
    (``276120`` → ``27612099999``), 11 знаков — станция целиком. Нецифровой код — ошибка
    настройки, а не «пустой архив»: сообщение обязано называть причину (FR-35).
    """
    digits = code.strip()
    if not digits.isdigit():
        raise SeriesError(
            f"номер станции {code!r} не число: NOAA ISD адресует файлы кодом USAF+WBAN (11 "
            "цифр), а номер станции ВМО состоит из цифр (FR-03)"
        )
    if len(digits) == STATION_ID_LENGTH:
        return digits
    if len(digits) == WMO_DIGITS + 1:  # USAF без WBAN
        return digits + FOREIGN_WBAN
    if len(digits) > WMO_DIGITS:
        raise SeriesError(
            f"номер станции {code!r}: ожидался номер ВМО (до {WMO_DIGITS} цифр) или код "
            f"USAF+WBAN ({STATION_ID_LENGTH} цифр)"
        )
    return f"{digits:0>{WMO_DIGITS}}0{FOREIGN_WBAN}"


def _subfields(text: str) -> list[str]:
    """Разбить поле источника на подполя: ``«12,0020,9,1»`` → ``['12', '0020', '9', '1']``."""
    return [item.strip() for item in text.split(",")] if text.strip() else []


def _field(text: str, index: int) -> str:
    """Подполе с номером ``index``: нет подполя — пусто, как у пропуска источника (P7)."""
    parts = _subfields(text)
    return parts[index] if index < len(parts) else ""


def _scaled(text: str, scale: float, name: str) -> float | None:
    """Подполе как число, делённое на ``scale``; пропуск источника → ``None`` (P7).

    Коды пропуска — пустое поле и лестница девяток; они приходят вместе со знаком (``+9999``
    у температуры в живом файле), поэтому знак перед проверкой отбрасывается. Всё остальное,
    что не сводится к числу, — ошибка источника: молча пропустить такое значит скрыть, что
    состав полей изменился.
    """
    value = text.strip()
    if value.lstrip("+-") in MISSING_CODES:
        return None
    try:
        return float(value) / scale
    except ValueError as exc:
        raise ProviderError(
            f"поле {name} = {text!r} не число: состав полей NOAA ISD изменился"
        ) from exc


def parse_time(text: str) -> datetime:
    """Время срока ``DATE``: ``2024-01-10T03:00:00`` ⇒ tz-aware UTC (FR-06).

    Источник печатает время без зоны, и оно уже UTC (сверено с исходной сводкой: срок 03:00
    отвечает ``AAXX 01031``), поэтому отсутствие зоны здесь — свойство формата, а не ошибка
    данных. Время с зоной принимается как есть и приводится к UTC.
    """
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError as exc:
        raise ProviderError(
            f"дата срока {text!r} не разбирается: состав полей NOAA ISD изменился"
        ) from exc
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def parse_temperature(text: str) -> float | None:
    """Температура воздуха, °C: ``«-0037,1»`` → ``-3.7`` (десятые доли °C)."""
    return _scaled(_field(text, 0), 10.0, "TMP")


def parse_dew_point(text: str) -> float | None:
    """Точка росы, °C: ``«-0069,1»`` → ``-6.9`` (десятые доли °C)."""
    return _scaled(_field(text, 0), 10.0, "DEW")


def parse_pressure(text: str) -> float | None:
    """Давление на уровне моря, гПа: ``«10083,1»`` → ``1008.3`` (десятые доли гПа)."""
    return _scaled(_field(text, 0), 10.0, "SLP")


def parse_wind(text: str) -> float | None:
    """Ветер, м/с: ``«350,1,N,0040,1»`` → ``4.0`` (скорость в десятых долях м/с).

    Берётся только скорость (четвёртое подполе): направление, тип сводки и коды качества для
    внутреннего ряда не нужны. Полный штиль источника (``0000``) — это ноль м/с, а не пропуск;
    ``9999`` — пропуск (P7).
    """
    return _scaled(_field(text, 3), 10.0, "WND")


def parse_snow_depth(text: str) -> float | None:
    """Высота снежного покрова, м: ``«0014,9,1,999999,9,9»`` → ``0.14``.

    Первое подполе ``AJ1`` — высота в сантиметрах (сверено с группой ``43014`` исходной сводки
    SYNOP у срока 2005-01-01 06:00: 14 см); четвёртое подполе — та же высота в десятых долях
    мм (``000500`` ↔ 5 см у Пулкова). В ряд идёт сантиметровая пара, переведённая в метры.
    """
    return _scaled(_field(text, 0), 100.0, "AJ1")


def parse_precipitation(text: str) -> tuple[float | None, int | None]:
    """Осадки срока: ``(сумма кг/м², период ч)``; пропуск источника → ``(None, None)``.

    ``AA1`` = ``период (ч), сумма в десятых долях мм, качество, …``: у срока 2005-01-03 06:00
    ``AA1 = 12,0020`` отвечает группа ``60022`` исходной сводки (2 мм за 12 часов). Сумма
    берётся как есть и относится к часу наблюдения (как у rp5) — в часовую интенсивность не
    пересчитывается, а период сохраняется рядом с ней: без периода сумма в 6 мм неотличима от
    часовой (P7). Период ``99`` — «не указан» (``None``).
    """
    amount = _scaled(_field(text, 1), 10.0, "AA1")
    period = _scaled(_field(text, 0), 1.0, "AA1")
    return amount, None if period is None else int(period)


def parse_layer_coverage(text: str) -> float | None:
    """Покрытие яруса облачности, доля 0…1: ``«06,1,+00540,1,06,1»`` → ``0.75``.

    В ярусе ``GA1``/``GA2``/``GA3`` покрытие записано в октантах (шесть из восьми — это 0.75).
    Покрытие ``9`` — не пропуск, а «небо закрыто»: в живом файле Пулкова такие сроки отвечают
    сводкам с ``VV004``, то есть облачность сплошная. ``99`` и пустое поле — пропуск (P7).
    """
    value = _field(text, 0)
    if value == "9":
        return 1.0
    oktas = _scaled(value, 1.0, "GA")
    return None if oktas is None else min(1.0, oktas / OKTAS)


def parse_cloud_fraction(*layers: str) -> float | None:
    """Общая облачность 0…1 по ярусам ``GA1``/``GA2``/``GA3`` (FR-06, P7).

    Отдельного поля «общая облачность» в файлах источника нет — только ярусы, поэтому доля
    часа считается суммой покрытий с ограничением восьми октантов (полное небо): в живом файле
    сводка ``SCT006 BKN017CB OVC040`` даёт ярусы 4 + 8 + 8 октантов, что и есть сплошная
    облачность. Если ярусов нет вовсе, величина остаётся пропуском, а не нулём (P7). У сводок
    SYNOP первый ярус — количество облаков нижнего яруса (``Nh``), поэтому у старых сроков
    оценка грубее, чем у METAR: общую облачность по группе ``Nddff`` мы не домысливаем.
    """
    total = 0.0
    seen = False
    for layer in layers:
        coverage = parse_layer_coverage(layer)
        if coverage is None:
            continue
        total += coverage
        seen = True
    return min(1.0, total) if seen else None


def parse_precip_type(text: str) -> PrecipType:
    """Вид осадков по коду настоящей погоды ``MW1`` (таблица 4677 ВМО, FR-07).

    ``00–49`` — «осадков в срок нет» (так эти коды называет и сам источник), ``50``…``67`` и
    ``80``…``82`` — морось и дождь (в том числе переохлаждённые), ``90``…``92``/``95``/``98`` —
    гроза с дождём, ``70``…``79`` и ``85``/``86`` — снег, ``68``/``69`` и ``83``/``84`` — дождь
    со снегом. Крупа и град вида «дождь» или «снег» не называют, поэтому это «осадки
    неизвестного вида» — как град у rp5 (P7). Пропуск источника — только пустое поле и лестница
    девяток длиннее кода: сам код ``99`` — это гроза с градом, и он вид не называет. Если сумма
    осадков при пропуске кода есть, час получает «неизвестно» (это решает свёртка в час).
    """
    value = _field(text, 0)
    if value in WW_MISSING:
        return PrecipType.NONE
    try:
        number = int(value)
    except ValueError as exc:
        raise ProviderError(
            f"поле MW1 = {text!r} не число: состав полей NOAA ISD изменился"
        ) from exc
    if number <= WW_NO_PRECIP_LIMIT:
        return PrecipType.NONE
    if number in WW_MIXED:
        return PrecipType.MIXED
    if number in WW_SNOW:
        return PrecipType.SNOW
    if number in WW_RAIN:
        return PrecipType.RAIN
    if number in WW_UNKNOWN:
        return PrecipType.UNKNOWN
    # Коды вне таблицы 4677: вида осадков у них нет — домысливать нельзя (P7).
    return PrecipType.UNKNOWN


def humidity_fraction(temp_c: float | None, dew_c: float | None) -> float | None:
    """Влажность, доля 0…1, по точке росы — производная величина, а не измерение.

    Источник отдаёт ``DEW`` (точку росы), а не относительную влажность, поэтому она считается
    по формуле Магнуса (коэффициенты Sonntag над водой): ``e(T) = 6.112·exp(17.62·T/(243.12+T))``,
    ``RH = e(Td)/e(T)`` — множитель ``6.112`` сокращается. Результат ограничен отрезком 0…1:
    точка росы выше температуры встречается после округления, а влажность выше 100 % смысла не
    имеет. Нет температуры или точки росы — пропуск (P7).
    """
    if temp_c is None or dew_c is None:
        return None
    ratio = exp(MAGNUS_B * dew_c / (MAGNUS_C + dew_c) - MAGNUS_B * temp_c / (MAGNUS_C + temp_c))
    return min(1.0, max(0.0, ratio))


@dataclass(frozen=True)
class IsdObservation:
    """Одно наблюдение ISD: время в UTC, величины в СИ (FR-06, FR-07, P7).

    Обязательно только время: любая величина может быть ``None`` — это пропуск измерения, а не
    ноль. Тип осадков ``NONE`` означает «осадков в срок нет», ``UNKNOWN`` — «осадки были, а вид
    не назван». Рядом с суммой осадков хранится период, за который она снята: без него сумма
    в 6 мм неотличима от часовой интенсивности.
    """

    time: datetime
    temp_c: float | None = None
    wind_ms: float | None = None
    cloud_fraction: float | None = None
    precip_kg_m2: float | None = None
    precip_period_h: int | None = None
    precip_type: PrecipType = PrecipType.NONE
    snow_depth_m: float | None = None
    humidity_fraction: float | None = None
    pressure_hpa: float | None = None


def _observation(row: Sequence[str], columns: Mapping[str, int]) -> IsdObservation:
    """Собрать наблюдение строки CSV: величины в СИ, время — UTC (FR-06)."""

    def cell(name: str) -> str:
        index = columns[name]
        return row[index].strip() if index < len(row) else ""

    temp_c = parse_temperature(cell("TMP"))
    amount, period = parse_precipitation(cell("AA1"))
    return IsdObservation(
        time=parse_time(cell("DATE")),
        temp_c=temp_c,
        wind_ms=parse_wind(cell("WND")),
        cloud_fraction=parse_cloud_fraction(cell("GA1"), cell("GA2"), cell("GA3")),
        precip_kg_m2=amount,
        precip_period_h=period,
        precip_type=parse_precip_type(cell("MW1")),
        snow_depth_m=parse_snow_depth(cell("AJ1")),
        humidity_fraction=humidity_fraction(temp_c, parse_dew_point(cell("DEW"))),
        pressure_hpa=parse_pressure(cell("SLP")),
    )


def parse_csv(text: str) -> tuple[IsdObservation, ...]:
    """Разобрать файл станции за год в наблюдения (время — UTC, FR-06, FR-07).

    Первая строка — заголовок CSV (``STATION,DATE,SOURCE,…,REM,EQD``). Пустые строки и строки
    без времени пропускаются: так выглядит хвост файла, а не наблюдение. Отсутствие нужных
    колонок — ошибка источника (состав полей изменился), полное отсутствие наблюдений — «данных
    нет» (FR-35): пустой ряд без объяснения недопустим, и молча пропустить целый год из-за
    формата нельзя.
    """
    rows = csv.reader(io.StringIO(text))
    header: Sequence[str] | None = None
    columns: dict[str, int] = {}
    observations: list[IsdObservation] = []
    for row in rows:
        if header is None:
            header = row
            columns = {name.strip(): index for index, name in enumerate(header)}
            missing = [name for name in REQUIRED_COLUMNS if name not in columns]
            if missing:
                raise ProviderError(
                    f"в файле NOAA ISD нет колонок {', '.join(missing)}: "
                    "состав полей источника изменился"
                )
            continue
        date_index = columns["DATE"]
        if not row or date_index >= len(row) or not row[date_index].strip():
            continue
        observations.append(_observation(row, columns))
    if not observations:
        raise NoDataError("в файле NOAA ISD нет ни одного срока наблюдений")
    return tuple(observations)


def _mean(values: Iterable[float | None]) -> float | None:
    """Среднее по заданным величинам; если заданных нет — пропуск (P7)."""
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def _last_value(values: Iterable[float | None]) -> float | None:
    """Последняя заданная величина — для величин «на момент срока» (высота снега)."""
    present = [value for value in values if value is not None]
    return present[-1] if present else None


def _more_precise(candidate: IsdObservation, current: IsdObservation) -> bool:
    """Точнее ли сумма осадков ``candidate``: известный период важнее, короткий — длинного."""
    if candidate.precip_period_h is None:
        return current.precip_period_h is None and candidate.time >= current.time
    if current.precip_period_h is None:
        return True
    if candidate.precip_period_h != current.precip_period_h:
        return candidate.precip_period_h < current.precip_period_h
    return candidate.time >= current.time


def _most_precise(items: Sequence[IsdObservation]) -> IsdObservation | None:
    """Наблюдение с самой точной суммой осадков часа: короче период — точнее сумма.

    Периоды сумм у сроков одного часа перекрываются (12 и 6 часов у SYNOP, час у METAR),
    поэтому складывать их нельзя — берётся самая точная сумма часа. Срок с известным периодом
    точнее срока с периодом ``99`` («не указан»), при равных периодах берётся поздний срок: он
    описывает последний интервал часа. Тот же выбор по точности, что у met-no (решение владельца
    от 2026-11-11, вариант «A»).
    """
    best: IsdObservation | None = None
    for item in items:
        if item.precip_kg_m2 is None:
            continue
        if best is None or _more_precise(item, best):
            best = item
    return best


def aggregate_hourly(observations: Iterable[IsdObservation]) -> tuple[HourlyPoint, ...]:
    """Свернуть наблюдения в часовой ряд: несколько сроков часа — в один час (FR-06).

    Температура, ветер, облачность, влажность и давление усредняются, высота снега берётся
    последним сроком часа, тип осадков — общим для часа (дождь и снег в одном часе — смешанные),
    сумма осадков — самой точной из сроков часа. Если вид осадков не назван, а сумма есть, час
    получает «неизвестно» (как у met-no, где при коде ``cloudy`` нашлось 0.1 мм). Масса снега
    равна воде осадков только у снега: у смешанных осадков доля снега не указана, и она не
    домысливается (P7). Часы без наблюдений в ряд не попадают: это пропуск, а не ноль.
    """
    grouped: dict[datetime, list[IsdObservation]] = {}
    for observation in observations:
        grouped.setdefault(hour_key(observation.time), []).append(observation)
    points: list[HourlyPoint] = []
    for key in sorted(grouped):
        group = sorted(grouped[key], key=lambda item: item.time)
        precip = _most_precise(group)
        amount = None if precip is None else precip.precip_kg_m2
        kind = combine_precip_types(item.precip_type for item in group)
        if kind is PrecipType.NONE and amount is not None and amount > PRECIP_EPSILON:
            kind = PrecipType.UNKNOWN
        points.append(
            HourlyPoint(
                time_utc=key,
                temp_c=_mean(item.temp_c for item in group),
                wind_ms=_mean(item.wind_ms for item in group),
                cloud_fraction=_mean(item.cloud_fraction for item in group),
                precip_kg_m2=amount,
                precip_type=kind,
                snow_depth_m=_last_value(item.snow_depth_m for item in group),
                snowfall_kg_m2=amount if kind is PrecipType.SNOW else None,
                humidity_fraction=_mean(item.humidity_fraction for item in group),
                pressure_hpa=_mean(item.pressure_hpa for item in group),
            )
        )
    return tuple(points)


def window_years(start: datetime, end: datetime) -> tuple[int, ...]:
    """Годы, которые покрывает окно ``[start, end]``: у источника файл на каждый год."""
    return tuple(range(start.year, end.year + 1))


def _optional_station(station_code: str | None) -> str | None:
    """Код станции ISD из номера ВМО записи; ``None`` остаётся ``None`` (FR-03)."""
    return None if station_code is None else station_id(station_code)


class NoaaIsdProvider:
    """Архив наблюдений NOAA ISD по файлам станции и года (FR-03, FR-06, FR-07, FR-37).

    Источник архивный: годовую выгрузку NCEI можно только читать, прогноза в ней нет, поэтому
    :meth:`fetch_forecast` сообщает об этом ошибкой с подсказкой (прогноз берётся у rp5, met-no
    или open-meteo). Сеть — только через :class:`~icewizard.providers.http.Fetcher` (в тестах он
    подменяется), сам класс остаётся разбором и арифметикой. Пояс станции источнику не нужен:
    время в файлах уже UTC, поэтому ``timezone`` конфигурации здесь не используется (в отличие
    от rp5, чьи таблицы в местном времени станции).
    """

    #: Тип источника в реестре (``providers[].type``); атрибут экземпляра — так требует
    #: протокол :class:`~icewizard.providers.base.WeatherProvider` (FR-03).
    type: str = PROVIDER_TYPE

    def __init__(
        self,
        *,
        id: str,
        station_code: str | None = None,
        settlement: str | None = None,
        station: str | None = None,
        options: Mapping[str, Any] | None = None,
        fetcher: Fetcher | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.id = id
        self.station_code = station_code
        self.settlement = settlement
        self.options: dict[str, Any] = dict(options or {})
        #: Код станции ISD: ``options.station_id`` важнее вывода из номера ВМО (FR-03).
        self.station = station if station is not None else _optional_station(station_code)
        place = f", {settlement}" if settlement else ""
        #: Атрибуция набора для отчёта (FR-37): станция добавляется в ряд при запросе, потому что
        #: её выбирает вызов (одна запись источника может обслуживать несколько станций, FR-03).
        entry = attribution(
            "NOAA ISD (NCEI Global Hourly)",
            "открытые данные NOAA/NCEI; наблюдения неамериканских станций — "
            "под резолюцией 40 ВМО",
            point=place,
        )
        self.attribution = entry.full
        #: Сводка отчёта (ICE-91): имя и условия без пункта — он у каждого водоёма свой.
        self.source_short = entry.short
        self._fetcher = (
            fetcher
            if fetcher is not None
            else Fetcher(timeout_s=timeout_s, retries=retries, user_agent=user_agent)
        )

    def fetch_archive(self, point: ProviderPoint, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Архив наблюдений станции за интервал ``[t_from, t_to]`` в СИ и UTC (FR-06).

        Номер станции берётся из точки запроса, а если её нет — из записи источника (FR-03):
        точка вызова важнее записи. Окно режется по годам, потому что файл у источника — на год
        целиком: за каждый год окна запрашивается свой файл, а строки вне интервала отбрасываются.
        Отсутствие файла за год ошибкой не считается («год ещё не выложен»), отсутствие файлов за
        все годы окна — ошибка обращения с подсказкой про код станции, а отсутствие сроков внутри
        окна — «данных нет» (FR-35).
        """
        code = point.station_code or self.station_code
        if point.station_code:
            station = station_id(point.station_code)
        elif self.station:
            station = self.station
        else:
            raise SeriesError(
                "архиву noaa-isd нужен номер станции ВМО: задайте station_code в записи источника "
                "или в точке запроса (FR-03)"
            )
        start, end = to_utc(t_from), to_utc(t_to)
        if end < start:
            raise SeriesError(
                f"конец интервала {end.isoformat()} раньше начала {start.isoformat()}"
            )
        years = window_years(start, end)
        if len(years) > MAX_WINDOW_YEARS:
            raise ProviderError(
                f"окно архива noaa-isd ограничено {MAX_WINDOW_YEARS} годами, запрошено "
                f"{len(years)}: файл станции запрашивается целиком за год, поэтому длинную "
                "историю делят на части"
            )
        observations: list[IsdObservation] = []
        files = 0
        for year in years:
            text = self._fetch_year(station, year)
            if text is None:
                continue
            files += 1
            observations.extend(parse_csv(text))
        if not files:
            raise ProviderError(
                f"у NOAA ISD нет файлов станции {station} за {years[0]}…{years[-1]} "
                f"(код {code!r}): проверьте номер станции ВМО или задайте полный код USAF+WBAN "
                "в options.station_id (FR-03)"
            )
        inside = [item for item in observations if start <= to_utc(item.time) <= end]
        points = aggregate_hourly(inside)
        if not points:
            raise NoDataError(
                f"NOAA ISD не отдал наблюдений станции {station} за {start.isoformat()}…"
                f"{end.isoformat()}: файлы за эти годы есть, но сроков в окне нет — источник "
                "выкладывает годы с задержкой, а станции РФ в ISD после 2020 года редки"
            )
        return HourlySeries.from_points(
            points,
            source=f"{self.attribution}, станция ISD {station}",
            source_short=self.source_short,
            kind=SeriesKind.ARCHIVE,
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноза у источника нет — ошибка с подсказкой вместо пустого ряда (FR-03).

        NOAA ISD — архив наблюдений: файлы станции за год, самый свежий из которых бывает за
        прошлый год. Прогноз берётся у rp5, met-no или open-meteo: слой провайдеров
        взаимозаменяем (FR-09).
        """
        if hours < 1:
            raise SeriesError(f"прогноз запрашивается минимум на час, получено {hours!r}")
        del point, hours
        raise ProviderError(
            "NOAA ISD отдаёт только архив наблюдений: прогноз берётся у rp5, met-no или "
            "open-meteo (FR-03)"
        )

    def _fetch_year(self, station: str, year: int) -> str | None:
        """Файл станции за год; ``None`` — файла нет (год ещё не выложен, HTTP 404).

        Публикация отстаёт от календаря: в проверке 2026-11-11 файла за 2026 год не было вовсе, а
        самый свежий был за 2025. Поэтому отсутствие файла — не сбой обращения, и
        :meth:`~icewizard.providers.http.Fetcher.optional_text` отделяет 404 от остальных ошибок,
        которые по-прежнему поднимаются как :class:`ProviderError` (FR-35).
        """
        url = f"{BULK_URL}/{year}/{station}.csv"
        return self._fetcher.optional_text("GET", url)


def _optional_str(value: object) -> str | None:
    """Необязательная строка из параметра конфигурации (``None`` остаётся ``None``)."""
    return None if value is None else str(value)


def create_noaa_isd_provider(*args: Any, **params: Any) -> NoaaIsdProvider:
    """Фабрика для реестра: взять из записи ``providers[]`` нужные источнику поля.

    Позиционных аргументов у фабрики нет (``*args`` принимается ради совместимости с
    :data:`~icewizard.providers.ProviderFactory`). Архив привязан к станции: ``station_code`` —
    номер ВМО из записи, из которого выводится код станции ISD; ``options.station_id`` задаёт код
    станции целиком (нужен, если у станции ISD он не выводится из номера ВМО). Координаты и пояс
    записи источник не использует: файлы адресуются станцией, а время в них уже UTC.
    """
    del args
    provider_id = params.get("id")
    if not provider_id:
        raise ProviderError("запись providers[] без id: источник noaa-isd создать нельзя")
    return NoaaIsdProvider(
        id=str(provider_id),
        station_code=_optional_str(params.get("station_code") or params.get("archive_code")),
        settlement=_optional_str(params.get("settlement")),
        station=_optional_str(params.get(ISD_STATION_OPTION)),
        options=params.get("options"),
        timeout_s=float(params.get("timeout_s", DEFAULT_TIMEOUT_S)),
        retries=int(params.get("retries", DEFAULT_RETRIES)),
        user_agent=_optional_str(params.get("user_agent")) or DEFAULT_USER_AGENT,
    )


register_provider(PROVIDER_TYPE, create_noaa_isd_provider)
