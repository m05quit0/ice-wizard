"""Данные отчёта: паспорт локации, сутки и сборка (FR-27, FR-32, FR-37).

Отчёт — шаг конвейера 1.8.G между ранжированием (ICE-42) и доставкой
(FR-29…FR-31, ICE-44). Здесь собираются *данные* отчёта, а вёрстка живёт в
:mod:`iceradar.report.console`, :mod:`~iceradar.report.markdown`,
:mod:`~iceradar.report.csv_out` и :mod:`~iceradar.report.json_out`. Модуль чистый
(P2): ни сети, ни файлов — на выходе структуры, а не текст.

Что откуда берётся (FR-27, FR-32):

* строка ранжирования (:class:`~iceradar.ranking.RankingEntry`) — место, статус,
  толщина в целевом моменте, прирост за сутки, снег и причины;
* сутки отчёта (:class:`DailyBreakdown`) — толщина из ``h_ice_daily_m``, снег из
  ряда состояний, минимум/средняя температура и ATDD из часового ряда
  (пропуски не подменяются нулём, P7);
* паспорт локации (:class:`LocationMeta`) — то, что задано конфигом: точка
  источника, атрибуция (FR-37) и происхождение начального состояния (FR-32);
* коридор эмпирических методов (:class:`ModelCorridor`) — толщина в том же
  целевом моменте, но посчитанная пресетами ``stefan``/``ashton``/``ajne``:
  ряды пресетов считает конвейер, отчёт берёт из них значение целевого часа
  (ICE-50, решение Q7).

Порядок строк — порядок отчёта 1.10: рейтинг по FR-26, затем исключённые в
порядке конфигурации (:func:`build_report` переносит его из :class:`Ranking`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..models import PRESET_MODELS
from ..providers.base import HourlySeries
from ..ranking import Ranking, RankingEntry, RankingThresholds
from ..state import StateSeries
from ..units import SECONDS_PER_HOUR, atdd_k_s, k_s_to_c_day, m_to_cm
from .texts import target_day_note

_T = TypeVar("_T")

__all__ = [
    "MAX_DAY_COLUMNS",
    "NAME_WIDTH",
    "STATUS_WIDTH",
    "DailyBreakdown",
    "LocationMeta",
    "LocationReport",
    "ModelCorridor",
    "Report",
    "ReportError",
    "as_local",
    "build_location_report",
    "build_report",
    "cm_text",
    "cm_value",
    "day_columns",
    "iso_moment",
    "moment_pair",
    "number_text",
    "thresholds_line",
]

#: Сколько столбцов суток показывает таблица: больше — уже не таблица, а лента.
#: Целевые сутки в наборе остаются всегда (FR-24), остальные берутся равномерно.
MAX_DAY_COLUMNS = 7

#: Ширина столбца с названием водоёма в консольной таблице, символов.
NAME_WIDTH = 24

#: Ширина столбца «Статус» в консольной таблице, символов.
STATUS_WIDTH = 22

#: Прочерк для величины, которой в ряду нет (P7: не ноль и не выдумка).
DASH = "—"

#: Часов в сутках UTC: сутки отчёта — календарные, а не «последние 24 ч».
HOURS_PER_DAY = 24


class ReportError(ValueError):
    """Отчёт не собирается: данные прогона не согласованы (внутренняя ошибка)."""


@dataclass(frozen=True)
class LocationMeta:
    """Паспорт локации для отчёта (FR-32, FR-37) — то, что задаётся конфигом.

    Собирает его вызывающий (CLI): провайдер и точка данных известны до расчёта,
    а ``initial_state`` — это происхождение начального состояния, о котором
    отчёт обязан сказать (замер / температура воды / авто-старт).
    """

    location_id: str
    name: str
    timezone: str = "UTC"
    provider_id: str = ""
    provider_type: str = ""
    point: str = ""
    """Подпись точки данных: пункт, номер станции или координаты (FR-03, FR-37)."""

    archive_attribution: str = ""
    """Атрибуция архива для отчёта (FR-37): источник, лицензия, ссылка."""

    forecast_attribution: str = ""
    """Атрибуция прогноза (FR-37); пусто — прогноза в прогоне не было."""

    initial_state: str = ""
    """Происхождение начального состояния: «замер 2024-12-01 (8 см)», «авто: …»."""


@dataclass(frozen=True)
class DailyBreakdown:
    """Сутки отчёта (FR-32): толщина, снег и температура за сутки UTC."""

    day: date
    h_ice_m: float
    """Толщина льда на конец суток, м — то же значение, что в ``h_ice_daily_m``."""

    dh_m: float | None
    """Прирост за сутки, м; ``None`` — предыдущей толщины в ряду нет."""

    m_snow_kg_m2: float
    h_snow_m: float
    temp_min_c: float | None
    temp_avg_c: float | None
    atdd_c_day: float
    """Градусо-сутки оттепели за сутки, °C·сут — по часам, что есть в ряду (P7)."""

    hours: int = 0
    """Сколько часов суток нашлось в ряду: меньше 24 — были пропуски (FR-10)."""

    @property
    def gaps(self) -> int:
        """Сколько часов суток в ряду отсутствует."""
        return HOURS_PER_DAY - self.hours


@dataclass(frozen=True)
class ModelCorridor:
    """Коридор эмпирических методов: та же толщина, но посчитанная пресетами (ICE-50).

    Зачем: ядро (``energy``) учитывает ветер, облачность и снег, а пресеты
    ``stefan``/``ashton``/``ajne`` — грубее. Их разброс показывает, насколько
    расчёт зависит от выбора модели (решение Q7): ядро — это расчёт, коридор —
    мера осторожности. Величины — толщина в *том же* целевом моменте, что у
    строки ранжирования: сравнивать разные часы нельзя.
    """

    values: tuple[tuple[str, float], ...]
    """Имя пресета → толщина в целевом моменте, м; порядок — ``models.PRESET_MODELS``."""

    @property
    def low_m(self) -> float:
        """Нижняя граница коридора, м: минимум по пресетам."""
        return min(value for _, value in self.values)

    @property
    def high_m(self) -> float:
        """Верхняя граница коридора, м: максимум по пресетам."""
        return max(value for _, value in self.values)

    @property
    def spread_m(self) -> float:
        """Размах коридора, м: ``high - low``."""
        return self.high_m - self.low_m

    @property
    def range_text(self) -> str:
        """Коридор строкой: ``4.2…6.8 см``; совпадение пресетов — одно значение."""
        if self.low_m == self.high_m:
            return cm_text(self.low_m)
        return f"{cm_value(self.low_m)}…{cm_text(self.high_m)}"

    @property
    def models_text(self) -> str:
        """Пресеты с их толщинами: ``stefan 5.1 см, ashton 3.4 см, ajne 4.2 см``."""
        return ", ".join(f"{name} {cm_text(value)}" for name, value in self.values)


@dataclass(frozen=True)
class LocationReport:
    """Всё, что отчёт знает о локации: результат ранжирования, паспорт и сутки.

    ``entry`` приходит из :mod:`iceradar.ranking` (FR-27), ``meta`` — из конфига
    (FR-32, FR-37), а ``daily`` и качество ряда считает
    :func:`build_location_report` по тому же ряду, что видела модель.
    """

    entry: RankingEntry
    meta: LocationMeta
    daily: tuple[DailyBreakdown, ...] = ()
    hours: int = 0
    """Сколько часов в часовом ряду прогона (FR-10)."""

    coverage: float = 0.0
    gap_hours: int = 0
    """Часов интервала, которых нет в ряду вовсе; вместе с ``no_temp_hours`` даёт все
    часы, которых не хватило расчёту (FR-10, P7)."""

    no_temp_hours: int = 0
    seams: tuple[datetime, ...] = ()
    first_utc: datetime | None = None
    last_utc: datetime | None = None
    forecast_from: datetime | None = None
    corridor: ModelCorridor | None = None
    """Коридор эмпирических методов в целевом моменте (ICE-50); ``None`` — считать не из чего."""

    @property
    def location_id(self) -> str:
        """Идентификатор локации из конфига."""
        return self.meta.location_id

    @property
    def name(self) -> str:
        """Название водоёма для отчёта."""
        return self.meta.name

    @property
    def rank_text(self) -> str:
        """Место в рейтинге; у исключённой локации места нет — прочерк."""
        return DASH if self.entry.rank is None else str(self.entry.rank)

    @property
    def target_text(self) -> str:
        """Целевой момент локации: UTC и местное время точки (FR-32)."""
        if self.entry.target_time is None:
            return f"целевого момента нет ({DASH})"
        return moment_pair(self.entry.target_time, self.meta.timezone)

    @property
    def data_text(self) -> str:
        """Качество ряда: часы, покрытие, пропуски, часы без температуры."""
        parts = [f"{self.hours} ч", f"покрытие {self.coverage:.0%}"]
        if self.gap_hours:
            parts.append(f"пропусков {self.gap_hours}")
        if self.no_temp_hours:
            parts.append(f"без температуры {self.no_temp_hours} ч")
        return ", ".join(parts)

    @property
    def seam_text(self) -> str:
        """Часы стыка архива и прогноза (FR-10); пусто — стыка не было."""
        if not self.seams:
            return ""
        moments = ", ".join(moment_pair(moment, self.meta.timezone) for moment in self.seams)
        return f"стык архива и прогноза: {moments}"

    @property
    def corridor_text(self) -> str:
        """Коридор эмпирических методов строкой для ``md`` (ICE-50); пусто — коридора нет."""
        if self.corridor is None:
            return ""
        return f"{self.corridor.range_text} ({self.corridor.models_text})"


@dataclass(frozen=True)
class Report:
    """Отчёт целиком (FR-32): параметры прогона и строки в порядке отчёта 1.10."""

    generated_at: datetime
    """Момент расчёта, UTC; инъектируется, а не берётся из «сейчас» (NFR-8)."""

    model: str
    step_seconds: float
    target_day: str
    thresholds: RankingThresholds
    locations: tuple[LocationReport, ...]
    """Строки в порядке отчёта: рейтинг по FR-26, затем исключённые (1.10)."""

    model_params: Mapping[str, float] = field(default_factory=dict)
    """Параметры модели из конфига — отчёт обязан их назвать (FR-32)."""

    def __post_init__(self) -> None:
        _check_order(self.locations)

    @property
    def ranked(self) -> tuple[LocationReport, ...]:
        """Локации рейтинга, по возрастанию места."""
        return tuple(item for item in self.locations if item.entry.rank is not None)

    @property
    def excluded(self) -> tuple[LocationReport, ...]:
        """Исключённые локации в порядке конфигурации (FR-25)."""
        return tuple(item for item in self.locations if item.entry.rank is None)

    @property
    def best(self) -> LocationReport | None:
        """Первое место рейтинга; ``None`` — в рейтинге никого не осталось."""
        ranked = self.ranked
        return ranked[0] if ranked else None

    @property
    def warning_lines(self) -> tuple[str, ...]:
        """Строки «имя: текст» по предупреждениям FR-39."""
        return tuple(
            f"{item.name}: {note.text}" for item in self.locations for note in item.entry.warnings
        )

    @property
    def exclusion_lines(self) -> tuple[str, ...]:
        """Строки «имя — причина» по исключённым локациям (FR-25, 1.10)."""
        return tuple(
            f"{item.name} — {note.text}" for item in self.excluded for note in item.entry.exclusions
        )

    @property
    def step_hours(self) -> float:
        """Шаг расчёта в часах (FR-32: «шаг: 1 ч»)."""
        return self.step_seconds / SECONDS_PER_HOUR

    @property
    def target_text(self) -> str:
        """Целевой момент словами: «last — последние сутки прогноза» (FR-24)."""
        return f"{self.target_day} — {target_day_note(self.target_day)}"

    @property
    def archive_attributions(self) -> tuple[str, ...]:
        """Уникальные атрибуции архивов прогона (FR-37), в порядке отчёта."""
        return _unique(item.meta.archive_attribution for item in self.locations)

    @property
    def forecast_attributions(self) -> tuple[str, ...]:
        """Уникальные атрибуции прогнозов прогона (FR-37)."""
        return _unique(item.meta.forecast_attribution for item in self.locations)

    def common_timezone(self) -> str | None:
        """Пояс, общий для всех локаций (FR-32); ``None`` — пояса разные."""
        return _common(item.meta.timezone for item in self.locations)

    def common_target_time(self) -> datetime | None:
        """Целевой момент, общий для всех локаций; ``None`` — моменты разные."""
        return _common(item.entry.target_time for item in self.locations)

    def window_text(self) -> str | None:
        """Целевое окно, общее для всех локаций (FR-23); ``None`` — окна разные.

        Окно — от начала прогноза (или первого часа ряда) до последнего часа:
        именно по нему считаются ATDD, морозные часы и отсечка снега (ICE-42).
        """
        firsts = {item.forecast_from or item.first_utc for item in self.locations}
        lasts = {item.last_utc for item in self.locations}
        if len(firsts) != 1 or len(lasts) != 1:
            return None
        start, end = firsts.pop(), lasts.pop()
        if start is None or end is None:
            return None
        days = (end.date() - start.date()).days + 1
        return f"{moment_pair(start)} … {moment_pair(end)} ({days} сут)"


# --- Форматирование величин (P1: внутри СИ, см — только в строке) --------------


def cm_value(value_m: float) -> str:
    """Толщина в сантиметрах без единицы — для ячеек таблицы."""
    return f"{m_to_cm(value_m):.1f}"


def cm_text(value_m: float) -> str:
    """Толщина в сантиметрах с единицей — «8.4 см» (человекочитаемые форматы)."""
    return f"{cm_value(value_m)} см"


def number_text(value: float) -> str:
    """Число для машинных форматов: шесть значащих цифр, без хвостовых нулей.

    Шесть цифр хватает и миллиметрам (``0.084``), и градусо-суткам; формат один
    для ``csv`` и ``json``, поэтому выгрузки сравнимы между собой.
    """
    return f"{value:.6g}"


def thresholds_line(thresholds: RankingThresholds) -> str:
    """Строка порогов для шапки (FR-39): по ней читатель понимает статусы."""
    return (
        f"катание ≥ {cm_value(thresholds.min_ice_m)} см, "
        f"комфорт ≥ {cm_value(thresholds.comfortable_ice_m)} см, "
        f"отсечка снега > {cm_value(thresholds.snow_max_m)} см"
    )


def as_local(moment: datetime, tz_name: str | None) -> tuple[datetime, str] | None:
    """Местное время точки и подпись пояса (FR-32).``None`` — пояса нет в базе.

    Базы зон IANA в Windows может не быть (``tzdata``), поэтому отсутствие зоны —
    не ошибка отчёта: он покажет UTC и не соврёт про местное время (NFR-5).
    """
    if not tz_name:
        return None
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    local = moment.astimezone(zone)
    label = local.tzname() or tz_name
    return local, label


def moment_pair(moment: datetime, tz_name: str | None = None) -> str:
    """Момент «UTC и локальное время точки» (FR-32): ``06:00 UTC (09:00 MSK)``.

    Когда пояс — UTC или его нет в базе, остаётся одно значение в UTC: дублировать
    одно и то же время в отчёте незачем.
    """
    base = f"{moment:%Y-%m-%d %H:%M} UTC"
    local = as_local(moment, tz_name)
    if local is None or local[1] == "UTC":
        return base
    return f"{base} ({local[0]:%Y-%m-%d %H:%M} {local[1]})"


def iso_moment(moment: datetime) -> str:
    """Момент машинного формата: ISO-8601 в UTC (``csv``/``json``, FR-30)."""
    return moment.astimezone(timezone.utc).isoformat()


def day_columns(
    days: Sequence[date], target: date | None, *, max_columns: int = MAX_DAY_COLUMNS
) -> tuple[int, ...]:
    """Индексы суток для столбцов таблицы (FR-27: «толщина по суткам прогноза»).

    Суток в окне бывает много (прогон ``history`` — месяцы), поэтому набор
    ограничен: берутся первые и последние сутки с равномерным шагом, а целевые
    сутки (FR-24) — всегда. Набор и порядок детерминированы (NFR-8).
    """
    total = len(days)
    if total <= max_columns or max_columns < 3:
        return tuple(range(total))
    slots = max_columns - 2
    picked = {round(index * (total - 1) / slots) for index in range(slots + 1)}
    picked.add(days.index(target) if target is not None and target in days else total - 1)
    return tuple(sorted(picked))


# --- Сборка -------------------------------------------------------------------


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    """Уникальные непустые строки в порядке появления (атрибуция FR-37)."""
    seen: dict[str, None] = {}
    for value in values:
        if value:
            seen.setdefault(value, None)
    return tuple(seen)


def _common(values: Iterable[_T]) -> _T | None:
    """Единственное значение набора; ``None`` — значения разные или набора нет."""
    items = tuple(values)
    if not items:
        return None
    first = items[0]
    return first if all(item == first for item in items) else None


def _check_order(locations: Sequence[LocationReport]) -> None:
    """Проверить порядок отчёта: рейтинг с 1 по N, затем исключённые (1.10).

    Порядок задаёт :func:`build_report` по :class:`~iceradar.ranking.Ranking`;
    проверка ловит ошибку сборки на месте, а не в вёрстке (fail fast).
    """
    ranks = [item.entry.rank for item in locations if item.entry.rank is not None]
    if ranks != list(range(1, len(ranks) + 1)):
        raise ReportError(f"места в отчёте должны идти подряд с 1, получено {ranks}")
    ranked = [item.entry.rank is not None for item in locations]
    if ranked != sorted(ranked, reverse=True):
        raise ReportError("исключённые локации обязаны идти после рейтинга (1.10)")


def _daily_breakdown(
    days: Sequence[tuple[date, float]],
    series: HourlySeries,
    states: StateSeries,
    start_h_ice_m: float | None,
) -> tuple[DailyBreakdown, ...]:
    """Собрать сутки отчёта по ряду и состояниям (FR-27, FR-32).

    Сутки берутся те же, что посчитало ранжирование (``entry.h_ice_daily_m``),
    поэтому столбцы «+N» таблицы и разбивка в ``md`` не разъезжаются. Температура
    суток — по часам, что есть в ряду: пропуски не подменяются нулём (P7), и
    ``hours < 24`` показывает, что сутки неполные.
    """
    by_day: dict[date, list[int]] = {}
    for index, hour in enumerate(series.points):
        by_day.setdefault(hour.time_utc.date(), []).append(index)
    rows: list[DailyBreakdown] = []
    previous = start_h_ice_m
    for day, h_ice_m in days:
        indexes = by_day.get(day, [])
        temps = [
            float(temp) for index in indexes if (temp := series.points[index].temp_c) is not None
        ]
        snow_index = indexes[-1] if indexes else None
        rows.append(
            DailyBreakdown(
                day=day,
                h_ice_m=h_ice_m,
                dh_m=None if previous is None else h_ice_m - previous,
                m_snow_kg_m2=0.0 if snow_index is None else states.points[snow_index].m_snow_kg_m2,
                h_snow_m=0.0 if snow_index is None else states.points[snow_index].h_snow_m,
                temp_min_c=min(temps) if temps else None,
                temp_avg_c=sum(temps) / len(temps) if temps else None,
                atdd_c_day=k_s_to_c_day(atdd_k_s(temps, SECONDS_PER_HOUR)),
                hours=len(indexes),
            )
        )
        previous = h_ice_m
    return tuple(rows)


def build_location_report(
    meta: LocationMeta,
    *,
    series: HourlySeries,
    states: StateSeries,
    entry: RankingEntry,
    forecast_from: datetime | None = None,
    corridor_states: Mapping[str, StateSeries] | None = None,
) -> LocationReport:
    """Собрать строку отчёта по локации (FR-27, FR-32, FR-37).

    ``series`` и ``states`` — тот же отрезок времени, что ушёл в ранжирование:
    индексы часов и точек обязаны совпадать, иначе отчёт показал бы чужие числа.
    ``corridor_states`` — ряды пресетов по тому же отрезку (ICE-50): коридор
    берётся из них, а не считается здесь, потому что модели считает конвейер.
    """
    if len(series.points) != states.steps:
        raise ReportError(
            f"{meta.location_id}: в ряду данных {len(series.points)} ч, "
            f"в ряду состояний {states.steps} — ряды обязаны совпадать по индексам"
        )
    return LocationReport(
        entry=entry,
        meta=meta,
        daily=_daily_breakdown(entry.h_ice_daily_m, series, states, entry.h_ice_start_m),
        hours=series.hours,
        coverage=series.coverage,
        gap_hours=series.missing_hours,
        no_temp_hours=series.no_temp_hours,
        seams=tuple(sorted(series.seams)),
        first_utc=series.first_utc,
        last_utc=series.last_utc,
        forecast_from=forecast_from,
        corridor=_corridor(meta, states, entry, corridor_states),
    )


def _corridor(
    meta: LocationMeta,
    states: StateSeries,
    entry: RankingEntry,
    preset_states: Mapping[str, StateSeries] | None,
) -> ModelCorridor | None:
    """Взять толщину пресетов в целевом моменте — коридор неопределённости (ICE-50).

    Ряды пресетов обязаны совпадать с рядом прогона по индексам: иначе коридор
    показал бы толщину другого часа, и разброс читался бы как физика. Целевого
    момента нет (нет данных или льда) — коридора тоже нет: сравнивать нечего (P7).
    Пресет без ряда пропускается, но пусть лучше пропуск виден в подписи, чем
    подставленное число: значение берётся только из посчитанного ряда.
    """
    if not preset_states or entry.target_time is None:
        return None
    index = entry.target_index
    if not 0 <= index < states.steps:
        raise ReportError(
            f"{meta.location_id}: целевой час {index} вне ряда ({states.steps} шагов)"
        )
    values: list[tuple[str, float]] = []
    for name in PRESET_MODELS:
        preset = preset_states.get(name)
        if preset is None:
            continue
        if preset.steps != states.steps:
            raise ReportError(
                f"{meta.location_id}: ряд пресета {name} — {preset.steps} шагов, "
                f"у прогона {states.steps}: коридор обязан считаться по тому же ряду"
            )
        values.append((name, preset.points[index].h_ice_m))
    return ModelCorridor(values=tuple(values)) if values else None


def build_report(
    *,
    generated_at: datetime,
    model: str,
    step_seconds: float,
    ranking: Ranking,
    thresholds: RankingThresholds,
    details: Mapping[str, LocationReport],
    model_params: Mapping[str, float] | None = None,
) -> Report:
    """Собрать отчёт: порядок строк берётся из ранжирования (FR-26, 1.10).

    ``details`` — подробности по локациям, ключ — ``location_id``. Локации без
    подробностей — ошибка сборки: молча выбросить строку из отчёта нельзя, а
    показать её без паспорта и атрибуции — значит нарушить FR-32 и FR-37.
    """
    if generated_at.tzinfo is None:
        raise ReportError("момент расчёта обязан быть с временной зоной (NFR-8)")
    missing = [entry.location_id for entry in ranking.entries if entry.location_id not in details]
    if missing:
        raise ReportError(f"нет данных отчёта по локациям: {', '.join(missing)}")
    return Report(
        generated_at=generated_at.astimezone(timezone.utc),
        model=model,
        step_seconds=step_seconds,
        target_day=ranking.target_day,
        thresholds=thresholds,
        locations=tuple(details[entry.location_id] for entry in ranking.entries),
        model_params=dict(model_params or {}),
    )
