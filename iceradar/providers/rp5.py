"""Источник rp5.ru: архив наблюдений метеостанции (FR-06, FR-07, FR-10, FR-37).

Способ получения архива установлен эмпирически 2026-11-05 (риск R-1). Кнопка
«Выбрать в файл GZ (архив)» обращается к ``https://rp5.ru/responses/reFileSynop.php``
(параметры ``wmo_id``, ``a_date1``, ``a_date2``, ``f_ed3``…``f_ed5``, ``f_pe``,
``f_pe1``, ``lng_id``), но на автоматический запрос сервер отвечает
``Error #FS001-0`` — файловая выгрузка закрыта. Поэтому архив берётся из
**серверной таблицы** той же страницы станции:

    POST https://rp5.ru/archive.php?wmo_id=<ВМО>&lang=ru
    wmo_id=<ВМО>&ArchDate=<ДД.ММ.ГГГГ>&pe=<1|7|30>

``ArchDate`` — конец периода, ``pe`` — его длина в сутках (значения формы);
ответ — страница с таблицей ``archiveTable``: сроки в **местном времени станции**
и величины в единицах русского интерфейса: ``T`` (°C), ``DD``/``Ff``/``ff10``/``ff3``
(м/с), ``N`` (проценты и октанты), ``RRR`` (мм за срок), ``sss`` (см),
``WW``/``W1``/``W2`` (вид осадков) — это ровно состав FR-07.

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

Прогноз rp5 — отдельная задача (ICE-26: страница пункта), поэтому
:meth:`Rp5Provider.fetch_forecast` сообщает о нереализованности, а прогноз берётся
у взаимозаменяемого источника (``met-no``/``open-meteo``, FR-03).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import register_provider
from .base import (
    HourlyPoint,
    HourlySeries,
    NoDataError,
    PrecipType,
    ProviderError,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    hour_key,
    to_utc,
)
from .http import DEFAULT_RETRIES, DEFAULT_TIMEOUT_S, DEFAULT_USER_AGENT, Fetcher

#: Строка ``providers[].type`` для этого источника (ключ в реестре провайдеров).
PROVIDER_TYPE = "rp5"

#: Страница станции: таблица архива приходит в ответе на POST с полями формы.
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

#: Слова вида осадков в подписях rp5 (``WW``/``W1``/``W2``).
SNOW_WORDS: tuple[str, ...] = ("снег", "крупа")
RAIN_WORDS: tuple[str, ...] = ("дождь", "ливень", "морось", "гроз")

#: Разделители диапазонов в подписях облачности (обычный дефис, короткое и длинное тире).
DASHES = "-\u2013\u2014"

_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
_TABLE_ANCHOR = 'id="archiveTable"'
_DAY_HEADER = re.compile(r"(?:(\d{4})\s*г\.\s*)?(\d{1,2})\s+([а-яё]+)")
_HOUR = re.compile(r"^\s*(\d{1,2})\b")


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
    if "облаков нет" in low or "безоблачно" in low:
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
    if ("ледян" in low or "переохлажд" in low) and ("дождь" in low or "ливень" in low):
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


def combine_precip_types(kinds: Iterable[PrecipType]) -> PrecipType:
    """Вид осадков по нескольким подписям: дождь и снег вместе — смешанные осадки."""
    seen = {kind for kind in kinds if kind is not PrecipType.NONE}
    if not seen:
        return PrecipType.NONE
    rain_and_snow = seen & {PrecipType.RAIN, PrecipType.SNOW}
    if PrecipType.MIXED in seen or rain_and_snow == {PrecipType.RAIN, PrecipType.SNOW}:
        # Смешанные осадки рядом с дождём или снегом остаются смешанными, а вот град
        # рядом с ними вида не образует: это уже «осадки неизвестного вида» (P7).
        other = seen - {PrecipType.MIXED, PrecipType.RAIN, PrecipType.SNOW}
        return PrecipType.UNKNOWN if other else PrecipType.MIXED
    if len(seen) == 1:
        return seen.pop()
    return PrecipType.UNKNOWN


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


def _cells(row_html: str) -> list[str]:
    """Текст ячеек строки таблицы: без разметки, без ``&nbsp;``, с одиночными пробелами."""
    cells: list[str] = []
    for raw in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row_html, re.S):
        text = re.sub(r"<[^>]+>", " ", raw).replace("&nbsp;", " ").replace("\xa0", " ")
        cells.append(" ".join(text.split()))
    return cells


def _cell_reader(columns: Mapping[str, int], cells: Sequence[str]) -> Callable[[str], str]:
    """Доступ к ячейке по имени колонки (``columns`` строится из заголовка таблицы)."""

    def cell(name: str) -> str:
        return cells[columns[name]]

    return cell


def _observation(
    moment: datetime, columns: Mapping[str, int], cells: Sequence[str]
) -> Rp5Observation:
    """Собрать наблюдение строки таблицы: величины в СИ, время — местное время станции."""
    cell = _cell_reader(columns, cells)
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


def parse_archive_table(
    html: str, *, timezone: tzinfo, default_year: int | None = None
) -> tuple[Rp5Observation, ...]:
    """Разобрать таблицу ``archiveTable`` в наблюдения (время — местное время станции).

    Первая строка таблицы — заголовок колонок, строки с одной ячейкой — заголовки
    суток, остальные строки — сроки: первая ячейка — час, величины — по колонкам
    (``T``, ``Ff``, ``N``, ``WW``/``W1``/``W2``, ``RRR``, ``sss``). Строки, не
    сводящиеся к сетке сроков (служебные и «рваные»), пропускаются, а не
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
        if day is None or len(cells) != len(header):
            continue
        hour_match = _HOUR.match(cells[0])
        if hour_match is None:
            continue
        moment = datetime.combine(day, time(hour=int(hour_match.group(1)))).replace(tzinfo=timezone)
        observations.append(_observation(moment, columns, cells))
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


