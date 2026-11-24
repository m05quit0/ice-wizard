"""Источник rp5.ru: архив наблюдений станции и прогноз по пункту (FR-06, FR-07, FR-10, FR-37).

Способ получения архива установлен эмпирически 2026-11-05 и уточнён 2026-11-11 (риски R-1,
R-9). Кнопка «Выбрать в файл GZ (архив)» обращается к
``https://rp5.ru/responses/reFileSynop.php`` (параметры ``wmo_id``, ``a_date1``,
``a_date2``, ``f_ed3``…``f_ed5``, ``f_pe``, ``f_pe1``, ``lng_id``), но на автоматический
запрос сервер отвечает ``Error #FS001-0`` — файловая выгрузка закрыта. Поэтому архив
берётся из **серверной таблицы** страницы станции:

    GET  https://rp5.ru/archive.php?wmo_id=<ВМО>&lang=ru   # 301 → адрес страницы станции
    POST <адрес страницы станции>
    ArchDate=<ДД.ММ.ГГГГ>&pe=<1|7|30>

Номер ВМО rp5 перенаправляет на «человеческий» адрес страницы станции
(``/Архив_погоды_в_Москве_(ВДНХ)``), а при перенаправлении тело POST теряется — 301 переводит
запрос в GET. Поэтому период уходит на найденный адрес (``_archive_page``): без этого сервер
не видит ни ``ArchDate``, ни ``pe`` и отдаёт всегда последние сутки вместо запрошенных — так
архив «перестал работать» 2026-11-11 (ICE-68). ``ArchDate`` — конец периода, ``pe`` — его
длина в сутках (значения формы); ответ — страница с таблицей ``archiveTable``: сроки в
**местном времени станции** и величины в единицах русского интерфейса: ``T`` (°C),
``DD``/``Ff``/``ff10``/``ff3`` (м/с), ``N`` (проценты и октанты), ``RRR`` (мм за срок),
``sss`` (см), ``WW``/``W1``/``W2`` (вид осадков) — это ровно состав FR-07.

Состав колонок и вид строк источник меняет без предупреждения (R-9): с 2026-11-11 дата суток
стоит **первой ячейкой** первой строки суток (``rowspan``), и такая строка на одну ячейку
длиннее заголовка, а до этого дата печаталась отдельной строкой-заголовком. Разбор держит оба
вида (``_day_offset``); строка, которую к сетке сроков свести нельзя, пропускается, а не
додумывается (P7).

Приведение к внутреннему ряду: местное время станции → UTC (FR-06), величины — в
СИ, пустая ячейка — пропуск, а не ноль (P7); несколько сроков одного часа
(10-минутные сводки METAR) агрегируются в час: температура, ветер и облачность —
средние, осадки — сумма, высота снежного покрова — последнее наблюдение. Зона
станции берётся из ``general.timezone``, переопределяется ``options.timezone``;
там, где базы зон IANA нет (Windows без ``tzdata``), сдвиг станции можно задать
явно — ``options.timezone_offset_hours`` (см. :func:`resolve_timezone`).

Осадки ``RRR`` — сумма за прошедший срок, поэтому относятся к часу наблюдения; при
типе «снег» масса снега (``snowfall_kg_m2``) равна этой сумме, а при смешанных
осадках не делится и остаётся пустой (пропорцию домысливать нельзя, P7).

Прогноз берётся со **страницы пункта** (ICE-26, FR-06):

    GET https://rp5.ru/Погода_в_<Пункт>      # ``options.rp5_page`` или название пункта
    GET https://rp5.ru/town.php?id=<Номер>   # номер пункта (``options.town_id``)

Страница берётся по номеру пункта (``options.town_id``: rp5 сам приводит его к названию,
номер виден в ссылке «XML» на странице пункта — проверено 2026-11-10: ``town.php?id=5483``
открывает «Москва (ВДНХ)», ``id=3688`` — «Калининград»), по имени страницы
(``options.rp5_page`` = ``Погода_в_Москве_(ВДНХ)``) либо, за неимением их, из названия
пункта (``settlement``). Название страницы rp5 составляет в предложном падеже, поэтому
подстановка из названия срабатывает лишь тогда, когда пункт записан так, как он назван на
rp5.ru: падеж источник не угадывает (P7), и название с другим падежом отдаёт пустую
страницу без таблицы. ``settlement`` при этом остаётся названием пункта для отчёта (FR-37)
и для сопоставления точки запроса (FR-03).

В ответе две таблицы прогноза с одним составом величин: подробная
``forecastTable_1_3`` (сначала сроки через час, дальше через 3 часа, около 6 суток)
и обзорная ``forecastTable`` (сроки через 6 часов). Читается подробная: её сетка
покрывает обзорную (проверено на Калининграде — 20/02/08/14 и Южно-Сахалинске —
05/11/17/23: все сроки обзорной таблицы есть в подробной), поэтому ряд не склеивается
из двух сеток и пропусков на стыке не возникает.

Время таблицы прогноза — **местное время пункта** (зона станции, см. ``timezone``),
величины — в единицах русского интерфейса; ячейка держит варианты отображения
(``t_0`` °C / ``t_1`` °F, ``wv_0`` м/с, ``p_3`` гПа, ``cc_0`` проценты, ``pr_0`` мм),
из которых берутся метрические. Облачность и осадки rp5 печатает подсказками:
облачность — по ярусам, и берётся наибольший ярус как **нижняя оценка** общей
облачности (она не меньше любого яруса; градацию «пасмурная погода» в проценты
источник не переводит, поэтому она в ряд не идёт); осадки — водным эквивалентом
(``«Слабый снег с дождём (0.3 см снега и 0.2 мм воды за 1 час)»``: снег переводится
в воду по соотношению справки rp5 1:10), «Явления погоды отсутствуют» → 0.0, пустая
подсказка → пропуск, а не ноль (P7).

Окно прогноза — от текущего часа (``clock``: в тестах подменяется) до ``hours``;
таблица даёт около 6 суток, поэтому более широкое окно обрезается по её последнему
сроку, а отсутствие часов в окне — :class:`NoDataError`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
    #: Правило объединения видов осадков часа живёт рядом с :class:`PrecipType`: оно общее
    #: для архивных источников (rp5 и NOAA ISD), а не особенность одного из них.
    combine_precip_types,
    hour_key,
    to_utc,
)
from .http import DEFAULT_RETRIES, DEFAULT_TIMEOUT_S, DEFAULT_USER_AGENT, Fetcher

#: Строка ``providers[].type`` для этого источника (ключ в реестре провайдеров).
PROVIDER_TYPE = "rp5"

#: Страница архива по номеру ВМО: rp5 отвечает на неё 301 в адрес страницы станции.
ARCHIVE_URL = "https://rp5.ru/archive.php"

#: Значения поля ``pe`` (длина выборки в сутках) — как в форме страницы.
PERIODS_DAYS: tuple[int, ...] = (1, 7, 30)

#: Предел одного запроса: 30 суток — максимум формы, поэтому длинная история делится.
MAX_PERIOD_DAYS = max(PERIODS_DAYS)

#: Заголовки запроса: русский интерфейс (единицы и подписи страницы) и адрес страницы-источника.
REQUEST_HEADERS: Mapping[str, str] = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru,en;q=0.8",
}

#: Названия месяцев в заголовках суток таблицы (родительный падеж, по префиксу).
MONTH_PREFIXES: tuple[tuple[str, int], ...] = (
    ("янв", 1),
    ("фев", 2),
    ("мар", 3),
    ("апр", 4),
    ("ма", 5),
    ("июн", 6),
    ("июл", 7),
    ("авг", 8),
    ("сен", 9),
    ("окт", 10),
    ("ноя", 11),
    ("дек", 12),
)

#: Колонки, без которых таблица не описывает то, что нужно ядру (FR-07).
REQUIRED_COLUMNS: tuple[str, ...] = ("T", "Ff", "N", "WW", "RRR", "sss")

#: Основы слов вида осадков в подписях rp5 (``WW``/``W1``/``W2`` — именительный падеж,
#: подсказки прогноза — любая форма: «дождь», «дождём», «снега»).
SNOW_WORDS: tuple[str, ...] = ("снег", "крупа")
RAIN_WORDS: tuple[str, ...] = ("дожд", "ливн", "морос", "гроз")

#: Разделители диапазонов в подписях облачности (обычный дефис, короткое и длинное тире).
DASHES = "-\u2013\u2014"

#: Страница пункта: подробная таблица прогноза приходит в ответе на GET.
FORECAST_URL = "https://rp5.ru/"

#: Страница пункта по номеру (``options.town_id``): rp5 сам приводит номер к названию пункта.
TOWN_URL = "https://rp5.ru/town.php"

#: Имя параметра записи: имя страницы пункта rp5 целиком (``options.rp5_page``).
RP5_PAGE_OPTION = "rp5_page"

#: Начало названия страницы пункта: ``Погода_в_Москве_(ВДНХ)`` — так, как названо на rp5.ru.
FORECAST_PAGE_PREFIX = "Погода_в_"

#: Подробная таблица прогноза: сроки сначала через час, дальше через 3 часа (около 6 суток).
FORECAST_TABLE_ANCHOR = 'id="forecastTable_1_3"'

#: Обзорная таблица прогноза (сроки через 6 часов): не читается — см. docstring модуля.
FORECAST_COARSE_TABLE_ANCHOR = 'id="forecastTable"'

#: Подписи строк подробной таблицы прогноза, нужные источнику (по началу подписи).
FORECAST_HOURS_ROW = "Местное время"
FORECAST_CLOUD_ROW = "Облачность"
FORECAST_PRECIP_ROW = "Осадки"
FORECAST_TEMPERATURE_ROW = "Температура"
FORECAST_WIND_ROW = "Ветер: скорость"
FORECAST_HUMIDITY_ROW = "Влажность"
FORECAST_PRESSURE_ROW = "Давление"

#: Строки таблицы прогноза: подпись, имя величины и обязательность (состав FR-07).
FORECAST_ROWS: tuple[tuple[str, str, bool], ...] = (
    (FORECAST_CLOUD_ROW, "cloud", True),
    (FORECAST_PRECIP_ROW, "precip", True),
    (FORECAST_TEMPERATURE_ROW, "temperature", True),
    (FORECAST_WIND_ROW, "wind", True),
    (FORECAST_HUMIDITY_ROW, "humidity", False),
    (FORECAST_PRESSURE_ROW, "pressure", False),
)

#: Классы вариантов отображения ячейки: внутренний ряд ведётся в СИ (FR-06), поэтому
#: берутся метрические варианты (``t_1`` — °F, ``wv_1`` — км/ч, ``p_0`` — мм рт. ст.,
#: ``cc_1`` — 1/10, ``pr_1`` — дюймы).
FORECAST_TEMP_CLASS = "t_0"
FORECAST_WIND_CLASS = "wv_0"
FORECAST_PRESSURE_CLASS = "p_3"
FORECAST_CLOUD_CLASS = "cc_0"
FORECAST_PRECIP_CLASS = "pr_0"

#: Подсказки rp5, означающие «осадков не было»; остальное в подсказке — осадки часа.
NO_PRECIP_PHRASES: tuple[str, ...] = ("явления погоды отсутствуют", "осадков нет")

#: Подпись rp5 «облаков нет» — облачность 0, а не пропуск (архив и прогноз).
NO_CLOUD_PHRASE = "облаков нет"

#: Соотношение справки rp5: 1 мм воды ≈ 10 мм свежевыпавшего снега.
SNOW_WATER_RATIO = 10.0

#: Миллиметров в дюйме: варианты отображения «дюймы» (``pr_1``) приводятся к СИ.
MM_PER_INCH = 25.4

#: Шаг часового ряда: окно прогноза — целые часы (FR-06).
HOUR = timedelta(hours=1)

_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
_TABLE_ANCHOR = 'id="archiveTable"'
_DAY_HEADER = re.compile(r"(?:(\d{4})\s*г\.\s*)?(\d{1,2})\s+([а-яё]+)")
_HOUR = re.compile(r"^\s*(\d{1,2})\b")
#: Подпись суток прогноза: ``«Сегодня, вторник, 10 ноября»`` — дата и месяц.
_FORECAST_DAY = re.compile(r"(\d{1,2})\s+([а-яё]+)")
#: Срок прогноза: ``«18»`` (обзорная таблица подписывает сроки двухзначно).
_FORECAST_HOUR = re.compile(r"^\d{1,2}$")
#: Вариант отображения ячейки: ``<div class="t_0">``, ``<div class="cc_0">`` (у ветра класс
#: с хвостовым пробелом, у осадков внутри ещё ``wp_0`` — иконка явления).
_FORECAST_VARIANT = re.compile(r'<div class="([a-z]{1,2}_\d)\b[^"]*"')
#: Подсказка rp5: ``tooltip(this, '…', 'hint')`` — в ней облачность и осадки часа.
_FORECAST_TOOLTIP = re.compile(r"tooltip\(this,\s*'(.*?)'\s*,", re.S)
#: Атрибут-обработчик с подсказкой: текст подсказки спутает разбор значений («3» → «+3»).
_HINT_ATTRIBUTE = re.compile(r'\son\w+="[^"]*"', re.S)
#: Проценты в подсказке облачности: ``«облака нижнего яруса 74%»``.
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
#: Число со знаком, напечатанным отдельно от цифр: ``«+ 3»``, ``«−4»`` (минус U+2212).
_SIGNED = re.compile(r"([-+\u2212]?)\s*(\d+(?:[.,]\d+)?)")
#: Вода в подсказке осадков: ``«0.2 мм воды»``, ``«0.079 дюйма воды»``.
_WATER_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(мм|дюйм\w*)\s+воды")
#: Снег в подсказке осадков: ``«0.3 см снега»``, ``«0.12 дюйма снега»``.
_SNOW_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(см|дюйм\w*)\s+снега")


@dataclass(frozen=True)
class Rp5Observation:
    """Одно наблюдение rp5: время tz-aware (местное время станции), величины в СИ.

    Обязательно только время: любая величина может быть ``None`` — это пропуск, а не
    ноль (P7). Тип осадков ``NONE`` означает «осадков не было», ``UNKNOWN`` — «были,
    но вид не распознан».
    """

    time: datetime
    temp_c: float | None = None
    wind_ms: float | None = None
    cloud_fraction: float | None = None
    precip_kg_m2: float | None = None
    precip_type: PrecipType = PrecipType.NONE
    snow_depth_m: float | None = None


def resolve_timezone(value: str | tzinfo, *, offset_hours: float | None = None) -> tzinfo:
    """Зона станции: имя IANA (``Europe/Moscow``), готовый :class:`~datetime.tzinfo` или сдвиг.

    ``UTC``/``GMT`` не требуют базы зон и работают всегда. Если базы зон IANA нет
    (Windows без пакета ``tzdata``), допускается явный ``offset_hours`` — фиксированный
    сдвиг станции: для станций России он точен с 2014 года (переходов на летнее время
    нет), для остальных это приближение, поэтому включается осознанно.
    """
    if not isinstance(value, str):
        return value
    if value.upper() in {"UTC", "GMT", "Z"}:
        return timezone.utc
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        if offset_hours is not None:
            return timezone(timedelta(hours=offset_hours))
        raise ProviderError(
            f"зона станции {value!r} недоступна: нет базы зон IANA (в Windows поставьте пакет "
            "tzdata) или имя написано с ошибкой; можно передать готовый tzinfo либо задать "
            "options.timezone_offset_hours (фиксированный сдвиг станции, часы)"
        ) from exc


def _utc_now() -> datetime:
    """Текущий момент в UTC — начало окна прогноза (в тестах подменяется через ``clock``)."""
    return datetime.now(timezone.utc)


def _numbers(text: str) -> list[float]:
    """Все числа строки в порядке появления: ``«12.0 0.47»`` → ``[12.0, 0.47]``."""
    return [float(item.replace(",", ".")) for item in _NUMBER.findall(text)]


def _mean(values: Iterable[float | None]) -> float | None:
    """Среднее по заданным величинам; если заданных нет — пропуск (P7)."""
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def _sum_or_none(values: Iterable[float | None]) -> float | None:
    """Сумма заданных величин; если заданных нет — пропуск (P7)."""
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def _last_value(values: Iterable[float | None]) -> float | None:
    """Последняя заданная величина (для величин «на момент срока»: высота снега)."""
    present = [value for value in values if value is not None]
    return present[-1] if present else None


def parse_temperature(text: str) -> float | None:
    """Температура воздуха, °C: ``«-4.7 24»`` → ``-4.7`` (второе число — °F)."""
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def parse_wind(text: str) -> float | None:
    """Ветер, м/с: ``«11 м/с 40 км/ч …»`` → ``11.0``; «Штиль» → 0.0; пусто → ``None``."""
    low = " ".join(text.lower().split())
    if not low:
        return None
    if "штиль" in low or "безветрие" in low:
        return 0.0
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*м/с", low)
    if match is not None:
        return float(match.group(1).replace(",", "."))
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def parse_cloud_fraction(text: str) -> float | None:
    """Доля облачности 0…1 из подписи таблицы (FR-06: проценты остаются на границе ввода).

    Разбираются формулировки rp5: ``«100 %. 10 / 10»`` → 1.0, ``«40 %. 4 / 10»`` →
    0.4, диапазон ``«20 – 30 %»`` → 0.25 (середина), ``«90 или более, но не 100 %»`` →
    0.95 и ``«10 % или менее, но не 0»`` → 0.05; «Облаков нет» → 0.0, пустая ячейка —
    пропуск (``None``), а не ноль (P7).
    """
    low = " ".join(text.lower().split())
    if not low:
        return None
    if NO_CLOUD_PHRASE in low or "безоблачно" in low:
        return 0.0
    head = low.split("%")[0]
    numbers = _numbers(head)
    if not numbers:
        return None
    if any(dash in head for dash in DASHES) and len(numbers) >= 2:
        return (numbers[0] + numbers[1]) / 2.0 / 100.0
    value = numbers[0]
    if "или менее" in low:
        return value / 2.0 / 100.0
    if "или более" in low:
        return (value + 100.0) / 2.0 / 100.0
    return value / 100.0


def parse_precipitation(text: str) -> float | None:
    """Осадки за срок, кг/м² (≡ мм): ``«15.0 0.59»`` → 15.0 (мм и дюймы за срок).

    «Осадков нет» и «Следы осадков» → 0.0: осадки измерены, но их меньше точности
    прибора; пустая ячейка — пропуск (``None``), а не ноль (P7).
    """
    low = " ".join(text.lower().split())
    if not low:
        return None
    if "осадков нет" in low or "следы осадков" in low:
        return 0.0
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def parse_snow_depth(text: str) -> float | None:
    """Высота снежного покрова, м: ``«42 16.5»`` → 0.42 (см и дюймы); пусто → ``None`` (P7)."""
    numbers = _numbers(text)
    return numbers[0] / 100.0 if numbers else None


def _classify_phrase(text: str) -> PrecipType:
    """Вид осадков по одной подписи источника (``WW``/``W1``/``W2``)."""
    low = " ".join(text.lower().split())
    if not low:
        return PrecipType.NONE
    snow = any(word in low for word in SNOW_WORDS)
    rain = any(word in low for word in RAIN_WORDS)
    # «ледяной дождь» и «переохлаждённый дождь» — дождь: лёд здесь только в названии.
    if ("ледян" in low or "переохлажд" in low) and ("дожд" in low or "ливн" in low):
        snow = "снег" in low or "крупа" in low
        rain = True
    if snow and rain:
        return PrecipType.MIXED
    if snow:
        return PrecipType.SNOW
    if rain:
        return PrecipType.RAIN
    if "град" in low:
        # Осадки были, но вида «дождь/снег» у них нет: домысливать нельзя (P7).
        return PrecipType.UNKNOWN
    return PrecipType.NONE


def parse_day_header(text: str, *, year: int | None = None) -> date:
    """Дата из заголовка суток: ``«2024г. 1 ноября, пятница»`` или ``«25 октября, пятница»``.

    Год печатается только при его смене, поэтому при отсутствии года берётся
    предыдущий (``year``); если года нет и в первом заголовке — ошибка источника.
    """
    match = _DAY_HEADER.search(" ".join(text.lower().split()))
    if match is None:
        raise ProviderError(f"в таблице rp5 не разобран заголовок суток: {text!r}")
    header_year, day_text, month_text = match.groups()
    month = _month_number(month_text)
    if month is None or (header_year is None and year is None):
        raise ProviderError(f"в таблице rp5 не разобран заголовок суток: {text!r}")
    if header_year is None:
        if year is None:  # защита от None в date(): выше уже проверено
            raise ProviderError(f"в таблице rp5 не разобран заголовок суток: {text!r}")
        return date(year, month, int(day_text))
    return date(int(header_year), month, int(day_text))


def _month_number(text: str) -> int | None:
    """Номер месяца по началу названия (``«ноября»`` → 11)."""
    for prefix, number in MONTH_PREFIXES:
        if text.startswith(prefix):
            return number
    return None


def _table_block(html: str) -> str:
    """Вырезать таблицу архива из страницы станции; её отсутствие — смена разметки источника."""
    start = html.find(_TABLE_ANCHOR)
    if start < 0:
        raise ProviderError(
            "в ответе rp5 нет таблицы архива (archiveTable): разметка источника изменилась; "
            "способ получения архива надо проверить заново"
        )
    end = html.find("</table>", start)
    if end < 0:
        raise ProviderError("в ответе rp5 таблица архива не закрыта: разметка источника изменилась")
    return html[start:end]


def _text(markup: str) -> str:
    """Текст фрагмента разметки: без тегов, без ``&nbsp;``, с одиночными пробелами."""
    text = re.sub(r"<[^>]+>", " ", markup).replace("&nbsp;", " ").replace("\xa0", " ")
    return " ".join(text.split())


def _cells(row_html: str) -> list[str]:
    """Текст ячеек строки таблицы: без разметки, без ``&nbsp;``, с одиночными пробелами."""
    return [_text(raw) for raw in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row_html, re.S)]


def _cell_reader(
    columns: Mapping[str, int], cells: Sequence[str], offset: int = 0
) -> Callable[[str], str]:
    """Доступ к ячейке по имени колонки (``columns`` строится из заголовка таблицы).

    ``offset`` сдвигает разметку строки: в живой разметке архива (2026-11-11) первая
    ячейка первой строки суток — дата, и величины сдвинуты на одну ячейку вправо.
    """

    def cell(name: str) -> str:
        return cells[columns[name] + offset]

    return cell


def _observation(
    moment: datetime,
    columns: Mapping[str, int],
    cells: Sequence[str],
    *,
    offset: int = 0,
) -> Rp5Observation:
    """Собрать наблюдение строки таблицы: величины в СИ, время — местное время станции."""
    cell = _cell_reader(columns, cells, offset)
    precip = parse_precipitation(cell("RRR"))
    kind = combine_precip_types(_classify_phrase(cell(name)) for name in ("WW", "W1", "W2"))
    return Rp5Observation(
        time=moment,
        temp_c=parse_temperature(cell("T")),
        wind_ms=parse_wind(cell("Ff")),
        cloud_fraction=parse_cloud_fraction(cell("N")),
        precip_kg_m2=precip,
        precip_type=kind,
        snow_depth_m=parse_snow_depth(cell("sss")),
    )


def _day_offset(cells: Sequence[str], header: Sequence[str]) -> int | None:
    """Смещение величин в строке таблицы: ``1`` — строка начинается датой, ``0`` — часом.

    У rp5 две разметки одной и той же таблицы. До 2026-11-05 (проверено живой страницей)
    дата печаталась **отдельной строкой-заголовком суток** (``colspan`` на всю ширину), а
    строки сроков совпадали с заголовком колонок по числу ячеек: ``len(cells) == len(header)``.
    Живая разметка 2026-11-11 (см. ICE-68): дата — первая ячейка первой строки суток
    (``<td class="cl_dt" rowspan="8">``), поэтому такая строка **на одну ячейку длиннее**
    заголовка и величины сдвинуты вправо. Разметка выбирается по числу ячеек, а строка
    первого вида без даты не пускается дальше: домысливать дату нельзя (P7).
    """
    if len(cells) == len(header) + 1:
        return 1 if _DAY_HEADER.search(cells[0]) is not None else None
    if len(cells) == len(header):
        return 0
    return None


def parse_archive_table(
    html: str, *, timezone: tzinfo, default_year: int | None = None
) -> tuple[Rp5Observation, ...]:
    """Разобрать таблицу ``archiveTable`` в наблюдения (время — местное время станции).

    Первая строка таблицы — заголовок колонок, дальше идут сроки: величины берутся по
    именам колонок (``T``, ``Ff``, ``N``, ``WW``/``W1``/``W2``, ``RRR``, ``sss``), а дата
    суток — либо из отдельной строки-заголовка (первая ячейка, ``colspan``: так было до
    2026-11-05), либо из первой ячейки первой строки суток (живая разметка 2026-11-11,
    ICE-68); в обоих случаях год печатается только при его смене и наследуется дальше.
    Строки, не сводящиеся к сетке сроков (служебные и «рваные»), пропускаются, а не
    додумываются (P7); полное отсутствие сроков — :class:`NoDataError`.
    """
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", _table_block(html), re.S)
    header: list[str] | None = None
    columns: dict[str, int] = {}
    day: date | None = None
    year = default_year
    observations: list[Rp5Observation] = []
    for row in rows:
        cells = _cells(row)
        if not cells:
            continue
        if header is None:
            header = cells
            columns = {name: index for index, name in enumerate(header)}
            missing = [name for name in REQUIRED_COLUMNS if name not in columns]
            if missing:
                raise ProviderError(
                    f"в таблице rp5 нет колонок {', '.join(missing)}: "
                    "состав полей источника изменился"
                )
            continue
        if len(cells) == 1:
            day = parse_day_header(cells[0], year=year)
            year = day.year
            continue
        offset = _day_offset(cells, header)
        if offset is None:
            continue
        if offset:
            day = parse_day_header(cells[0], year=year)
            year = day.year
        if day is None:
            continue
        hour_match = _HOUR.match(cells[offset])
        if hour_match is None:
            continue
        moment = datetime.combine(day, time(hour=int(hour_match.group(1)))).replace(tzinfo=timezone)
        observations.append(_observation(moment, columns, cells, offset=offset))
    if not observations:
        raise NoDataError("в таблице rp5 нет ни одного срока наблюдений за запрошенный период")
    return tuple(observations)


def aggregate_hourly(observations: Iterable[Rp5Observation]) -> tuple[HourlyPoint, ...]:
    """Свернуть наблюдения в часовой ряд: несколько сроков одного часа — в один час (FR-06).

    Температура, ветер и облачность усредняются, осадки суммируются, высота снега
    берётся последним сроком часа, тип осадков — общий для часа (дождь и снег в одном
    часе — смешанные). Часы без измерений в ряд не попадают: это пропуск, а не ноль (P7).
    """
    grouped: dict[datetime, list[Rp5Observation]] = {}
    for observation in observations:
        grouped.setdefault(hour_key(observation.time), []).append(observation)
    points: list[HourlyPoint] = []
    for key in sorted(grouped):
        group = sorted(grouped[key], key=lambda item: item.time)
        precip = _sum_or_none(item.precip_kg_m2 for item in group)
        kind = combine_precip_types(item.precip_type for item in group)
        points.append(
            HourlyPoint(
                time_utc=key,
                temp_c=_mean(item.temp_c for item in group),
                wind_ms=_mean(item.wind_ms for item in group),
                cloud_fraction=_mean(item.cloud_fraction for item in group),
                precip_kg_m2=precip,
                precip_type=kind,
                snow_depth_m=_last_value(item.snow_depth_m for item in group),
                snowfall_kg_m2=precip if kind is PrecipType.SNOW else None,
            )
        )
    return tuple(points)


def plan_requests(t_from: date, t_to: date) -> tuple[tuple[date, int], ...]:
    """Разбить период на запросы формы rp5: ``(конец периода, длина в сутках)``.

    Форма принимает ровно 1, 7 или 30 суток, поэтому история длиннее 30 суток
    разбивается на несколько запросов; порядок — от прошлого к настоящему, чтобы ряд
    собирался по возрастанию времени.
    """
    if t_to < t_from:
        raise SeriesError(f"конец периода {t_to.isoformat()} раньше начала {t_from.isoformat()}")
    plan: list[tuple[date, int]] = []
    end = t_to
    while end >= t_from:
        need = (end - t_from).days + 1
        length = MAX_PERIOD_DAYS
        for candidate in PERIODS_DAYS:
            if candidate >= need:
                length = candidate
                break
        plan.append((end, length))
        end = end - timedelta(days=length)
    return tuple(reversed(plan))


# --- прогноз: страница пункта ---------------------------------------------------


@dataclass(frozen=True)
class Rp5Forecast:
    """Один час прогноза rp5: время tz-aware (местное время пункта), величины в СИ.

    Обязательно только время: любая величина может быть ``None`` — это пропуск, а не
    ноль (P7). Тип осадков ``NONE`` означает «явлений погоды нет»: осадки прогноза rp5
    различает описанием, а не кодом ``WW``, как в архиве.
    """

    time: datetime
    temp_c: float | None = None
    wind_ms: float | None = None
    cloud_fraction: float | None = None
    precip_kg_m2: float | None = None
    precip_type: PrecipType = PrecipType.NONE
    snowfall_kg_m2: float | None = None
    humidity_fraction: float | None = None
    pressure_hpa: float | None = None


def parse_forecast_temperature(text: str) -> float | None:
    """Температура воздуха часа, °C: ``«+ 3»`` → 3.0, ``«−4»`` → -4.0; пусто → ``None``.

    Знак rp5 печатает отдельно от цифры (разметка выравнивает его отступом
    ``<span class="otstup">``), а минус бывает знаком минус U+2212: читаются оба знака.
    """
    match = _SIGNED.search(text)
    if match is None:
        return None
    value = float(match.group(2).replace(",", "."))
    return -value if match.group(1) in ("-", "\u2212") else value


def parse_forecast_wind(text: str) -> float | None:
    """Ветер часа, м/с: ``«3»`` → 3.0; «Штиль» → 0.0; пусто → ``None`` (P7)."""
    low = " ".join(text.lower().split())
    if not low:
        return None
    if "штиль" in low or "безветрие" in low:
        return 0.0
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def parse_forecast_cloud(tooltip: str) -> float | None:
    """Доля общей облачности 0…1 из подсказки облачности прогноза rp5 (FR-06, FR-07).

    Общей облачности в таблице прогноза нет: rp5 перечисляет ярусы (нижний, средний,
    верхний) и словесную градацию («Значительная облачность»). Читается наибольший
    ярус — общая облачность не меньше любого из них, поэтому это нижняя оценка;
    градацию в проценты источник не переводит, и домысливать её нельзя (P7).
    «Облаков нет» → 0.0, подсказка без процентов (как и пустая) → пропуск, а не ноль.
    """
    low = " ".join(tooltip.lower().split())
    if NO_CLOUD_PHRASE in low:
        return 0.0
    tiers = [float(item.replace(",", ".")) / 100.0 for item in _PERCENT.findall(low)]
    return max(tiers) if tiers else None


def parse_forecast_humidity(text: str) -> float | None:
    """Относительная влажность часа — доля 0…1: ``«61»`` → 0.61; пусто → ``None`` (P7)."""
    numbers = _numbers(text)
    return numbers[0] / 100.0 if numbers else None


def parse_forecast_pressure(text: str) -> float | None:
    """Давление часа, гПа (≡ мбар): ``«1004»`` → 1004.0; пусто → ``None`` (P7)."""
    numbers = _numbers(text)
    return numbers[0] if numbers else None


def _millimetres(match: re.Match[str] | None, *, snow: bool) -> float | None:
    """Миллиметры воды по составляющей подсказки осадков (``«0.3 см снега»`` → 0.3).

    Осадки rp5 печатает слоем воды: снег переводится в воду по соотношению справки
    (1 мм воды ≈ 10 мм снега), а вариант «дюймы» страницы — в миллиметры.
    """
    if match is None:
        return None
    value = float(match.group(1).replace(",", "."))
    if match.group(2).startswith("дюйм"):
        millimetres = value * MM_PER_INCH
    else:
        millimetres = value * 10.0 if snow else value
    return millimetres / SNOW_WATER_RATIO if snow else millimetres


def parse_forecast_precipitation(tooltip: str) -> float | None:
    """Водный эквивалент осадков часа, кг/м² (≡ мм), из подсказки прогноза rp5 (FR-07).

    Подсказка называет составляющие: ``«Слабый дождь (0.3 мм воды за 1 час)»``,
    ``«Слабый снег с дождём (0.3 см снега и 0.2 мм воды за 1 час)»``, ``«Явления
    погоды отсутствуют»``. Снег и вода складываются в водном эквиваленте («0.3 см
    снега и 0.2 мм воды» → 0.5), «явлений нет» → 0.0, пустая подсказка и подсказка без
    сумм (например, «следы осадков») → пропуск, а не ноль (P7).
    """
    low = " ".join(tooltip.lower().split())
    if not low:
        return None
    if any(phrase in low for phrase in NO_PRECIP_PHRASES):
        return 0.0
    return _sum_or_none(
        (
            _millimetres(_WATER_AMOUNT.search(low), snow=False),
            _millimetres(_SNOW_AMOUNT.search(low), snow=True),
        )
    )


def parse_forecast_snowfall(tooltip: str) -> float | None:
    """Масса снега часа в водном эквиваленте, кг/м²: ``None`` — снега не было или неизвестно.

    Снег подсказка называет отдельной составляющей (``«0.3 см снега»``) — берётся она
    одна. Если снег не назван, но осадки описаны (вода либо «явлений нет»), это ноль
    снега: ряд снега не должен считать такой час пропуском. Незнакомая подсказка —
    пропуск (``None``): пропорцию домысливать нельзя (P7).
    """
    low = " ".join(tooltip.lower().split())
    if not low:
        return None
    snow = _millimetres(_SNOW_AMOUNT.search(low), snow=True)
    if snow is not None:
        return snow
    if any(phrase in low for phrase in NO_PRECIP_PHRASES) or _WATER_AMOUNT.search(low) is not None:
        return 0.0
    return None


def parse_forecast_precip_type(tooltip: str) -> PrecipType:
    """Вид осадков часа по подсказке прогноза: «Явления погоды отсутствуют» → ``NONE``.

    Разбор тот же, что у подписей ``WW``/``W1``/``W2`` архива: дождь и снег вместе —
    смешанные осадки, град без дождя и снега — осадки неизвестного вида (P7).
    """
    low = " ".join(tooltip.lower().split())
    if not low or any(phrase in low for phrase in NO_PRECIP_PHRASES):
        return PrecipType.NONE
    return _classify_phrase(low)


def parse_forecast_day(text: str, *, today: date) -> date | None:
    """Дата суток прогноза (``«Сегодня, вторник, 10 ноября»``) при известной ``today``.

    Год в подписи суток rp5 не печатает: берётся год ``today``, а если день уже прошёл
    (страница смотрит через Новый год) — следующий. ``None`` — подпись без даты
    (сокращённые ячейки, которыми rp5 закрывает сетку) и неразобранная подпись: час без
    даты в ряд не попадает, а не привязывается к произвольным суткам (P7).
    """
    match = _FORECAST_DAY.search(" ".join(text.lower().split()))
    if match is None:
        return None
    month = _month_number(match.group(2))
    if month is None:
        return None
    day = int(match.group(1))
    try:
        moment = date(today.year, month, day)
        if moment < today - timedelta(days=1):
            moment = date(today.year + 1, month, day)
    except ValueError:
        return None
    return moment


def _forecast_block(html: str) -> str:
    """Вырезать подробную таблицу прогноза из страницы пункта (``forecastTable_1_3``).

    Обзорная таблица не читается: её сроки входят в подробную сетку (см. docstring
    модуля). Нет подробной таблицы — понятная ошибка вместо пустого ряда.
    """
    start = html.find(FORECAST_TABLE_ANCHOR)
    if start < 0:
        if FORECAST_COARSE_TABLE_ANCHOR in html:
            raise ProviderError(
                "в ответе rp5 осталась только обзорная таблица прогноза (forecastTable): "
                "разметка источника изменилась"
            )
        raise ProviderError(
            "в ответе rp5 нет таблицы прогноза пункта (forecastTable_1_3): разметка "
            "источника изменилась либо страница пункта названа иначе — rp5 ждёт название "
            "как на своей странице («Погода_в_Москве_(ВДНХ)»); надёжнее задать "
            "options.rp5_page (имя страницы пункта) либо options.town_id (номер пункта "
            "виден в ссылке «XML» на странице пункта)"
        )
    end = html.find("</table>", start)
    if end < 0:
        raise ProviderError(
            "в ответе rp5 таблица прогноза пункта не закрыта: разметка источника изменилась"
        )
    return html[start:end]


def _forecast_cells(row_html: str) -> list[str]:
    """Разметка ячеек строки прогноза: подсказки нужны целиком, поэтому теги не снимаются."""
    return re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row_html, re.S)


def _variant(markup: str, klass: str) -> str:
    """Кусок разметки ячейки с вариантом отображения величин ``klass`` (``t_0``, ``pr_0``…).

    В ячейке прогноза rp5 держит сразу все варианты единиц — видимый и скрытые
    (``display: none``); различаются они классом ``div``. Кусок берётся от нужного
    класса до следующего варианта, поэтому вложенная разметка (иконка с подсказкой)
    остаётся внутри. Варианта нет — пустая строка: величина считается пропуском (P7).
    """
    parts = _FORECAST_VARIANT.split(markup)
    for index in range(1, len(parts), 2):
        if parts[index] == klass:
            return parts[index + 1]
    return ""


def _value(markup: str, klass: str | None = None) -> str:
    """Текст величины ячейки: ``klass`` — нужный вариант единиц (``None`` — вариантов нет).

    Подсказки убираются: их цифры — не величина часа (rp5 печатает в подсказке оценки
    сразу в нескольких единицах и градации облачности).
    """
    fragment = markup if klass is None else _variant(markup, klass)
    return _text(_HINT_ATTRIBUTE.sub(" ", fragment))


def _hint(markup: str, klass: str) -> str:
    """Подсказка варианта отображения: ``cc_0`` — облачность, ``pr_0`` — осадки."""
    match = _FORECAST_TOOLTIP.search(_variant(markup, klass))
    return match.group(1) if match is not None else ""


def _forecast_grid(rows: Sequence[str], *, today: date) -> tuple[list[date], list[int], list[int]]:
    """Сетка прогноза: даты суток, начала групп сроков и часы (местное время пункта).

    Строка суток подписывает сутки, строка сроков — часы (``18 19 … 23 00 …``). Сутки
    набираются по «сбросу» часов (час не больше предыдущего), поэтому переход сетки с
    часа на 3 часа и частичные первые сутки разбираются одинаково; групп сроков должно
    быть не больше, чем подписей суток, иначе разметка изменилась.
    """
    day_cells = _forecast_cells(rows[0])
    days = [parse_forecast_day(_text(cell), today=today) for cell in day_cells]
    hour_cells = _cells(rows[1])
    if not hour_cells or not hour_cells[0].startswith(FORECAST_HOURS_ROW):
        raise ProviderError(
            f"вторая строка таблицы прогноза rp5 не строка сроков ({hour_cells[:1]}): "
            "разметка источника изменилась"
        )
    hours: list[int] = []
    for token in hour_cells[1:-1]:
        if _FORECAST_HOUR.match(token) is None:
            raise ProviderError(
                f"в таблице прогноза rp5 не разобран срок {token!r}: разметка источника изменилась"
            )
        hours.append(int(token))
    starts = [0]
    for index in range(1, len(hours)):
        if hours[index] <= hours[index - 1]:
            starts.append(index)
    if len(starts) > len(days):
        raise ProviderError(
            f"в таблице прогноза rp5 групп сроков {len(starts)}, а подписей суток "
            f"{len(days)}: разметка источника изменилась"
        )
    dated: list[date] = []
    for cell, day in zip(day_cells, days, strict=True):
        if day is None:
            raise ProviderError(
                f"в таблице прогноза rp5 не разобрана подпись суток: {_text(cell)!r}"
            )
        dated.append(day)
    used = dated[: len(starts)]
    if abs((used[0] - today).days) > 1:
        raise ProviderError(
            f"первые сутки прогноза rp5 ({used[0].isoformat()}) не совпали с текущими "
            f"({today.isoformat()}): страница устарела или разметка источника изменилась"
        )
    for earlier, later in zip(used, used[1:], strict=False):
        if (later - earlier).days != 1:
            raise ProviderError(
                f"в таблице прогноза rp5 сутки идут не подряд ({earlier} и {later}): "
                "разметка источника изменилась"
            )
    return used, starts, hours


def _forecast_values(rows: Sequence[str], columns: int) -> dict[str, list[str]]:
    """Разметка ячеек строк величин прогноза по именам (``FORECAST_ROWS``).

    ``columns`` — сколько ячеек должно быть в строке (подпись, сроки, подпись): строка
    другой длины означает смену разметки, а не повод читать ячейки наугад (P7). Строки,
    которых источник не требует (влажность, давление), могут отсутствовать — тогда
    величина каждого часа остаётся пропуском.
    """
    values: dict[str, list[str]] = {}
    for row in rows:
        cells = _forecast_cells(row)
        if not cells:
            continue
        title = _text(cells[0])
        for prefix, name, _ in FORECAST_ROWS:
            if not title.startswith(prefix):
                continue
            if len(cells) != columns:
                raise ProviderError(
                    f"в строке {prefix!r} таблицы прогноза rp5 {len(cells)} ячеек, а сроков "
                    f"{columns - 2}: разметка источника изменилась"
                )
            values[name] = cells
    missing = [
        prefix for prefix, name, required in FORECAST_ROWS if required and name not in values
    ]
    if missing:
        raise ProviderError(
            "в таблице прогноза rp5 нет строк "
            f"{', '.join(repr(item) for item in missing)}: разметка источника изменилась"
        )
    return values


def _forecast(moment: datetime, column: int, values: Mapping[str, Sequence[str]]) -> Rp5Forecast:
    """Собрать час прогноза: величины в СИ, время — местное время пункта (FR-06).

    ``column`` — номер ячейки в строке величин (первая ячейка строки — подпись строки).
    """

    def cell(name: str) -> str:
        """Разметка ячейки строки величин (пусто, если строки в таблице нет)."""
        cells = values.get(name)
        return cells[column] if cells is not None else ""

    precip = _hint(cell("precip"), FORECAST_PRECIP_CLASS)
    return Rp5Forecast(
        time=moment,
        temp_c=parse_forecast_temperature(_value(cell("temperature"), FORECAST_TEMP_CLASS)),
        wind_ms=parse_forecast_wind(_value(cell("wind"), FORECAST_WIND_CLASS)),
        cloud_fraction=parse_forecast_cloud(_hint(cell("cloud"), FORECAST_CLOUD_CLASS)),
        precip_kg_m2=parse_forecast_precipitation(precip),
        precip_type=parse_forecast_precip_type(precip),
        snowfall_kg_m2=parse_forecast_snowfall(precip),
        humidity_fraction=parse_forecast_humidity(_value(cell("humidity"))),
        pressure_hpa=parse_forecast_pressure(_value(cell("pressure"), FORECAST_PRESSURE_CLASS)),
    )


def parse_forecast_table(html: str, *, timezone: tzinfo, today: date) -> tuple[Rp5Forecast, ...]:
    """Разобрать подробную таблицу прогноза в часы (время — местное время пункта).

    Год подписей суток берётся из ``today`` (текущие сутки пункта). Величины читаются по
    метрическим вариантам отображения (``FORECAST_*_CLASS``), облачность и осадки — из
    подсказок; пустые ячейки дают пропуски, а не нули (P7). Нет строк суток или сроков,
    нет обязательной строки величин, разошлась сетка — смена разметки источника.
    """
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", _forecast_block(html), re.S)
    if len(rows) < 2:
        raise ProviderError(
            "в таблице прогноза rp5 нет строк суток и сроков: разметка источника изменилась"
        )
    days, starts, hours = _forecast_grid(rows, today=today)
    values = _forecast_values(rows[2:], len(hours) + 2)
    forecast: list[Rp5Forecast] = []
    for index, start in enumerate(starts):
        stop = starts[index + 1] if index + 1 < len(starts) else len(hours)
        for column in range(start, stop):
            stamp = datetime.combine(days[index], time(hour=hours[column]))
            forecast.append(_forecast(stamp.replace(tzinfo=timezone), column + 1, values))
    return tuple(forecast)


def forecast_to_points(items: Iterable[Rp5Forecast]) -> tuple[HourlyPoint, ...]:
    """Часы прогноза → точки ряда: время в UTC, величины в СИ (FR-06)."""
    return tuple(
        HourlyPoint(
            time_utc=hour_key(item.time),
            temp_c=item.temp_c,
            wind_ms=item.wind_ms,
            cloud_fraction=item.cloud_fraction,
            precip_kg_m2=item.precip_kg_m2,
            precip_type=item.precip_type,
            snowfall_kg_m2=item.snowfall_kg_m2,
            humidity_fraction=item.humidity_fraction,
            pressure_hpa=item.pressure_hpa,
        )
        for item in items
    )


class Rp5Provider:
    """Архив наблюдений rp5.ru по станции и прогноз пункта (FR-03, FR-06, FR-07, FR-37).

    Сеть — только через :class:`~icewizard.providers.http.Fetcher` (в тестах он
    подменяется), сам класс остаётся разбором и арифметикой. Зона станции
    (``timezone``) нужна потому, что таблицы источника в местном времени; по умолчанию
    передаётся общий пояс конфигурации (``general.timezone``). Архив берётся по номеру
    станции ВМО: rp5 перенаправляет его на страницу станции, а период выборки страница
    принимает полями формы ``ArchDate`` / ``pe`` (``_archive_page``). Прогноз берётся со
    страницы пункта: ``page`` — её имя у rp5 (``options.rp5_page``, ``Погода_в_Москве_(ВДНХ)``),
    ``town_id`` — номер пункта из ссылки «XML» его страницы (``options.town_id``), ей
    название пункта не нужно вовсе, либо ``settlement`` — название пункта, из которого имя
    страницы подставляется (годится, если оно уже в том же падеже, что у rp5).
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
        town_id: str | None = None,
        page: str | None = None,
        timezone: str | tzinfo = "UTC",
        options: Mapping[str, Any] | None = None,
        fetcher: Fetcher | None = None,
        clock: Callable[[], datetime] | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str = DEFAULT_USER_AGENT,
        language: str = "ru",
        timezone_offset_hours: float | None = None,
    ) -> None:
        self.id = id
        self.station_code = station_code
        self.settlement = settlement
        self.town_id = town_id
        self.page = page
        self.timezone: tzinfo = resolve_timezone(timezone, offset_hours=timezone_offset_hours)
        self.options: dict[str, Any] = dict(options or {})
        self.language = language
        self._now: Callable[[], datetime] = clock if clock is not None else _utc_now
        station = f", станция ВМО {self.station_code}" if self.station_code else ""
        #: Атрибуция источника для отчёта (FR-37): rp5.ru требует ссылку на пункт.
        entry = attribution(
            "rp5.ru",
            "данные ООО «Расписание Погоды»; ссылка на пункт обязательна, "
            "дальнейшая передача данных не допускается",
            point=station,
        )
        self.attribution = entry.full
        #: Сводка отчёта (ICE-91): имя и условия без станции — она у каждого водоёма своя.
        self.source_short = entry.short
        self._fetcher = (
            fetcher
            if fetcher is not None
            else Fetcher(timeout_s=timeout_s, retries=retries, user_agent=user_agent)
        )
        #: Адрес страницы архива по номеру станции: находится перенаправлением и не меняется.
        self._archive_pages: dict[str, str] = {}

    def fetch_archive(self, point: ProviderPoint, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Архив наблюдений станции за интервал ``[t_from, t_to]`` в СИ и UTC (FR-06)."""
        station = point.station_code or self.station_code
        if not station:
            raise SeriesError("архив rp5 требует номер станции ВМО (station_code, FR-03)")
        start, end = to_utc(t_from), to_utc(t_to)
        if end < start:
            raise SeriesError(
                f"конец интервала {end.isoformat()} раньше начала {start.isoformat()}"
            )
        observations: list[Rp5Observation] = []
        for period_end, days in plan_requests(
            start.astimezone(self.timezone).date(), end.astimezone(self.timezone).date()
        ):
            html = self._fetch_table(station, period_end, days)
            observations.extend(
                parse_archive_table(html, timezone=self.timezone, default_year=period_end.year)
            )
        inside = [item for item in observations if start <= to_utc(item.time) <= end]
        points = aggregate_hourly(inside)
        if not points:
            raise NoDataError(
                f"rp5 не отдал наблюдений станции {station} "
                f"за {start.isoformat()}…{end.isoformat()}"
            )
        return HourlySeries.from_points(
            points,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.ARCHIVE,
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз на ``hours`` часов вперёд от текущего часа, в СИ и UTC (FR-06, FR-07).

        Окно — от текущего часа включительно до ``start + hours`` включительно (как у
        других источников). Пункт берётся из точки запроса (``settlement``) и перекрывает
        название пункта в записи источника (FR-03); имя страницы (``options.rp5_page``) и
        номер пункта (``options.town_id``) относятся к самой записи и работают без названия.
        Подробная таблица прогноза даёт около 6 суток, поэтому более широкое окно
        обрезается по её последнему сроку, а отсутствие часов в окне — :class:`NoDataError`.
        """
        if hours < 1:
            raise SeriesError(f"прогноз запрашивается минимум на час, получено {hours!r}")
        settlement = point.settlement or self.settlement
        if self.town_id is None and self.page is None and not settlement:
            raise SeriesError(
                "прогноз rp5 требует пункт: задайте settlement в точке запроса или в записи "
                "источника (FR-03), options.town_id — номер пункта со страницы rp5.ru — "
                "или options.rp5_page — имя её страницы"
            )
        start = hour_key(self._now())
        end = start + HOUR * hours
        html = self._fetch_forecast_page(settlement)
        forecast = parse_forecast_table(
            html, timezone=self.timezone, today=start.astimezone(self.timezone).date()
        )
        inside = tuple(
            item for item in forecast_to_points(forecast) if start <= item.time_utc <= end
        )
        if not inside:
            raise NoDataError(
                f"rp5 не отдал часов прогноза пункта {self._place(settlement)} "
                f"за {start.isoformat()}…{end.isoformat()}"
            )
        return HourlySeries.from_points(
            inside,
            source=f"{self.attribution}, пункт {self._place(settlement)}",
            source_short=self.source_short,
            kind=SeriesKind.FORECAST,
        )

    def _place(self, settlement: str | None) -> str:
        """Как назвать пункт в сообщениях: название пункта, иначе его страница, иначе номер."""
        if settlement:
            return settlement
        return self.page if self.page else f"id {self.town_id}"

    def _page_name(self, settlement: str | None) -> str:
        """Имя страницы пункта: из ``options.rp5_page``, иначе ``Погода_в_<название пункта>``.

        Подсказка из названия пункта годится лишь тогда, когда оно уже записано так, как
        rp5 назвал страницу (в предложном падеже: ``Погода_в_Москве_(ВДНХ)``); падеж
        источник не угадывает — при другом написании надёжнее ``options.rp5_page`` или
        ``options.town_id`` (P7).
        """
        if self.page:
            return self.page
        return f"{FORECAST_PAGE_PREFIX}{settlement}".replace(" ", "_")

    def _fetch_forecast_page(self, settlement: str | None) -> str:
        """Скачать страницу пункта с подробной таблицей прогноза.

        Страница берётся, по убыванию надёжности: по номеру пункта (``town_id`` — rp5 сам
        приводит его к названию), по имени страницы из ``options.rp5_page``
        (``Погода_в_Москве_(ВДНХ)``) либо из названия пункта: rp5 составляет его по-русски в
        предложном падеже, и название с другим падежом отдаёт пустую страницу без таблицы —
        поэтому пункт записывают так, как он назван на rp5.ru.
        """
        if self.town_id is not None:
            url = f"{TOWN_URL}?id={quote(self.town_id)}"
        else:
            # Скобки rp5 ждёт в адресе как есть (``Погода_в_Москве_(ВДНХ)``), поэтому
            # кодируется только кириллица.
            url = f"{FORECAST_URL}{quote(self._page_name(settlement), safe='_()')}"
        return self._fetcher.text("GET", url, headers=dict(REQUEST_HEADERS), encoding="utf-8")

    def _fetch_table(self, station: str, period_end: date, days: int) -> str:
        """Скачать страницу архива с таблицей за период, оканчивающийся ``period_end``.

        Запрос идёт на страницу станции (``_archive_page``): поля формы — ``ArchDate``
        (конечная дата периода) и ``pe`` (длина выборки в сутках: 1, 7 или 30).
        """
        url = self._archive_page(station)
        data = {"ArchDate": period_end.strftime("%d.%m.%Y"), "pe": str(days)}
        headers = dict(REQUEST_HEADERS)
        headers["Referer"] = url
        return self._fetcher.text("POST", url, data=data, headers=headers, encoding="utf-8")

    def _archive_page(self, station: str) -> str:
        """Адрес страницы архива станции: по номеру ВМО rp5 перенаправляет на её страницу.

        ``archive.php?wmo_id=…`` отвечает 301 в «человеческий» адрес страницы станции
        (``/Архив_погоды_в_Москве_(ВДНХ)``), а при перенаправлении тело POST теряется (301
        переводит запрос в GET) — поэтому выборку периода надо отправлять уже на найденный
        адрес: поля формы ``ArchDate`` и ``pe`` принимает сама страница станции (проверено
        живой страницей 2026-11-11: она отдаёт ровно запрошенные сутки). Адрес станции не
        меняется, поэтому он запоминается на время работы источника — лишних обращений нет
        (R-7). Если перенаправления нет (например, номера ВМО не существует), остаётся
        исходный адрес: ответ без таблицы архива превратится в понятную ошибку разбора.
        """
        cached = self._archive_pages.get(station)
        if cached is not None:
            return cached
        url = f"{ARCHIVE_URL}?wmo_id={station}&lang={self.language}"
        headers = dict(REQUEST_HEADERS)
        headers["Referer"] = url
        page = self._fetcher.request("GET", url, headers=headers).url or url
        self._archive_pages[station] = page
        return page


def _optional_str(value: object) -> str | None:
    """Необязательная строка из параметра конфигурации (``None`` остаётся ``None``)."""
    return None if value is None else str(value)


def _optional_float(value: object) -> float | None:
    """Необязательное число из параметра конфигурации (``None`` остаётся ``None``)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ProviderError(f"ожидалось число, получено {value!r}")
    try:
        return float(value)
    except ValueError as exc:
        raise ProviderError(f"ожидалось число, получено {value!r}") from exc


def create_rp5_provider(*args: Any, **params: Any) -> Rp5Provider:
    """Фабрика для реестра: взять из записи ``providers[]`` нужные источнику поля.

    Позиционных аргументов у фабрики нет (``*args`` принимается ради совместимости с
    :data:`~icewizard.providers.ProviderFactory`): конфигурация передаёт параметры
    записи по именам. Архив rp5 привязан к станции (``station_code``), прогноз — к
    пункту: ``settlement`` (название, как в отчёте) плюс, по надобности,
    ``options.rp5_page`` (имя страницы пункта у rp5 — в предложном падеже) или
    ``options.town_id`` (номер пункта с его страницы). Координаты записи источник не
    использует. Свободные ``options`` передаются как есть и расплющиваются в параметры
    записи (``Config.build_provider``); ``options.timezone`` переопределяет общий пояс
    конфигурации, ``options.timezone_offset_hours`` — запасной фиксированный сдвиг там,
    где базы зон IANA нет (Windows без ``tzdata``).
    """
    del args
    provider_id = params.get("id")
    if not provider_id:
        raise ProviderError("запись providers[] без id: источник rp5 создать нельзя")
    options = params.get("options")
    return Rp5Provider(
        id=str(provider_id),
        station_code=_optional_str(params.get("station_code") or params.get("archive_code")),
        settlement=_optional_str(params.get("settlement")),
        town_id=_optional_str(params.get("town_id")),
        page=_optional_str(params.get(RP5_PAGE_OPTION)),
        timezone=params.get("timezone", "UTC"),
        timezone_offset_hours=_optional_float(params.get("timezone_offset_hours")),
        options=options,
        timeout_s=float(params.get("timeout_s", DEFAULT_TIMEOUT_S)),
        retries=int(params.get("retries", DEFAULT_RETRIES)),
    )


register_provider(PROVIDER_TYPE, create_rp5_provider)
