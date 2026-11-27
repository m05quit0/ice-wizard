"""Ранжирование водоёмов по пригодности (1.4.E, FR-24…FR-27).

Модуль — шаг конвейера 1.8.F перед отчётом: он не ходит в сеть и не читает файлы
(P2), а принимает уже посчитанные ряды (часовые данные и состояния льда) вместе с
параметрами разделов ``ranking``, ``data`` и ``snow``. Порядок работы задан
FR-24…FR-26:

1. **Целевой момент** (FR-24): ``last`` — последний час ряда (последние сутки
   прогноза), ``+Nd`` — через N суток от начала прогноза, ``date:ГГГГ-ММ-ДД`` —
   конкретная дата в поясе локации; толщина берётся в найденный час.
2. **Жёсткие фильтры** (FR-25): лёд ниже порога, ``snow_blocked`` (FR-23),
   недостаточное покрытие данными, активное таяние за последние сутки, оттепель в
   целевом окне. Локация не попадает в рейтинг, но остаётся в отчёте вместе с
   причиной (:attr:`RankingEntry.exclusions`) — молча она не исчезает.
3. **Сортировка** (FR-26): толщина льда по убыванию, тай-брейкеры — меньше масса
   снега, меньше ATDD в окне, больше морозных часов, меньше риск-флагов
   ``hazards``, затем ``location_id`` (устойчивый порядок при полном равенстве).

**Целевое окно** — отрезок ряда от начала прогноза
(:attr:`RankingInput.forecast_from`) до последнего часа ряда: в нём считаются
ATDD, морозные и тёплые часы, и на нём же проверяется отсечка снега (FR-23 «в
целевом окне»). Если начало прогноза не задано, окном считается весь ряд.
«Последние сутки» для FR-25 — это 24 часа, заканчивающиеся целевым часом
(:data:`THAWING_WINDOW_HOURS`): при более коротком ряде берётся весь ряд.

Сутки разбивки (:attr:`RankingEntry.h_ice_daily_m`) и разбор ``date:`` —
календарные в поясе локации (:func:`local_zone`), а не UTC: сутки у водоёма
кончаются в его полночь, и отчёт, график и выгрузки обязаны считать их одинаково.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
from enum import Enum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .providers.base import HourlyPoint, HourlySeries, hour_key
from .snow import DEFAULT_MAX_DEPTH_M, SNOW_CUTOFFS
from .state import StatePoint, StateSeries
from .units import SECONDS_PER_HOUR, atdd_k_s, k_s_to_c_day, m_to_cm, m_to_mm

__all__ = [
    "DEFAULT_COMFORTABLE_ICE_M",
    "DEFAULT_MIN_COVERAGE",
    "DEFAULT_MIN_ICE_M",
    "DEFAULT_SNOW_CUTOFF",
    "DEFAULT_TARGET_DAY",
    "EXCLUSION_COVERAGE_LOW",
    "EXCLUSION_ICE_BELOW_MIN",
    "EXCLUSION_NO_DATA",
    "EXCLUSION_NO_ICE",
    "EXCLUSION_THAWING_NOW",
    "EXCLUSION_THAW_IN_FORECAST",
    "SNOW_BLOCKED",
    "TARGET_DAY_PATTERN",
    "THAWING_WINDOW_HOURS",
    "WARNING_ICE_BELOW_COMFORTABLE",
    "WARNING_MELT_24H",
    "WARNING_THAW_IN_FORECAST",
    "Ranking",
    "RankingEntry",
    "RankingError",
    "RankingInput",
    "RankingNote",
    "RankingParams",
    "RankingStatus",
    "RankingThresholds",
    "TargetDay",
    "TargetKind",
    "local_zone",
    "rank_locations",
    "sort_key",
    "target_index",
]

# --- Значения по умолчанию (разделы ``ranking``/``safety``/``data`` конфига, 1.6) --

#: Целевой момент по умолчанию: последние сутки прогноза (FR-24).
DEFAULT_TARGET_DAY = "last"

#: Разбор ``ranking.target_day``: ``last``, ``+Nd`` или ``date:ГГГГ-ММ-ДД`` (1.6, FR-24).
TARGET_DAY_PATTERN = re.compile(r"^(?:last|\+(\d+)d|date:(\d{4}-\d{2}-\d{2}))$")

#: Длина окна «активное таяние в последние 24 ч» (FR-25), ч.
THAWING_WINDOW_HOURS = 24

#: Порог пригодности по толщине льда ``safety.min_ice_m`` (FR-25), м.
DEFAULT_MIN_ICE_M = 0.07

#: Комфортная толщина льда ``safety.comfortable_ice_m`` (FR-39), м.
DEFAULT_COMFORTABLE_ICE_M = 0.10

#: Минимальная доля заполненных часов ряда ``data.min_coverage`` (FR-25).
DEFAULT_MIN_COVERAGE = 0.9

#: Поведение при снеге глубже отсечки ``snow.cutoff`` по умолчанию: вне рейтинга (FR-23).
DEFAULT_SNOW_CUTOFF = "exclude"


# --- Коды причин и предупреждений (FR-25, FR-27, FR-39) -----------------------
# Коды машинные: отчёт и CLI сопоставляют их с расшифровкой, тесты — с поведением,
# а текст готовится здесь, чтобы формулировка была одна на весь продукт.

#: Данных за период нет — считать нечего.
EXCLUSION_NO_DATA = "no_data"

#: Льда к целевому моменту нет: покров растаял.
EXCLUSION_NO_ICE = "no_ice"

#: Толщина ниже ``safety.min_ice_m`` (FR-25).
EXCLUSION_ICE_BELOW_MIN = "ice_below_min"

#: Снег глубже ``snow.max_depth_m``: исключение или пометка — по ``snow.cutoff`` (FR-23).
SNOW_BLOCKED = "snow_blocked"

#: Покрытие ряда ниже ``data.min_coverage`` (FR-25).
EXCLUSION_COVERAGE_LOW = "coverage_low"

#: Активное таяние за последние сутки, ``ranking.exclude_thawing: true`` (FR-25).
EXCLUSION_THAWING_NOW = "thawing_now"

#: Оттепель в целевом окне, ``ranking.exclude_above_zero: true`` (FR-25).
EXCLUSION_THAW_IN_FORECAST = "thaw_in_forecast"

#: Лёд выше безопасного порога, но ниже комфортного — предупреждение (FR-39, 1.10).
WARNING_ICE_BELOW_COMFORTABLE = "ice_below_comfortable"

#: То же таяние, но без исключения из рейтинга (FR-39).
WARNING_MELT_24H = "melt_24h"

#: Та же оттепель, но без исключения из рейтинга (FR-39).
WARNING_THAW_IN_FORECAST = "thaw_in_forecast"

_TEXT_NO_DATA = "данных за период нет: расчёт невозможен"
_TEXT_NO_ICE = "льда нет: покров растаял к целевому моменту"
_TEXT_THAWING_NOW = "в последние 24 ч шло таяние (поток тепла вниз)"
_TEXT_THAW = "в целевом окне была оттепель (T_air > 0 °C)"


# --- Целевой день (FR-24) -----------------------------------------------------


class RankingError(ValueError):
    """Ранжирование невозможно: ряд и целевой день не согласованы (код возврата 3)."""


class RankingStatus(str, Enum):
    """Статус локации в отчёте (FR-27)."""

    OK = "OK"
    WARN = "WARN"
    EXCLUDED = "EXCLUDED"


class TargetKind(str, Enum):
    """Вид целевого дня (FR-24)."""

    LAST = "last"
    OFFSET = "offset"
    DATE = "date"


def _format_error(value: str) -> str:
    """Текст ошибки разбора целевого дня — общий для конфига и CLI."""
    return f"формат {value!r} не поддержан; ожидается last, +Nd или date:ГГГГ-ММ-ДД"


@dataclass(frozen=True)
class TargetDay:
    """Разобранный ``ranking.target_day`` (FR-24).

    Разбор живёт здесь, а схема конфигурации пользуется им же: правило
    «``last`` | ``+Nd`` | ``date:ГГГГ-ММ-ДД``» описано ровно один раз.
    """

    kind: TargetKind
    days: int = 0
    """Сколько суток от начала прогноза (только для :attr:`TargetKind.OFFSET`)."""

    day: date | None = None
    """Календарная дата в поясе локации (только для :attr:`TargetKind.DATE`)."""

    @classmethod
    def parse(cls, value: str) -> TargetDay:
        """Разобрать запись из конфига; неизвестный формат — :class:`RankingError`."""
        text = value.strip()
        match = TARGET_DAY_PATTERN.match(text)
        if match is None:
            raise RankingError(_format_error(text))
        offset, day_text = match.groups()
        if offset is not None:
            return cls(kind=TargetKind.OFFSET, days=int(offset))
        if day_text is not None:
            try:
                return cls(kind=TargetKind.DATE, day=date.fromisoformat(day_text))
            except ValueError as error:
                raise RankingError(_format_error(text)) from error
        return cls(kind=TargetKind.LAST)

    def __str__(self) -> str:
        """Каноническая запись: та же, что принимает конфиг."""
        if self.kind is TargetKind.OFFSET:
            return f"+{self.days}d"
        if self.kind is TargetKind.DATE and self.day is not None:
            return f"date:{self.day.isoformat()}"
        return DEFAULT_TARGET_DAY


# --- Пояс локации -------------------------------------------------------------


def local_zone(name: str | None) -> tzinfo:
    """Пояс локации по имени IANA; нет базы зон — UTC (NFR-5, NFR-8).

    Сутки отчёта календарные, поэтому их границы надо на что-то опереть: пояс
    берётся из ``locations[].timezone`` (он же ``LocationMeta.timezone``). В
    Windows без пакета ``tzdata`` базы зон может не быть вовсе — тогда сутки
    считаются по UTC, то есть ровно так, как отчёт и печатает время: выдумывать
    местное смещение вслепую нельзя (P7), а падать из-за окружения — тем более.
    """
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# --- Параметры, пороги и вход ранжирования ------------------------------------


@dataclass(frozen=True)
class RankingParams:
    """Раздел ``ranking`` плюс покрытие и отсечка снега из других разделов (FR-23…FR-25).

    Пороги толщины сюда не входят: они задаются по локации
    (:class:`RankingThresholds`, наследование — ``config.Thresholds``, ICE-34), а
    здесь только то, что одинаково для всего прогона.
    """

    target_day: str = DEFAULT_TARGET_DAY
    exclude_thawing: bool = False
    exclude_above_zero: bool = False
    min_coverage: float = DEFAULT_MIN_COVERAGE
    snow_cutoff: str = DEFAULT_SNOW_CUTOFF

    def __post_init__(self) -> None:
        TargetDay.parse(self.target_day)
        if self.snow_cutoff not in SNOW_CUTOFFS:
            known = ", ".join(sorted(SNOW_CUTOFFS))
            raise RankingError(f"snow.cutoff = {self.snow_cutoff!r}: ожидается {known}")

    @property
    def target(self) -> TargetDay:
        """Разобранный целевой день (FR-24)."""
        return TargetDay.parse(self.target_day)


@dataclass(frozen=True)
class RankingThresholds:
    """Пороги локации для ранжирования (1.6, ICE-34).

    Значения приходят из ``safety``/``snow`` с переопределением в
    ``locations[].thresholds`` — сборка уже сделана :class:`icewizard.config.Thresholds`.
    """

    min_ice_m: float = DEFAULT_MIN_ICE_M
    comfortable_ice_m: float = DEFAULT_COMFORTABLE_ICE_M
    snow_max_m: float = DEFAULT_MAX_DEPTH_M


@dataclass(frozen=True)
class RankingNote:
    """Причина исключения (FR-25) или предупреждение (FR-39) — с готовым текстом."""

    code: str
    """Машинный код (``ice_below_min``, ``snow_blocked``, …): по нему строится расшифровка."""

    text: str
    """Текст для отчёта; имя локации добавляет вызывающий (``Озеро X — лёд 4.1 см …``)."""

    def __str__(self) -> str:
        """Текстовое представление совпадает с текстом отчёта."""
        return self.text


@dataclass(frozen=True)
class RankingInput:
    """Прогон одной локации: часовой ряд, ряд состояний льда и пороги (FR-24…FR-27).

    ``series`` и ``states`` — один и тот же отрезок времени: состояния получены
    :func:`icewizard.state.integrate` по этому ряду, поэтому индексы часов и точек
    совпадают (проверяется при сборке). ``forecast_from`` — момент стыка архива и
    прогноза: он задаёт целевое окно; ``None`` — окном считается весь ряд.
    """

    location_id: str
    name: str
    series: HourlySeries
    states: StateSeries
    thresholds: RankingThresholds = field(default_factory=RankingThresholds)
    hazards: tuple[str, ...] = ()
    """Риск-флаги локации из конфига (родники, ключи, течение) — тай-брейкер FR-26."""

    forecast_from: datetime | None = None
    """Первый час прогноза, UTC; ``None`` — начало прогноза неизвестно (весь ряд — окно)."""

    timezone: str = "UTC"
    """Пояс локации (``locations[].timezone``): в нём считаются сутки разбивки.

    Сутки — календарные в поясе водоёма, а не UTC: в поясе владельца сутки
    кончаются в его полночь, и «лёд на конец суток» — это про неё (FR-24…FR-27).
    """

    def __post_init__(self) -> None:
        if len(self.series.points) != self.states.steps:
            raise RankingError(
                f"{self.location_id}: в ряду данных {len(self.series.points)} ч, "
                f"в ряду состояний {self.states.steps} — ряды обязаны совпадать по индексам"
            )
        if self.forecast_from is not None:
            object.__setattr__(self, "forecast_from", hour_key(self.forecast_from))


# --- Строка и итог ранжирования -----------------------------------------------


@dataclass(frozen=True)
class RankingEntry:
    """Строка отчёта: место, толщина, снег, статус и причина исключения (FR-27)."""

    location_id: str
    name: str
    status: RankingStatus
    h_ice_m: float
    """Толщина льда в целевой момент, м (факт расчёта — не поток ``q_w_m2``)."""

    target_index: int
    """Индекс целевого часа в ряду (``-1``… при отсутствии данных)."""

    target_time: datetime | None
    """Момент целевого часа, UTC; ``None`` — данных нет и момента тоже."""

    h_ice_daily_m: tuple[tuple[date, float], ...] = ()
    """Толщина льда на конец каждых суток целевого окна (FR-27: «по суткам прогноза»).

    Сутки — календарные в поясе локации (:attr:`timezone`), а не UTC: ровно те же,
    что в суточной разбивке отчёта и на графике, поэтому столбцы ``+N`` и сутки
    отчёта не разъезжаются даже у водоёма с поясом, отличным от UTC. Суток без
    единого часа с температурой здесь нет (ICE-90): расчёт по ним не шёл, и
    величина суток была бы перенесённой с прошлых суток.
    """

    timezone: str = "UTC"
    """Пояс локации (``locations[].timezone``): в нём считаются сутки разбивки."""

    dh_24h_m: float | None = None

    """Прирост льда за последние сутки до целевого момента, м; ``None`` — ряда не хватило."""

    h_ice_start_m: float | None = None
    """Толщина льда на начало целевого окна, м — колонка «Лёд сегодня» (FR-27).

    Это последний час архива перед прогнозом: «сегодня» для прогона. ``None`` —
    окно начинается с первого часа ряда (прогон по одному архиву), и толщины
    «до окна» в ряду просто нет.
    """

    m_snow_kg_m2: float = 0.0
    h_snow_m: float = 0.0
    slush: bool = False
    """Слой в целевой момент был снежурой — пропитан водой (1.8.E п.9).

    Снежура — снег, утопивший лёд (или лёгший в воду, если льда нет): поры заняты
    водой, и она держит тот же объём, что занимал сухой слой, поэтому толщина слоя
    считается по плотности сухой упаковки, а плотность и теплопроводность — по
    плотности снежуры (``snow.slush_density_kg_m3``). Одним числом ``h_snow_m``
    состояние слоя не описывается, поэтому флаг стоит рядом с толщиной: он говорит о
    том же моменте и о том же слое. График помечает такие сутки заливкой
    (:attr:`snow_level_m`), и подпись у края дорожки называет то же, что и линия (P1).
    """

    coverage: float = 0.0
    atdd_c_day: float = 0.0
    """Градусо-сутки оттепели в целевом окне, °C·сут (тай-брейкер FR-26)."""

    frost_hours: int = 0
    """Часы с ``T_air < 0`` в целевом окне (тай-брейкер FR-26)."""

    hazards: tuple[str, ...] = ()
    warnings: tuple[RankingNote, ...] = ()
    """Предупреждения FR-39: оттепель и таяние без исключения, лёд ниже комфорта, флаг снега."""

    exclusions: tuple[RankingNote, ...] = ()
    """Причины исключения из рейтинга (FR-25); пусто — локация в рейтинге."""

    rank: int | None = None
    """Место в рейтинге с 1; ``None`` у исключённых локаций."""

    @property
    def is_ranked(self) -> bool:
        """Попала ли локация в рейтинг (причин исключения нет)."""
        return not self.exclusions

    @property
    def exclusion(self) -> RankingNote | None:
        """Первая причина исключения — та, что показывает консольный отчёт (1.10)."""
        return self.exclusions[0] if self.exclusions else None

    @property
    def h_ice_mm(self) -> float:
        """Толщина льда в целевой момент, мм."""
        return m_to_mm(self.h_ice_m)

    def ice_on(self, day: date) -> float | None:
        """Толщина льда на конец суток ``day`` в поясе локации; ``None`` — таких суток нет."""
        for item, value in self.h_ice_daily_m:
            if item == day:
                return value
        return None

    @property
    def target_day(self) -> date | None:
        """Сутки целевого момента в поясе локации (FR-24); ``None`` — момента нет."""
        if self.target_time is None:
            return None
        return self.target_time.astimezone(local_zone(self.timezone)).date()

    @property
    def slush_in_water(self) -> bool:
        """Слой в целевой момент лежит в воде: пропитан водой, а льда под ним нет (1.8.E п.9).

        Так выглядят сутки, где под мокрым слоем льда нет: замер «льда нет»
        (``ice_thickness_m: 0``, 1.6) ставит слой в воду, и он стоит там, пока его час
        не посчитан, — пропуск часа состояния не меняет (ICE-90). Первый посчитанный
        час решает место заново: морозный морозит воду пор в тонкий лёд (п.9), а тёплый
        сносит слой — со льдом и без него снега не бывает (п.5).
        """
        return self.slush and self.h_ice_m <= 0.0

    @property
    def snow_level_m(self) -> float:
        """Уровень слоя в целевой момент со знаком: ``-h_snow_m`` — слой лежит в воде.

        Та же величина, что и в суточной разбивке (``DailyBreakdown.snow_level_m``), и
        то же правило: знак ставит место слоя, а не его состояние. Подпись у правого края
        дорожки берёт уровень отсюда, потому что числа в ней — из целевого момента (P2):
        иначе подпись называла бы час суток, а стояла бы на другом.
        """
        return -self.h_snow_m if self.slush_in_water else self.h_snow_m


@dataclass(frozen=True)
class Ranking:
    """Итог ранжирования: места и исключённые локации (FR-24…FR-27)."""

    target_day: str
    ranked: tuple[RankingEntry, ...] = ()
    excluded: tuple[RankingEntry, ...] = ()

    @property
    def entries(self) -> tuple[RankingEntry, ...]:
        """Все локации в порядке отчёта: сначала рейтинг, затем исключённые (1.10)."""
        return self.ranked + self.excluded

    @property
    def best(self) -> RankingEntry | None:
        """Первое место рейтинга; ``None`` — в рейтинге никого не осталось."""
        return self.ranked[0] if self.ranked else None

    @property
    def warning_lines(self) -> tuple[str, ...]:
        """Строки «имя: текст» по всем предупреждениям прогона (FR-32, FR-39)."""
        return tuple(
            f"{entry.name}: {note.text}" for entry in self.entries for note in entry.warnings
        )

    @property
    def exclusion_lines(self) -> tuple[str, ...]:
        """Строки «имя — причина» по исключённым локациям — раздел «ИСКЛЮЧЕНЫ» (FR-25, 1.10)."""
        return tuple(
            f"{entry.name} — {note.text}" for entry in self.excluded for note in entry.exclusions
        )


# --- Алгоритм -----------------------------------------------------------------


def target_index(
    hours: Sequence[HourlyPoint],
    target_day: str | TargetDay,
    *,
    forecast_from: datetime | None = None,
    timezone: str | None = None,
) -> int:
    """Индекс целевого часа ряда (FR-24).

    * ``last`` — последний час ряда (для ряда «архив + прогноз» это конец прогноза);
    * ``+Nd`` — первый час не раньше «начала прогноза + N суток»; если прогноз
      короче, берётся последний час (отчёт при этом показывает фактический момент,
      поэтому подмена не остаётся незамеченной);
    * ``date:ГГГГ-ММ-ДД`` — последний час этих суток в поясе локации; даты нет в
      ряду — :class:`RankingError` с покрытым интервалом: это уже ошибка настроек,
      а не причина исключения локации.

    ``forecast_from`` — начало прогноза, от которого отсчитывается ``+Nd``; без
    него отсчёт идёт от первого часа ряда. ``timezone`` — пояс локации
    (:func:`local_zone`): сутки те же, что в суточной разбивке отчёта, поэтому
    ``date:`` выбирает тот же день, что читатель видит в столбцах и на графике.
    """
    if not hours:
        raise RankingError("ряд пуст: целевой момент не определить")
    zone = local_zone(timezone)
    target = TargetDay.parse(target_day) if isinstance(target_day, str) else target_day
    if target.kind is TargetKind.LAST:
        return len(hours) - 1
    if target.kind is TargetKind.OFFSET:
        start = hour_key(forecast_from) if forecast_from is not None else hours[0].time_utc
        moment = start + timedelta(days=target.days)
        for index, hour in enumerate(hours):
            if hour.time_utc >= moment:
                return index
        return len(hours) - 1
    if target.day is None:
        raise RankingError("целевой день вида date: собран без даты")
    matching = [
        index
        for index, hour in enumerate(hours)
        if hour.time_utc.astimezone(zone).date() == target.day
    ]
    if not matching:
        first = hours[0].time_utc.astimezone(zone).date()
        last = hours[-1].time_utc.astimezone(zone).date()
        raise RankingError(
            f"в ряду нет часов за {target.day.isoformat()}: ряд покрывает "
            f"{first.isoformat()}…{last.isoformat()} ({timezone or 'UTC'})"
        )
    return matching[-1]


def sort_key(entry: RankingEntry) -> tuple[float, float, float, int, int, str]:
    """Ключ порядка FR-26: толщина, снег, ATDD, морозные часы, риск-флаги, ``id``.

    Читается как «кто выше»: толщина по убыванию (знак минус), масса снега и ATDD —
    по возрастанию, морозные часы — по убыванию, число ``hazards`` — по возрастанию.
    Последний элемент — ``location_id``: при полном равенстве порядок всё равно
    устойчив и воспроизводим (NFR-8).

    Пригодность в ключ не входит (ICE-105): она отвечает на другой вопрос — можно ли
    кататься — и считается по порогам своей локации (FR-25), поэтому место может
    поставить непригодную локацию выше пригодной. Это не ошибка порядка, а его
    правило: место занимает толщина льда, а пригодность суток читают по заливке клетки
    картинки мест (ICE-104).
    """
    return (
        -entry.h_ice_m,
        entry.m_snow_kg_m2,
        entry.atdd_c_day,
        -entry.frost_hours,
        len(entry.hazards),
        entry.location_id,
    )


def rank_locations(
    locations: Iterable[RankingInput], *, params: RankingParams | None = None
) -> Ranking:
    """Отфильтровать и отсортировать локации (FR-24…FR-27).

    Каждая локация получает статус (``OK`` / ``WARN`` / ``EXCLUDED``), место в
    рейтинге или причину исключения. Порядок результата: рейтинг по FR-26, затем
    исключённые — в порядке входа (порядке конфигурации), как их печатает
    консольный отчёт 1.10.
    """
    active = params if params is not None else RankingParams()
    target = active.target
    entries = [_evaluate(item, active, target) for item in locations]
    ranked = sorted((entry for entry in entries if entry.is_ranked), key=sort_key)
    numbered = tuple(
        replace(entry, rank=position) for position, entry in enumerate(ranked, start=1)
    )
    excluded = tuple(entry for entry in entries if not entry.is_ranked)
    return Ranking(target_day=active.target_day, ranked=numbered, excluded=excluded)


# --- Вспомогательные расчёты окна ----------------------------------------------


@dataclass(frozen=True)
class _WindowMetrics:
    """Сводка целевого окна: тепло, мороз, оттепель и снег (FR-23, FR-26)."""

    atdd_c_day: float
    frost_hours: int
    thaw_hours: int
    h_snow_max_m: float


def _window_metrics(hours: Sequence[HourlyPoint], points: Sequence[StatePoint]) -> _WindowMetrics:
    """Посчитать то, что FR-23 и FR-26 берут «в окне»: ATDD, мороз, оттепель, снег.

    Пропуски температуры не идут ни в ATDD, ни в счёт часов (P7): подменять их нулём
    нельзя. Снег берётся максимумом за окно — отсечка FR-23 срабатывает на любом часе.
    """
    temps: list[float] = []
    for hour in hours:
        if hour.temp_c is not None:
            temps.append(hour.temp_c)
    return _WindowMetrics(
        atdd_c_day=k_s_to_c_day(atdd_k_s(temps, SECONDS_PER_HOUR)),
        frost_hours=sum(1 for temp in temps if temp < 0.0),
        thaw_hours=sum(1 for temp in temps if temp > 0.0),
        h_snow_max_m=max((point.h_snow_m for point in points), default=0.0),
    )


def _window_start(hours: Sequence[HourlyPoint], forecast_from: datetime | None) -> int:
    """Индекс начала целевого окна: первый час не раньше начала прогноза (FR-23, FR-26).

    Без начала прогноза окном считается весь ряд (архив + прогноз целиком).
    """
    if forecast_from is None:
        return 0
    for index, hour in enumerate(hours):
        if hour.time_utc >= forecast_from:
            return index
    return len(hours) - 1


def _daily_ice(
    hours: Sequence[HourlyPoint],
    points: Sequence[StatePoint],
    start: int,
    *,
    timezone: str = "UTC",
) -> tuple[tuple[date, float], ...]:
    """Толщина льда на конец каждых суток целевого окна (FR-27, колонки «+1 … +7»).

    Сутки — календарные в поясе локации (``timezone``), как и вся суточная
    разбивка отчёта: столбцы таблицы, сутки ``md``/``csv``/``json`` и график
    обязаны говорить про одни и те же сутки. Часы идут по возрастанию времени,
    поэтому последнее значение суток и есть итог суток. Часов без данных в списке
    нет вовсе: у пропуска берётся соседний час, а не выдуманный ноль (P7). Суток,
    в которых не нашлось ни одного часа с температурой, в списке тоже нет
    (ICE-90): расчёт по ним не шёл, величина суток была бы перенесённой, и отчёт
    показывал бы сутки прогноза, которых в ряду не было. Правило то же, что у
    разбивки отчёта (:func:`icewizard.report.model._daily_breakdown`), поэтому
    сутки ``+N`` и сутки отчёта не разъезжаются (``_check_daily_scale``).
    """
    zone = local_zone(timezone)
    daily: dict[date, float] = {}
    computed: set[date] = set()
    for index in range(start, len(points)):
        day = hours[index].time_utc.astimezone(zone).date()
        daily[day] = points[index].h_ice_m
        if hours[index].has_temp:
            computed.add(day)
    return tuple((day, value) for day, value in daily.items() if day in computed)


def _cm(value_m: float) -> str:
    """Толщина в сантиметрах для текста отчёта: внутри СИ, см — только в строке (P1)."""
    return f"{m_to_cm(value_m):.1f} см"


# --- Строка отчёта -------------------------------------------------------------


def _evaluate(item: RankingInput, params: RankingParams, target: TargetDay) -> RankingEntry:
    """Посчитать целевые величины, применить фильтры и собрать строку отчёта (FR-24…FR-27)."""
    hours = item.series.points
    thresholds = item.thresholds
    coverage = item.series.coverage
    if not hours or item.states.steps == 0:
        return RankingEntry(
            location_id=item.location_id,
            name=item.name,
            status=RankingStatus.EXCLUDED,
            h_ice_m=0.0,
            target_index=0,
            target_time=None,
            timezone=item.timezone,
            coverage=coverage,
            hazards=item.hazards,
            exclusions=(RankingNote(EXCLUSION_NO_DATA, _TEXT_NO_DATA),),
        )
    points = item.states.points
    index = target_index(
        hours, target, forecast_from=item.forecast_from, timezone=item.timezone
    )
    point = points[index]
    window_from = _window_start(hours, item.forecast_from)
    filter_from = min(window_from, index)
    metrics = _window_metrics(hours[filter_from : index + 1], points[filter_from : index + 1])
    melt_24h = any(
        hour.q_w_m2 > 0.0 and not hour.gap
        for hour in points[max(0, index - THAWING_WINDOW_HOURS + 1) : index + 1]
    )
    dh_24h = (
        point.h_ice_m - points[index - THAWING_WINDOW_HOURS].h_ice_m
        if index >= THAWING_WINDOW_HOURS
        else None
    )
    exclusions: list[RankingNote] = []
    warnings: list[RankingNote] = []
    if point.h_ice_m <= 0.0:
        exclusions.append(RankingNote(EXCLUSION_NO_ICE, _TEXT_NO_ICE))
    elif point.h_ice_m < thresholds.min_ice_m:
        exclusions.append(
            RankingNote(
                EXCLUSION_ICE_BELOW_MIN,
                f"лёд {_cm(point.h_ice_m)} < порога {_cm(thresholds.min_ice_m)}",
            )
        )
    if not item.series.coverage_ok(params.min_coverage):
        exclusions.append(
            RankingNote(
                EXCLUSION_COVERAGE_LOW,
                f"покрытие данными {coverage:.0%} < {params.min_coverage:.0%}",
            )
        )
    if metrics.h_snow_max_m > thresholds.snow_max_m:
        snow_note = RankingNote(
            SNOW_BLOCKED,
            f"снег {_cm(metrics.h_snow_max_m)} глубже отсечки {_cm(thresholds.snow_max_m)}",
        )
        if params.snow_cutoff == "exclude":
            exclusions.append(snow_note)
        else:
            warnings.append(snow_note)
    if melt_24h:
        if params.exclude_thawing:
            exclusions.append(RankingNote(EXCLUSION_THAWING_NOW, _TEXT_THAWING_NOW))
        else:
            warnings.append(RankingNote(WARNING_MELT_24H, _TEXT_THAWING_NOW))
    if metrics.thaw_hours:
        if params.exclude_above_zero:
            exclusions.append(RankingNote(EXCLUSION_THAW_IN_FORECAST, _TEXT_THAW))
        else:
            warnings.append(RankingNote(WARNING_THAW_IN_FORECAST, _TEXT_THAW))
    if thresholds.min_ice_m <= point.h_ice_m < thresholds.comfortable_ice_m:
        warnings.append(
            RankingNote(
                WARNING_ICE_BELOW_COMFORTABLE,
                f"лёд {_cm(point.h_ice_m)} ниже комфорта {_cm(thresholds.comfortable_ice_m)}",
            )
        )
    if exclusions:
        status = RankingStatus.EXCLUDED
    elif warnings:
        status = RankingStatus.WARN
    else:
        status = RankingStatus.OK
    return RankingEntry(
        location_id=item.location_id,
        name=item.name,
        status=status,
        h_ice_m=point.h_ice_m,
        target_index=index,
        target_time=hours[index].time_utc,
        h_ice_daily_m=_daily_ice(hours, points, window_from, timezone=item.timezone),
        timezone=item.timezone,
        dh_24h_m=dh_24h,
        h_ice_start_m=points[window_from - 1].h_ice_m if window_from > 0 else None,
        m_snow_kg_m2=point.m_snow_kg_m2,
        h_snow_m=point.h_snow_m,
        slush=point.slush,
        coverage=coverage,
        atdd_c_day=metrics.atdd_c_day,
        frost_hours=metrics.frost_hours,
        hazards=item.hazards,
        warnings=tuple(warnings),
        exclusions=tuple(exclusions),
    )