class Rp5Provider:
    """Архив наблюдений rp5.ru по номеру станции ВМО (FR-03, FR-06, FR-07, FR-37).

    Сеть — только через :class:`~iceradar.providers.http.Fetcher` (в тестах он
    подменяется), сам класс остаётся разбором и арифметикой. Зона станции
    (``timezone``) нужна потому, что таблица источника в местном времени; по умолчанию
    передаётся общий пояс конфигурации (``general.timezone``).
    """

    #: Тип источника в реестре (``providers[].type``); атрибут экземпляра — так требует
    #: протокол :class:`~iceradar.providers.base.WeatherProvider` (FR-03).
    type: str = PROVIDER_TYPE

    def __init__(
        self,
        *,
        id: str,
        station_code: str | None = None,
        settlement: str | None = None,
        timezone: str | tzinfo = "UTC",
        options: Mapping[str, Any] | None = None,
        fetcher: Fetcher | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str = DEFAULT_USER_AGENT,
        language: str = "ru",
        timezone_offset_hours: float | None = None,
    ) -> None:
        self.id = id
        self.station_code = station_code
        self.settlement = settlement
        self.timezone: tzinfo = resolve_timezone(timezone, offset_hours=timezone_offset_hours)
        self.options: dict[str, Any] = dict(options or {})
        self.language = language
        station = f", станция ВМО {self.station_code}" if self.station_code else ""
        #: Атрибуция источника для отчёта (FR-37): rp5.ru требует ссылку на пункт.
        self.attribution = (
            f"rp5.ru{station} — данные ООО «Расписание Погоды»; "
            "ссылка на пункт обязательна, дальнейшая передача данных не допускается"
        )
        self._fetcher = (
            fetcher
            if fetcher is not None
            else Fetcher(timeout_s=timeout_s, retries=retries, user_agent=user_agent)
        )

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
        return HourlySeries.from_points(points, source=self.attribution, kind=SeriesKind.ARCHIVE)

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз rp5 не реализован: страница пункта требует отдельного разбора (ICE-26).

        Слой источников заменяем (FR-03), поэтому прогноз берётся у ``met-no`` или
        ``open-meteo`` — на них же разрешена email-рассылка (R-2).
        """
        raise ProviderError(
            "прогноз rp5 не реализован: страница пункта требует отдельного разбора; "
            "выберите источник прогноза met-no или open-meteo"
        )

    def _fetch_table(self, station: str, period_end: date, days: int) -> str:
        """Скачать страницу архива с таблицей за период, оканчивающийся ``period_end``."""
        url = f"{ARCHIVE_URL}?wmo_id={station}&lang={self.language}"
        data = {"wmo_id": station, "ArchDate": period_end.strftime("%d.%m.%Y"), "pe": str(days)}
        headers = dict(REQUEST_HEADERS)
        headers["Referer"] = url
        return self._fetcher.text("POST", url, data=data, headers=headers, encoding="utf-8")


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
    :data:`~iceradar.providers.ProviderFactory`): конфигурация передаёт параметры
    записи по именам. Архив rp5 привязан к станции (``station_code``), координаты
    записи источник не использует: они нужны прогнозу, который появится отдельной
    задачей (ICE-26). Свободные ``options`` передаются как есть; ``options.timezone``
    переопределяет общий пояс конфигурации, ``options.timezone_offset_hours`` —
    запасной фиксированный сдвиг там, где базы зон IANA нет (Windows без ``tzdata``).
    """
    del args
    provider_id = params.get("id")
    if not provider_id:
        raise ProviderError("запись providers[] без id: источник rp5 создать нельзя")
    return Rp5Provider(
        id=str(provider_id),
        station_code=_optional_str(params.get("station_code") or params.get("archive_code")),
        settlement=_optional_str(params.get("settlement")),
        timezone=params.get("timezone", "UTC"),
        timezone_offset_hours=_optional_float(params.get("timezone_offset_hours")),
        options=params.get("options"),
        timeout_s=float(params.get("timeout_s", DEFAULT_TIMEOUT_S)),
        retries=int(params.get("retries", DEFAULT_RETRIES)),
    )


register_provider(PROVIDER_TYPE, create_rp5_provider)
