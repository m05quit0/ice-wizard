"""Конвейер прогона: архив → расчёт → прогноз → ранжирование → отчёт (1.8.F).

Шаги 2…7 конвейера 1.8.F собраны в одной функции :func:`run_pipeline`: загрузка
архива у источника локации, определение начального состояния (замер, температура
воды или авто-старт по :mod:`icewizard.onset`), пошаговый расчёт, прогноз до конца
окна, ранжирование и сборка отчёта. Сеть живёт только в провайдерах, момент
прогона приходит аргументом ``clock`` (NFR-8), а выходом служит готовый
:class:`~icewizard.report.Report` — печатает его доставка (ICE-44,
:mod:`icewizard.cli`).

Что здесь решается:

* **Источник локации** — ``provider`` записи ``locations[]`` (FR-03): архив
  запрашивается из точки архива, прогноз — из точки прогноза, и это разные точки.
* **Окно** — :class:`RunSettings`: ``run`` считает от начала окна на ``--days``
  вперёд (в этом окне живёт и прогноз), ``history`` — от ``--from`` до ``--to``
  без прогноза (FR-15, FR-16).
* **Начальное состояние** (FR-14a): полевое наблюдение важнее авто-старта, и оно же
  даёт слой снега на дату наблюдения (§1.6): лёд берётся из наблюдения, когда он
  там измерен, а без толщины льда — из ``initial_state`` или авто-старта, который
  ищет ледостав стратегией ``onset`` и не уходит дальше ``general.history_days`` —
  иначе прогон по расписанию тянул бы архив за годы.
* **Целевое окно ранжирования** (FR-23, FR-24): в ``run`` — стык архива и
  прогноза, в ``history`` — начало запрошенного периода. Окно расчёта при этом
  может начинаться раньше: состояние на начало окна надо чем-то завести. Целевой
  час рейтинга отсчитывается не от стыка, а от момента прогона
  (``RunSettings.now``): стык бывает раньше — ряд собирается из нескольких
  источников, — и цель уехала бы в сутки, которых прогноз не касается. Сутки цели —
  ближайшие, а час цели — полдень по часам локации (``ranking.TARGET_NOON_HOUR``,
  FR-24): ночью целится сегодняшний полдень, днём и вечером — завтрашний.
* **Коридор неопределённости** (ICE-50, решение Q7): тот же ряд считается ещё и
  эмпирическими пресетами (``stefan``/``ashton``/``ajne``) — отчёт показывает
  по ним разброс толщины и тем самым меру осторожности, а не один ответ. Пресеты
  воду не знают (ICE-123): у ещё не остывшего водоёма их лёд растёт по одному
  морозу, и коридор стоит выше ядра — это и есть та разница, которую он мерит.

Сбой одной локации не срывает прогон: источник может не ответить по одному
водоёму (FR-32, FR-35) — локация попадает в :attr:`RunOutcome.failures` и в отчёт
(раздел «НЕ ВОШЛИ В ОТЧЁТ», ICE-83), остальные считаются. Полное отсутствие
данных — :class:`PipelineNoDataError` (код возврата 3), невозможность расчёта по
настройкам — :class:`PipelineError` (код 2).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone

from .config import Config, LocationConfig, Measurement, ProviderConfig
from .models import PRESET_MODELS
from .models.base import Forcing, IceState
from .onset import WaterColumn, find_onset, water_temperature_series
from .providers.base import (
    HourlySeries,
    NoDataError,
    ProviderError,
    ProviderPoint,
    SeriesError,
    WeatherProvider,
    hour_key,
    merge_series,
)
from .ranking import RankingEntry, RankingInput, RankingThresholds, rank_locations
from .report import (
    DroppedLocation,
    LocationMeta,
    LocationReport,
    MeasurementRecord,
    Report,
    build_location_report,
    build_report,
    cm_text,
    moment_text,
    number_text,
    snow_layer_text,
)
from .snow import SnowColumn, SnowCover
from .state import StateSeed, StateSeries, integrate
from .units import SECONDS_PER_HOUR

__all__ = [
    "Clock",
    "DayStats",
    "LocationFailure",
    "LocationRun",
    "PipelineError",
    "PipelineNoDataError",
    "ProviderBuilder",
    "provider_points",
    "RunOutcome",
    "RunSettings",
    "run_pipeline",
    "utc_now",
]

logger = logging.getLogger(__name__)

#: Текущий момент прогона: в тестах подменяется, из ядра время не берётся (NFR-8).
Clock = Callable[[], datetime]

#: Как построить источник по записи конфига. По умолчанию — :meth:`Config.build_provider`.
ProviderBuilder = Callable[[ProviderConfig], WeatherProvider]

#: Разделитель дней: окно считается календарными сутками по UTC (1.10).
_DAY = timedelta(days=1)


def utc_now() -> datetime:
    """Текущий момент в UTC — значение по умолчанию для :data:`Clock` (NFR-8)."""
    return datetime.now(timezone.utc)


class PipelineError(RuntimeError):
    """Прогон невозможен: настройки или состояние данных этого не позволяют (FR-35, код 2)."""


class PipelineNoDataError(PipelineError):
    """Данных нет ни по одной локации: отчёт собирать не из чего (FR-35, код 3).

    Причины сбоя по локациям остаются рядом с ошибкой: отчёт не собрать, но
    сказать, чего именно не хватило (``--offline``, станция, окно периода),
    обязана и эта ветка (FR-35).
    """

    def __init__(self, message: str, failures: Sequence[LocationFailure] = ()) -> None:
        super().__init__(message)
        self.failures: tuple[LocationFailure, ...] = tuple(failures)

    def details(self) -> str:
        """Сбои по локациям одной строкой для консоли и лога (FR-35)."""
        return "; ".join(item.text() for item in self.failures)


def _midnight(day: date) -> datetime:
    """Начало суток UTC: сутки отчёта — календарные по UTC (1.10)."""
    return datetime.combine(day, time(0, 0), tzinfo=timezone.utc)


@dataclass(frozen=True)
class RunSettings:
    """Окно прогона: момент расчёта, границы периода и наличие прогноза (FR-15, FR-16)."""

    now: datetime
    """Момент прогона в UTC: от него считается «сегодня» и горизонт прогноза (NFR-8)."""

    start_day: date
    """Первый день окна отчёта (UTC), включительно."""

    end_day: date
    """Последний день окна отчёта (UTC), включительно."""

    with_forecast: bool
    """Нужен ли прогноз: ``run`` — да, ``history`` — нет (FR-16)."""

    history_days: int
    """Доступная глубина архива, сутки (``general.history_days``, 1.6)."""

    report_history_days: int = 0
    """Сколько суток архива отчёт показывает левее окна прогона (ICE-77).

    ``general.report_history_days``; ``0`` — горизонт выключен, и окно отчёта
    равно окну прогона (прежнее поведение). Это показ, а не запрос: глубина
    архива по-прежнему ограничена :attr:`floor` (§1.6), поэтому горизонт шире
    запрошенного архива обрезается наличием данных, а не выдумывается (P7).
    """

    with_melt: bool = True
    """Включать ли модель таяния (``--no-melt``: пресеты считают только рост, 1.8.D)."""

    step_seconds: float = SECONDS_PER_HOUR
    """Шаг расчёта, с (``general.step_seconds``)."""

    @property
    def days(self) -> int:
        """Длина окна в сутках, включая первый и последний день."""
        return (self.end_day - self.start_day).days + 1

    @property
    def window_start(self) -> datetime:
        """Момент начала окна прогона: полночь первого дня (UTC)."""
        return _midnight(self.start_day)

    @property
    def report_start(self) -> datetime:
        """Момент начала архивной части отчёта: окно прогона плюс горизонт (ICE-77).

        Горизонт отсчитывается полными сутками от начала окна: с
        ``report_history_days = 5`` отчёт начинается с суток, отстоящих от
        ``start_day`` на пять дней назад, — и на графиках видно, как вёл себя лёд
        в предыдущие дни, а не только в прогнозные. Сутки те же календарные (UTC),
        что и у окна, поэтому столбцы, разбивка и выгрузки остаются одной шкалой.

        ``window_start`` при этом не двигается: длину окна называет ``--days``,
        и она остаётся прежней — горизонт это надбавка к показу слева.
        """
        return self.window_start - _DAY * max(0, self.report_history_days)

    @property
    def window_end(self) -> datetime:
        """Момент конца окна прогона: полночь суток после последнего дня (исключительно)."""
        return _midnight(self.end_day) + _DAY

    @property
    def last_hour(self) -> datetime:
        """Последний час окна прогона (включительно)."""
        return self.window_end - timedelta(seconds=self.step_seconds)

    @property
    def fetch_floor(self) -> datetime:
        """Самая ранняя точка архива, которую ещё запрашивает прогон по расписанию (1.6)."""
        return hour_key(self.now) - _DAY * self.history_days

    @property
    def floor(self) -> datetime:
        """Раньше этого момента архив не запрашивается: отчёт или глубина истории (FR-15).

        Отчёт — это окно прогона вместе с горизонтом архива (ICE-77), поэтому
        горизонт шире ``history_days`` заставляет запросить архив глубже: правило
        «сколько копать назад» прежнее — ``min`` из двух величин.
        """
        return min(self.report_start, self.fetch_floor)

    @property
    def forecast_hours(self) -> int:
        """Сколько часов прогноза нужно, чтобы дойти до конца окна (0 — прогноз не нужен)."""
        if not self.with_forecast:
            return 0
        missing = (self.last_hour - hour_key(self.now)).total_seconds()
        return max(0, int(missing // self.step_seconds) + 1)

    def date_text(self) -> str:
        """Окно прогона строкой: ``2026-01-01…2026-01-07``."""
        return f"{self.start_day.isoformat()}…{self.end_day.isoformat()}"

    def report_text(self) -> str:
        """Окно отчёта строкой: окно прогона вместе с горизонтом архива (ICE-77).

        Горизонт выключен — это тот же :meth:`date_text`: строка не должна
        показывать надбавку, которой нет.
        """
        first = self.report_start.date()
        if first == self.start_day:
            return self.date_text()
        return f"{first.isoformat()}…{self.end_day.isoformat()}"

    @classmethod
    def for_run(
        cls,
        *,
        now: datetime,
        days: int,
        history_days: int,
        start_date: date | None = None,
        report_history_days: int = 0,
        with_melt: bool = True,
        step_seconds: float = SECONDS_PER_HOUR,
    ) -> RunSettings:
        """Настройки ``run``: окно от ``--start-date`` на ``--days`` суток (1.9).

        Начало окна по умолчанию — сегодняшние сутки UTC; ``--days`` задаёт длину
        окна от начала, поэтому в стандартном прогоне (начало — сегодня) это и есть
        горизонт прогноза (``general.forecast_days``). ``report_history_days`` —
        сколько суток архива отчёт показывает левее окна (``general.report_history_days``,
        ICE-77); ``0`` — окно отчёта равно окну прогона.
        """
        today = now.astimezone(timezone.utc).date()
        start = start_date if start_date is not None else today
        if days < 1:
            raise PipelineError(f"длина окна должна быть не меньше суток, получено {days}")
        if report_history_days < 0:
            raise PipelineError(
                f"горизонт архива не может быть отрицательным, получено {report_history_days}"
            )
        if start > today:
            raise PipelineError(
                f"--start-date {start.isoformat()} в будущем: архива за эти сутки ещё нет"
            )
        return cls(
            now=now.astimezone(timezone.utc),
            start_day=start,
            end_day=start + _DAY * (days - 1),
            with_forecast=True,
            history_days=history_days,
            report_history_days=report_history_days,
            with_melt=with_melt,
            step_seconds=step_seconds,
        )

    @classmethod
    def for_history(
        cls,
        *,
        now: datetime,
        history_days: int,
        from_date: date | None = None,
        to_date: date | None = None,
        with_melt: bool = True,
        step_seconds: float = SECONDS_PER_HOUR,
    ) -> RunSettings:
        """Настройки ``history``: период ``--from``…``--to`` только по архиву (FR-16).

        По умолчанию — последние ``general.history_days`` суток до сегодня. Будущее
        в периоде запрещено: прогноза здесь нет, а архива за завтра не существует.
        """
        today = now.astimezone(timezone.utc).date()
        end = to_date if to_date is not None else today
        if end > today:
            raise PipelineError(
                f"history — реконструкция прошедшего периода: --to {end.isoformat()} в будущем"
            )
        start = from_date if from_date is not None else end - _DAY * (history_days - 1)
        if start > end:
            raise PipelineError(
                f"--from {start.isoformat()} позже --to {end.isoformat()}: период пуст"
            )
        return cls(
            now=now.astimezone(timezone.utc),
            start_day=start,
            end_day=end,
            with_forecast=False,
            history_days=history_days,
            with_melt=with_melt,
            step_seconds=step_seconds,
        )


@dataclass(frozen=True)
class LocationFailure:
    """Локация, по которой прогон не состоялся, и причина (FR-32, FR-35)."""

    location_id: str
    name: str
    message: str

    def text(self) -> str:
        """Строка для консоли и лога: ``Сенеж (senezh): источник не отдал наблюдений``."""
        return f"{self.name} ({self.location_id}): {self.message}"


@dataclass(frozen=True)
class DayStats:
    """Сколько суток периода было пригодно для катания (A-9, UC-5)."""

    location_id: str
    name: str
    suitable_days: int
    known_days: int
    min_ice_m: float

    def text(self) -> str:
        """Строка статистики: ``12 из 31 суток (лёд ≥ 7.0 см)``."""
        if self.known_days == 0:
            return "нет суток с данными"
        return f"{self.suitable_days} из {self.known_days} суток (лёд ≥ {cm_text(self.min_ice_m)})"


@dataclass(frozen=True)
class LocationRun:
    """Результат по одной локации: ряды, строка отчёта и происхождение состояния."""

    location: LocationConfig
    series: HourlySeries
    states: StateSeries
    entry: RankingEntry
    report: LocationReport
    initial_note: str
    state_start: datetime
    forecast_from: datetime | None
    start_estimated: bool = False
    """Начальное состояние оценено, а не измерено: авто-старт или температура воды (1.8.A)."""

    coverage_limited: bool = False
    """Запрошенный старт раньше доступного архива: расчёт начат с первого часа данных (R-6)."""

    forecast_missing: bool = False
    """Прогноз запрашивался, но часов не добавил: отчёт считает по архиву (FR-16)."""

    def day_stats(self) -> DayStats:
        """Статистика суток периода по строке отчёта (A-9): сутки целевого окна."""
        min_ice = self.location.thresholds.min_ice_m
        daily = self.entry.h_ice_daily_m
        suitable = sum(1 for _, h_ice in daily if h_ice >= min_ice)
        return DayStats(
            location_id=self.location.id,
            name=self.location.name,
            suitable_days=suitable,
            known_days=len(daily),
            min_ice_m=min_ice,
        )


@dataclass(frozen=True)
class RunOutcome:
    """Итог прогона: отчёт, посчитанные локации, сбои и момент расчёта (FR-27, FR-32)."""

    settings: RunSettings
    generated_at: datetime
    report: Report | None
    runs: tuple[LocationRun, ...] = ()
    failures: tuple[LocationFailure, ...] = ()

    @property
    def partial(self) -> bool:
        """Прогон частичный: часть локаций посчиталась, часть — нет (FR-32, код 4)."""
        return bool(self.runs) and bool(self.failures)

    @property
    def coverage_limited(self) -> bool:
        """Хотя бы одна локация начата позже запрошенного старта (R-6, код 4)."""
        return any(run.coverage_limited for run in self.runs)

    @property
    def needs_attention(self) -> bool:
        """Есть основание для кода возврата 4: частичный прогон, покрытие или прогноз (FR-35)."""
        return self.partial or self.coverage_limited or self.forecast_missing

    @property
    def forecast_missing(self) -> bool:
        """Хотя бы одна локация запрашивала прогноз, а часов прогноза не получила (FR-16)."""
        return any(run.forecast_missing for run in self.runs)

    def limited_text(self) -> str:
        """Локации с ограниченным покрытием — предупреждение прогона (R-6)."""
        limited = [run for run in self.runs if run.coverage_limited]
        return "; ".join(
            f"{run.location.id}: старт {run.state_start.isoformat()} вместо запрошенного"
            for run in limited
        )

    def day_stats(self) -> tuple[DayStats, ...]:
        """Статистика пригодных суток по всем посчитанным локациям (A-9)."""
        return tuple(run.day_stats() for run in self.runs)

    def failures_text(self) -> str:
        """Сбои прогона одной строкой для консоли и лога (FR-35)."""
        return "; ".join(item.text() for item in self.failures)


@dataclass(frozen=True)
class _SnowObservation:
    """Снег из полевого наблюдения: час, толщина и слой модели по ней (1.6, 1.8.E)."""

    moment: datetime
    """Момент наблюдения в UTC: с его часа слой снега считается наблюдённым (1.6)."""

    h_snow_m: float
    """Измеренная толщина снега, м — как в конфиге, для строки отчёта."""

    column: SnowColumn
    """Слой модели по наблюдению: масса и возраст (:meth:`SnowCover.column_from_depth`)."""


@dataclass(frozen=True)
class _Seed:
    """Чем заводится расчёт локации: момент старта, состояние и что скажет отчёт (1.8.A)."""

    start: datetime
    """Момент, с которого просится архив: дата замера или начало поиска ледостава."""

    state: IceState
    """Состояние на начало ряда: замер, лёд 0 м или пустое состояние."""

    note: str
    """Происхождение состояния для отчёта (FR-32): «замер …», «авто: …»."""

    estimated: bool = False
    """Начальное состояние оценено, а не измерено (``start_estimated``, 1.8.A)."""

    find_onset: bool = False
    """Искать ледостав в архиве: авто-старт (``initial_state: auto``)."""

    clamped: bool = False
    """Запрошенный старт обрезан глубиной доступного архива: покрытие ограничено (R-6)."""

    snow: _SnowObservation | None = None
    """Снег полевого наблюдения: слой встаёт на час наблюдения (1.6, ``None`` — нет).

    Лёд из наблюдения берётся только тогда, когда он измерен: без толщины льда
    ``start``/``state`` остаются от ``initial_state`` или авто-старта, а слой снега
    приходит сюда и встаёт внутри ряда (:class:`~icewizard.state.StateSeed`).
    """

    measurement: Measurement | None = None
    """Замер, задавший расчёт: его снег стоит в ``snow``, а лёд — в ``state`` (1.8.A).

    Замеры внутри окна этот старт не перебивают: они встают в ряд своими зёрнами
    (:func:`_measurement_plan`), а отчёт называет каждый из них строкой (1.10).
    """

    history: bool = False
    """Расчёт заведён раньше наблюдения: до его часа лёд и снег идут своим ходом (1.8.A).

    Так ряд показывает то, что модель успела насчитать до выхода на лёд, а сам замер
    встаёт в ряд своим зерном: до него — расчёт, с его часа — счёт от измеренного
    (1.6), и на картинке это видно изломом дорожек. ``False`` — ничего до замера не
    считается, и ряд заводит либо сам замер, либо ``initial_state``.
    """


@dataclass(frozen=True)
class _Prepared:
    """Локация, доведённая до ранжирования: ряды, паспорт отчёта и происхождение старта."""

    location: LocationConfig
    meta: LocationMeta
    series: HourlySeries
    states: StateSeries
    ranking_input: RankingInput
    state_start: datetime
    forecast_from: datetime | None
    start_estimated: bool
    coverage_limited: bool
    forecast_missing: bool
    corridor: Mapping[str, StateSeries]
    """Ряды пресетов по тому же отрезку окна — «коридор» отчёта (ICE-50)."""

    measurements: tuple[MeasurementRecord, ...]
    """Полевые замеры локации и что каждый из них сделал с рядом (1.10, ICE-94)."""


@dataclass(frozen=True)
class _MeasurementPlan:
    """Полевые замеры локации, разложенные по ряду расчёта (1.6, 1.10).

    Замер важнее расчёта, и это одинаково верно для старта и для часов внутри
    окна: с часа наблюдения состояние берётся из него (1.6), а дальше лёд и снег
    снова идут своим ходом. Так ряд возвращается к измерению не только на старте:
    прогон с замером в середине окна не тянет расчёт мимо известной толщины.
    """

    seeds: tuple[StateSeed, ...]
    """Зёрна часов ряда: с каждого из них состояние берётся из наблюдения (1.6)."""

    records: tuple[MeasurementRecord, ...]
    """Хроника замеров локации по времени — для отчёта (1.10)."""

    start_index: int | None
    """Час ряда, с которого действует снег замера-старта; ``None`` — снега нет."""


def _stop_reason(started: datetime, clock: Clock, max_runtime_s: float | None) -> str | None:
    """Пора ли прекращать прогон по ``--max-runtime`` (FR-34); ``None`` — ещё нет."""
    if max_runtime_s is None:
        return None
    spent = (clock() - started).total_seconds()
    if spent <= max_runtime_s:
        return None
    return (
        f"прогон остановлен по --max-runtime {max_runtime_s:g} с: "
        f"за {spent:.0f} с локация не посчитана"
    )


def run_pipeline(
    config: Config,
    locations: Sequence[LocationConfig],
    *,
    settings: RunSettings,
    provider_factory: ProviderBuilder | None = None,
    clock: Clock | None = None,
    max_runtime_s: float | None = None,
) -> RunOutcome:
    """Выполнить прогон 1.8.F по списку локаций и собрать отчёт (FR-27, FR-32).

    ``provider_factory`` — как строить источники (по умолчанию
    :meth:`Config.build_provider`); тесты подменяют его «провайдером из файла», а
    ``clock`` — текущим моментом (NFR-8). ``max_runtime_s`` — предел времени
    прогона (FR-34): не успевшие локации попадают в :attr:`RunOutcome.failures`.

    Сбой одной локации не срывает прогон (FR-32, FR-35): она попадает в
    ``failures``, остальные считаются. Если данных нет ни по одной локации —
    :class:`PipelineNoDataError`; если считать по настройкам нельзя (например,
    ``initial_state: auto`` без раздела ``onset``) — :class:`PipelineError`.
    """
    if not locations:
        raise PipelineError("список локаций пуст: считать нечего (FR-02)")
    builder: ProviderBuilder = (
        config.build_provider if provider_factory is None else provider_factory
    )
    now: Clock = clock if clock is not None else utc_now
    providers: dict[str, WeatherProvider] = {}
    prepared: list[_Prepared] = []
    failures: list[LocationFailure] = []
    for location in locations:
        stopped = _stop_reason(settings.now, now, max_runtime_s)
        if stopped is not None:
            logger.warning("локация %s: %s", location.id, stopped)
            failures.append(LocationFailure(location.id, location.name, stopped))
            continue
        try:
            prepared.append(
                _prepare(config, location, settings, builder=builder, providers=providers)
            )
        except (ProviderError, SeriesError) as error:
            logger.warning("локация %s: %s", location.id, error)
            failures.append(LocationFailure(location.id, location.name, str(error)))
    if not prepared:
        raise PipelineNoDataError(
            f"данных нет ни по одной из {len(locations)} локаций: отчёт собирать не из чего",
            failures,
        )
    logger.info(
        "прогон %s: посчитано локаций %d, сбоев %d",
        settings.date_text(),
        len(prepared),
        len(failures),
    )
    return _assemble(config, settings, prepared, failures, now())


def _assemble(
    config: Config,
    settings: RunSettings,
    prepared: Sequence[_Prepared],
    failures: Sequence[LocationFailure],
    generated_at: datetime,
) -> RunOutcome:
    """Ранжировать посчитанные локации и собрать отчёт прогона (FR-26, FR-27).

    Сбои по локациям уходят в отчёт отдельным списком (:class:`DroppedLocation`),
    а не остаются только в :attr:`RunOutcome.failures`: отчёт читают без консоли и
    лога, и пропажа водоёма в нём обязана быть названа (FR-32, FR-35, ICE-83).
    """
    ranking = rank_locations(
        (item.ranking_input for item in prepared), params=config.ranking_params()
    )
    entries = {entry.location_id: entry for entry in ranking.entries}
    details = {
        item.location.id: build_location_report(
            item.meta,
            series=item.series,
            states=item.states,
            entry=entries[item.location.id],
            thresholds=item.ranking_input.thresholds,
            wind_blow_threshold_ms=_wind_blow_threshold(config, item.location),
            forecast_from=item.forecast_from,
            corridor_states=item.corridor,
            measurements=item.measurements,
            report_start=settings.report_start,
            report_end=settings.window_end,
        )
        for item in prepared
    }
    report = build_report(
        generated_at=generated_at,
        model=prepared[0].states.model,
        step_seconds=settings.step_seconds,
        ranking=ranking,
        thresholds=_global_thresholds(config),
        details=details,
        model_params=_model_params(config),
        dropped=[DroppedLocation(item.location_id, item.name, item.message) for item in failures],
    )
    runs = tuple(
        LocationRun(
            location=item.location,
            series=item.series,
            states=item.states,
            entry=entries[item.location.id],
            report=details[item.location.id],
            initial_note=item.meta.initial_state,
            state_start=item.state_start,
            forecast_from=item.forecast_from,
            start_estimated=item.start_estimated,
            coverage_limited=item.coverage_limited,
            forecast_missing=item.forecast_missing,
        )
        for item in prepared
    )
    return RunOutcome(
        settings=settings,
        generated_at=report.generated_at,
        report=report,
        runs=runs,
        failures=tuple(failures),
    )


def _prepare(
    config: Config,
    location: LocationConfig,
    settings: RunSettings,
    *,
    builder: ProviderBuilder,
    providers: dict[str, WeatherProvider],
) -> _Prepared:
    """Посчитать одну локацию целиком: архив, состояние, прогноз, окно отчёта (1.8.F).

    Источники кэшируются по ``id`` записи: одна станция обслуживает несколько
    локаций, и по одному водоёму прогон не обращается к источнику дважды.
    """
    provider_config = config.provider_for(location)
    provider = providers.get(provider_config.id)
    if provider is None:
        provider = builder(provider_config)
        providers[provider_config.id] = provider
    seed = _seed_state(config, location, settings)
    archive_end = min(hour_key(settings.now), settings.last_hour)
    if archive_end < seed.start:
        raise PipelineError(
            f"{location.id}: архив просится с {seed.start.isoformat()}, а окно кончается "
            f"{archive_end.isoformat()}: период пуст (FR-15)"
        )
    archive = provider.fetch_archive(
        _endpoint_point(provider_config, forecast=False), seed.start, archive_end
    )
    first_utc = archive.first_utc
    if first_utc is None:
        raise NoDataError(
            f"{location.id}: источник отдал пустой архив за "
            f"{seed.start.isoformat()}…{archive_end.isoformat()}"
        )
    coverage_limited = seed.clamped or first_utc > seed.start
    requested_start = max(seed.start, first_utc)
    state_start = requested_start
    state = seed.state
    onset_note = ""
    if seed.find_onset:
        onset = find_onset(
            archive.to_forcing(),
            depth_m=location.depth_m,
            params=config.onset.params() if config.onset is not None else None,
            series_start=first_utc,
            step_seconds=settings.step_seconds,
        )
        if onset.found and onset.onset_at is not None:
            # Ледостав найден — и назван, но ряд им не заводится (ICE-111): до него
            # идут посчитанные часы, а укорачивание ряда до ледостава оставляло левее
            # его пустую бумагу на графике и пустые клетки в таблице рейтинга — у
            # локации без замера суток до ледостава не было вовсе. Лёд в этих часах
            # выходит таким, каким его посчитает ядро: рост идёт по морозу и воду не
            # спрашивает, поэтому в мороз лёд успевает нарасти ещё до ледостава — это
            # дефект физики (таяния льда тёплой водой снизу нет), отдельная задача
            # ICE-112, и числа здесь от него зависят.
            onset_note = f"ледостав {hour_key(onset.onset_at).date().isoformat()}"
        else:
            onset_note = "ледостав не найден: расчёт с начала доступного архива"
    # Замер важнее расчёта (1.8.A): со своего часа лёд и снег идут от измеренных
    # величин, но часов левее метки замер не отменяет — там расчёт идёт своим ходом
    # (лёд в них такой, каким его посчитает модель), и на графике остаются и погода,
    # и расчёт, и излом с расчётного на фактический. Прежнее укорачивание ряда до
    # часа замера выбрасывало левую часть окна целиком: на графике левее зелёной
    # метки стояла пустая бумага (ICE-110).
    # Ряд начинается самим замером только тогда, когда раньше заводить нечем: начало
    # периода (сезон при ``auto`` или запись ``initial_state``) позже его часа —
    # иначе наблюдение осталось бы вне ряда. Замера, который сам раньше первого часа
    # архива, правило не касается: он и так вне ряда, и об этом говорит хроника
    # отчёта, а не строка начального состояния (P7).
    measured = _measured_hour(seed, location)
    if measured is not None and measured >= first_utc and state_start > measured:
        state_start = measured
        state = IceState()
        tail = "ряд заведён замером: раньше наблюдения расчёт начать нечем"
        onset_note = f"{onset_note}; {tail}" if onset_note else tail
    warmup = archive.window(state_start, archive_end)
    forecast, forecast_note, forecast_missing = _forecast(
        provider, provider_config, location, settings
    )
    merged = warmup
    forecast_used = False
    if forecast is not None and not forecast.is_empty:
        merged = merge_series(warmup, forecast)
        forecast_used = merged.last_utc is not None and merged.last_utc > archive_end
        if not forecast_used:
            forecast_missing = True
            forecast_note = "прогноз не добавил часов: ряд кончается архивом"
            logger.warning("локация %s: %s", location.id, forecast_note)
    plan = _measurement_plan(config, location, seed, merged)
    forcing = merged.to_forcing()
    water = _water_column(config, location, archive, state_start, settings)
    if water is not None and state.h_ice_m > 0.0:
        # Лёд на воде (``initial_state`` или первый замер) — вода под ним у нуля (1.8.B).
        # И оценка ``onset.water_temp_start_c`` (4 °C после осеннего перемешивания), и
        # ряд остывания описывают воду **без** льда: тёплая вода ела бы уже стоящий лёд
        # снизу (1.8.D), а замер льда важнее расчёта (1.8.A, ICE-112).
        water = replace(water, temp_start_c=0.0)
    states = integrate(
        forcing,
        model=config.model(),
        init_state=state,
        step_seconds=settings.step_seconds,
        melt=config.melt_params() if settings.with_melt else None,
        snow=config.snow_params(location),
        water=water,
        seeds=plan.seeds,
    )
    span = _clip_span(merged, settings, location_id=location.id)
    series = merged.window(*span)
    # Строка о снеге наблюдения считается по ряду до обрезки: её индекс — позиция
    # часа в полном ряду состояний (P7: о пропаже наблюдения отчёт говорит сам).
    snow_note = _snow_note(
        seed.snow,
        plan.start_index,
        states,
        merged,
        location.timezone,
        slush=config.snow_params(location).slush,
    )
    states = _clip_states(states, merged, *span)
    corridor = _preset_states(
        config, location, settings, merged, forcing, state, span, plan.seeds, water
    )
    forecast_from = min(series.seams) if series.seams else None
    #: Короткая подпись источников для сводки отчёта (ICE-91): точка данных у каждого
    #: водоёма своя (FR-03), поэтому в общую подпись она не идёт — иначе имя и лицензию
    #: источника отчёт повторял бы столько раз, сколько водоёмов в прогоне. Источников
    #: в окне бывает два (архив и прогноз, FR-10) — тогда стоят оба: без подписи
    #: прогноза его лицензия пропала бы из отчёта (FR-37). Прогноз, не добавивший
    #: часов, источником окна не считается (FR-16): ряд кончается архивом, а почему
    #: прогноза нет — сказано в ``forecast_attribution``. Один источник обслуживает
    #: оба ряда (rp5 отдаёт и архив, и прогноз) — его подпись стоит один раз, а не
    #: дважды: лицензия у него одна, и короткая подпись у обоих рядов совпадает.
    forecast_short = forecast.source_short if forecast is not None and forecast_used else ""
    shorts = dict.fromkeys(short for short in (archive.source_short, forecast_short) if short)
    source_summary = "; ".join(shorts)
    meta = LocationMeta(
        location_id=location.id,
        name=location.name,
        timezone=location.timezone,
        provider_id=provider_config.id,
        provider_type=provider_config.type,
        point=_point_text(provider_config),
        lat=location.lat,
        lon=location.lon,
        depth_m=location.depth_m,
        archive_attribution=archive.source,
        forecast_attribution=forecast_note or ("" if forecast is None else forecast.source),
        source_summary=source_summary,
        initial_state=_state_note(seed, onset_note, coverage_limited, state_start, snow_note),
    )
    logger.info("локация %s: %s", location.id, series.summary)
    return _Prepared(
        location=location,
        meta=meta,
        series=series,
        states=states,
        ranking_input=RankingInput(
            location_id=location.id,
            name=location.name,
            series=series,
            states=states,
            thresholds=location.thresholds.ranking(),
            hazards=location.hazards,
            forecast_from=forecast_from,
            now=settings.now,
            timezone=location.timezone,
        ),
        state_start=state_start,
        forecast_from=forecast_from,
        start_estimated=seed.estimated,
        coverage_limited=coverage_limited,
        forecast_missing=forecast_missing,
        corridor=corridor,
        measurements=plan.records,
    )


def _forecast(
    provider: WeatherProvider,
    provider_config: ProviderConfig,
    location: LocationConfig,
    settings: RunSettings,
) -> tuple[HourlySeries | None, str, bool]:
    """Запросить прогноз до конца окна (FR-16): ``(ряд, почему его нет, прогноз пропал)``.

    Отсутствие часов прогноза у источника — не сбой локации: архив посчитан, и
    отчёт по нему собирается (FR-35), но пропажа прогноза видна в атрибуции
    отчёта и даёт код возврата 4. Ошибки сети и разбора — по-прежнему сбой
    локации: их поднимает вызывающий.
    """
    hours = settings.forecast_hours
    if hours < 1:
        return None, "", False
    try:
        forecast = provider.fetch_forecast(_endpoint_point(provider_config, forecast=True), hours)
    except NoDataError as error:
        logger.warning("локация %s: прогноза нет (%s)", location.id, error)
        return None, f"прогноза нет: {error}", True
    return forecast, "", False


def _state_note(
    seed: _Seed,
    onset_note: str,
    coverage_limited: bool,
    state_start: datetime,
    snow_note: str = "",
) -> str:
    """Собрать строку происхождения начального состояния для отчёта (1.8.A, FR-32)."""
    notes = [seed.note]
    if onset_note:
        notes.append(onset_note)
    if snow_note:
        notes.append(snow_note)
    if seed.estimated:
        notes.append("начальное состояние оценено (start_estimated)")
    if coverage_limited:
        notes.append(f"покрытие архива ограничено: расчёт с {state_start.isoformat()}")
    return "; ".join(notes)


def _seed_state(config: Config, location: LocationConfig, settings: RunSettings) -> _Seed:
    """Определить, с чего начинать расчёт локации (1.8.A: наблюдение, вода, авто).

    Порядок ровно такой, как в 1.8.A: последнее полевое наблюдение строго до начала
    окна важнее явного ``initial_state``, а явное состояние — авто-старта. Авто
    ищет ледостав стратегией ``onset`` от ``onset.season_start``, но не раньше
    :attr:`RunSettings.floor`: прогон по расписанию не тянет архив за годы, а
    обрезанный старт отмечается как ограниченное покрытие (R-6).

    Наблюдение (§1.6) задаёт **снег** всегда: слой снега встаёт на час наблюдения
    (``_Seed.snow``). Лёд наблюдение задаёт тогда, когда толщина в нём измерена, —
    но не обязательно стартом ряда: если расчёт заводится и без наблюдения раньше
    его часа (``initial_state`` или авто-старт от начала сезона), ряд начинается там,
    и замер возвращает лёд к измеренному своим часом внутри ряда (``_Seed.history``) —
    до него идёт **расчёт**, с него счёт идёт от измеренного, и на графике это видно
    изломом дорожек. Стартом замер остаётся тогда, когда заводить расчёт раньше не
    с чего, — начало периода позже его часа, — либо когда ``initial_state`` сам позже
    наблюдения. Час замера — это час, записанный в конфиге по поясу
    водоёма (``locations[].timezone``, 1.6): сутки в отчёте календарные и местные,
    и полночь UTC сдвигала бы замер на чужой час. Без толщины льда старт не
    сдвигается: лёд приходит оттуда, где он вообще известен (``initial_state`` или
    авто-старт), и наблюдение не подменяется выдуманной толщиной (P7).
    """
    measurement = location.latest_measurement(settings.window_start)
    if measurement is None:
        return _fallback_seed(config, location, settings)
    moment = measurement.moment(location.timezone)
    snow, snow_note = _observed_snow(config, location, measurement)
    words = _measurement_note(measurement, location.timezone, snow)
    history = _fallback_or_none(config, location, settings)
    if history is not None and history.start < hour_key(moment):
        # Расчёт заводится раньше наблюдения: до его часа лёд и снег идут своим
        # ходом, а сам замер встаёт в ряд своим зерном (1.6, 1.8.A).
        seed = replace(
            history,
            history=True,
            note=f"{history.note}; {words} — расчёт до него идёт своим ходом",
        )
    elif measurement.ice_thickness_m is not None:
        seed = _seed_at(
            moment,
            IceState(h_ice_m=measurement.ice_thickness_m),
            words,
            settings,
        )
    else:
        # Толщины льда в наблюдении нет: старт и лёд остаются там, где лёд известен
        # (initial_state или авто-старт), а снег наблюдения встаёт внутри ряда (1.8.A).
        fallback = history if history is not None else _fallback_seed(config, location, settings)
        seed = replace(fallback, note=f"{words}; {fallback.note}")
    seed = replace(seed, measurement=measurement, snow=snow)
    return seed if not snow_note else replace(seed, note=f"{seed.note}; {snow_note}")


def _fallback_or_none(
    config: Config, location: LocationConfig, settings: RunSettings
) -> _Seed | None:
    """Старт расчёта без наблюдения, если он вообще возможен (1.8.A); ``None`` — не с чего.

    Ветвь нужна наблюдению: замер вправе завести ряд сам, поэтому «заводить расчёт
    не с чего» здесь не ошибка настроек, а выбор — без прошлого ряд начинается с
    наблюдения. Там, где старт нужен, а взять его неоткуда, ошибка остаётся ошибкой:
    её поднимает :func:`_fallback_seed` (P7 — молча считать не с чего нельзя).
    """
    try:
        return _fallback_seed(config, location, settings)
    except PipelineError:
        return None


def _fallback_seed(config: Config, location: LocationConfig, settings: RunSettings) -> _Seed:
    """Завести расчёт без наблюдения: ``initial_state``, затем авто-старт (1.8.A)."""
    state = location.initial_state
    if state.explicit:
        if state.date is None or (state.ice_thickness_m is None and state.water_temp_c is None):
            raise PipelineError(
                f"локация {location.id}: initial_state задан неполно: нужен ice_thickness_m "
                "или water_temp_c вместе с датой (1.6)"
            )
        if state.ice_thickness_m is not None:
            return _seed_at(
                _midnight(state.date),
                IceState(h_ice_m=state.ice_thickness_m),
                f"начальное состояние из конфига: лёд {cm_text(state.ice_thickness_m)}, "
                f"дата {state.date.isoformat()}",
                settings,
            )
        water = 0.0 if state.water_temp_c is None else state.water_temp_c
        return _seed_at(
            _midnight(state.date),
            IceState(),
            f"начальное состояние из конфига: вода {number_text(water)} °C, "
            f"дата {state.date.isoformat()} — модель воду не хранит, лёд считается с нуля",
            settings,
            estimated=True,
        )
    if config.onset is None:
        raise PipelineError(
            f"локация {location.id}: initial_state: auto, но раздел onset не задан и полевых "
            "замеров нет — с чего начинать расчёт, неизвестно (1.8.A)"
        )
    if config.onset.season_start is None:
        raise PipelineError(
            f"локация {location.id}: initial_state: auto, но onset.season_start не задан — "
            "с какой даты искать ледостав, неизвестно (1.8.A)"
        )
    requested = _midnight(config.onset.season_start)
    start = max(hour_key(requested), settings.floor)
    return _Seed(
        start=start,
        state=IceState(),
        note=f"авто: поиск ледостава с {start.date().isoformat()}",
        estimated=True,
        find_onset=True,
        clamped=start > hour_key(requested),
    )


def _seed_at(
    requested: datetime,
    state: IceState,
    note: str,
    settings: RunSettings,
    *,
    estimated: bool = False,
    find_onset: bool = False,
) -> _Seed:
    """Собрать старт расчёта, обрезав запрошенный момент по глубине доступного архива (R-6)."""
    key = hour_key(requested)
    start = max(key, settings.floor)
    return _Seed(
        start=start,
        state=state,
        note=note,
        estimated=estimated,
        find_onset=find_onset,
        clamped=start > key,
    )


def _measured_hour(seed: _Seed, location: LocationConfig) -> datetime | None:
    """Час, который ряд обязан покрыть: час наблюдения, поправляющего расчёт (1.8.A).

    Нужен ряду, заведённому раньше наблюдения (``_Seed.history``): найденный ледостав
    может оказаться позже выхода на лёд, и тогда расчёт уехал бы за замер. Замер важнее
    расчёта (1.8.A), поэтому ряд не начинается позже наблюдения, но и не начинается им,
    когда есть чем завести раньше: он идёт от начала периода (до метки — посчитанные
    часы, модель видит лёд по-своему, ICE-111), а самим замером начинается только если
    начало периода позже его часа. Замер, который сам раньше первого часа архива, ряд
    не двигает — он вне ряда (P7). ``None`` — замер ряд не поправляет: либо его нет,
    либо он сам его заводит.
    """
    if not seed.history or seed.measurement is None or seed.measurement.ice_thickness_m is None:
        return None
    return hour_key(seed.measurement.moment(location.timezone))


def _observed_snow(
    config: Config, location: LocationConfig, measurement: Measurement
) -> tuple[_SnowObservation | None, str]:
    """Слой снега из полевого наблюдения и причина, если он не заведён (1.6, 1.8.E).

    Наблюдение даёт толщину снега, а модель ведёт слой массой и возрастом, поэтому
    перевод делает :meth:`~icewizard.snow.SnowCover.column_from_depth` по плотности
    ``snow.observed_density_kg_m3``. Замер с ``ice_thickness_m: 0`` («льда нет»)
    заводит не снег на льду, а **снежуру** — снег в воде (1.8.E п.9): слой сразу
    пропитан, ведь обмеления под ним нет. Поле ``slush`` говорит то же самое про
    слой на льду: владелец увидел пропитанный водой снег, и это наблюдение важнее
    критерия затопления — по массе такой слой лёд не топит (п.9). Поле
    ``slush_depth_m`` (ICE-132) уточняет, **сколько** мокрого: пропитать низ слоя
    названной толщины, а не весь слой (:meth:`~icewizard.snow.SnowCover.soaked_to_depth`).
    При ``snow.enabled: false`` слоя нет вовсе: это не ошибка наблюдения, но и не повод
    считать снег, которого модель не ведёт.
    """
    params = config.snow_params(location)
    if not params.enabled:
        return None, "снег наблюдения не заведён: снег выключен (snow.enabled: false)"
    cover = SnowCover(params)
    on_water = measurement.ice_thickness_m is not None and measurement.ice_thickness_m <= 0.0
    return (
        _SnowObservation(
            moment=measurement.moment(location.timezone),
            h_snow_m=measurement.snow_depth_m,
            column=cover.column_from_depth(
                measurement.snow_depth_m,
                on_water=on_water,
                slush=measurement.slush,
                slush_depth_m=measurement.slush_depth_m,
            ),
        ),
        "",
    )


def _measurement_note(
    measurement: Measurement, zone: str | None, snow: _SnowObservation | None
) -> str:
    """Слова о наблюдении для строки старта (1.8.A): что измерено и с какого часа.

    Толщина снега берётся из самой записи, а не из слоя модели: слой не заводится
    при ``snow.enabled: false``, а измеренная величина в отчёте остаётся (P7). Лёд
    в строке есть тогда, когда он измерен: «не измерена» — не ноль (P7), а «льда
    нет» (``ice_thickness_m: 0``) читается как снежура на воде (1.8.E п.9). Слой
    называет :func:`~icewizard.report.model.snow_layer_text` — теми же словами, что
    список замеров отчёта (P2): снегом — сухой, снежурой — пропитанный водой
    (``slush``), а у замера с названной толщиной низа (``slush_depth_m``, ICE-132) —
    сразу двумя числами («снежура 3.0 см, всего снега 8.0 см»). Толщина слоя модели
    тут ни при чём: она та же, что в записи (``column_from_depth``), а зависит от
    неё только сама длина строки о замере.
    """
    moment = measurement.moment(zone)
    if measurement.ice_thickness_m is None:
        layer = snow_layer_text(
            measurement.snow_depth_m,
            slush=measurement.slush,
            slush_depth_m=measurement.slush_depth_m,
        )
        return (
            f"замер {moment_text(moment, zone)}: {layer}, толщина льда не измерена"
        )
    if measurement.ice_thickness_m <= 0.0:
        observed = (
            snow_layer_text(measurement.snow_depth_m, slush=True)
            if measurement.snow_depth_m > 0.0
            else "снега нет"
        )
        return f"замер {moment_text(moment, zone)} (льда нет, {observed})"
    parts = [f"лёд {cm_text(measurement.ice_thickness_m)}"]
    if snow is not None:
        parts.append(
            snow_layer_text(
                measurement.snow_depth_m,
                slush=measurement.slush,
                slush_depth_m=measurement.slush_depth_m,
            )
        )
    return f"замер {moment_text(moment, zone)} ({', '.join(parts)})"


def _hour_at(series: HourlySeries, moment: datetime) -> int | None:
    """Индекс первого часа ряда не раньше ``moment``; ``None`` — за ним ряд кончается.

    Наблюдение — минута внутри часа, а ряд живёт часами: замер встаёт в первый час,
    наступивший в свой момент или позже, и дальше считается по нему (1.6). Раньше
    начала ряда слоя ставить негде — тогда это его первый час, и о сдвиге говорит
    :func:`_snow_note` (P7).
    """
    for index, point in enumerate(series.points):
        if point.time_utc >= moment:
            return index
    return None


def _measurement_plan(
    config: Config, location: LocationConfig, seed: _Seed, series: HourlySeries
) -> _MeasurementPlan:
    """Разложить полевые замеры локации по ряду: зёрна расчёта и хроника отчёта (1.6, 1.10).

    Замер, задавший старт (``seed.measurement``), стоит в состоянии расчёта, но
    получает здесь и своё зерно: с его часа состояние берётся из наблюдения ещё раз,
    поэтому снег замера встаёт и тогда, когда ряд начинается позже него (сдвиг
    называет :func:`_snow_note`). Ряд, заведённый раньше наблюдения (``seed.history``),
    замер стартом не заводит: он возвращает лёд к измеренному своим часом, и отчёт
    различает эти ветви флагами записи (``starts``, ``ice_reset``, ``snow_reset``; 1.10),
    а не словами о заведении. Прочие замеры встают своими часами, а замер, до которого
    ряд не дотянулся, в ряд не встаёт — судьбу каждого называет след в расчёте (P7,
    :meth:`~icewizard.report.model.MeasurementRecord.effect_text`).

    Из двух замеров, просящихся в один час, ряд берёт поздний: он знает о том же
    часе больше (P7). Замеры строго до начала расчёта пропускаются: их состояние
    перебито замером-стартом или начальным состоянием (1.8.A).
    """
    zone = location.timezone
    main = seed.measurement
    order = sorted(location.measurements, key=lambda item: item.moment(zone))
    hour_of: dict[int, Measurement] = {}
    for measurement in reversed(order):
        anchor = measurement.moment(zone)
        if measurement is not main:
            if anchor < seed.start:
                continue
        else:
            anchor = max(anchor, seed.start)
        index = _hour_at(series, anchor)
        if index is not None and index not in hour_of:
            hour_of[index] = measurement
    snow_of: dict[int, _SnowObservation] = {}
    for index, measurement in hour_of.items():
        snow = _observed_snow(config, location, measurement)[0]
        if snow is not None:
            snow_of[index] = snow
    seeds = tuple(
        StateSeed(
            index=index,
            h_ice_m=measurement.ice_thickness_m,
            column=snow_of[index].column if index in snow_of else None,
        )
        for index, measurement in sorted(hour_of.items())
    )
    records: list[MeasurementRecord] = []
    for measurement in order:
        index = next((key for key, item in hour_of.items() if item is measurement), None)
        starts = (
            index is not None
            and measurement is main
            and measurement.ice_thickness_m is not None
            and not seed.history
        )
        records.append(
            MeasurementRecord(
                moment=measurement.moment(zone),
                snow_depth_m=measurement.snow_depth_m,
                ice_thickness_m=measurement.ice_thickness_m,
                slush=measurement.slush,
                slush_depth_m=measurement.slush_depth_m,
                applied_at=None if index is None else series.points[index].time_utc,
                starts=starts,
                ice_reset=(
                    index is not None
                    and measurement.ice_thickness_m is not None
                    and not starts
                ),
                snow_reset=index in snow_of,
            )
        )
    return _MeasurementPlan(
        seeds=seeds,
        records=tuple(records),
        start_index=next((key for key, item in hour_of.items() if item is main), None),
    )


def _snow_note(
    snow: _SnowObservation | None,
    index: int | None,
    states: StateSeries,
    series: HourlySeries,
    zone: str | None,
    *,
    slush: bool = True,
) -> str:
    """Чем кончилось наблюдение снега: применён (молча), домёрз, позже или не удержался.

    Молчание здесь — только у слоя, вставшего на свой час: P7 не позволяет ни
    сдвиг наблюдения, ни его пропажу оставить читателю отчёта на догадки.

    ``slush`` — ведётся ли снежура (``snow.slush``): при ней слой, которого нет на
    конце часа, мог не пропасть, а уйти в лёд (1.8.E п.9) — об этом отчёт говорит
    словом «домёрз», а не «не удержался».
    """
    if snow is None:
        return ""
    when = moment_text(snow.moment, zone)
    if index is None:
        last = series.last_utc
        where = f" (ряд кончается {last.date().isoformat()})" if last is not None else ""
        return f"снег наблюдения {when} не применён: расчёт кончается раньше этого часа{where}"
    point = states.points[index]
    if snow.h_snow_m > 0.0 and point.h_snow_m <= 0.0:
        if slush and point.h_ice_m > 0.0 and point.dh_ice_m > 0.0:
            return (
                f"снег наблюдения {when} домёрз: к концу часа слой ушёл в лёд снежурой (1.8.E п.9)"
            )
        return f"снег наблюдения {when} не удержался: на этот час модель льда не видит (1.8.E п.5)"
    applied = series.points[index].time_utc
    if applied > snow.moment:
        return (
            f"снег наблюдения {when} применён с {moment_text(applied, zone)}: раньше этого часа "
            "расчёт не заведён (1.8.A)"
        )
    return ""


def _clip_span(
    series: HourlySeries, settings: RunSettings, *, location_id: str
) -> tuple[datetime, datetime]:
    """Границы окна отчёта внутри ряда (FR-15, FR-32, ICE-77).

    Разогрев состояния идёт до начала окна отчёта и в отчёт не попадает: он
    говорит о запрошенном периоде вместе с горизонтом архива
    (:attr:`RunSettings.report_start`), если тот задан. Если в окне нет ни одного
    часа — «данных нет» (FR-35), а не пустая строка отчёта.
    """
    first, last = series.first_utc, series.last_utc
    if first is None or last is None:
        raise NoDataError(f"{location_id}: ряд пуст: считать нечего")
    start, end = max(settings.report_start, first), min(settings.last_hour, last)
    if end < start:
        raise NoDataError(
            f"{location_id}: данных за окно отчёта {settings.report_text()} нет: ряд покрывает "
            f"{first.date().isoformat()}…{last.date().isoformat()} (UTC)"
        )
    return start, end


def _clip_states(
    states: StateSeries, series: HourlySeries, start: datetime, end: datetime
) -> StateSeries:
    """Состояния часов ``start…end``: часы выбираются по ряду, поэтому длины не разъедутся.

    Так режутся и ядро, и пресеты коридора (ICE-50): индексы состояний остаются
    индексами часов, а значит целевой час ранжирования указывает на один и тот же
    момент у всех моделей.
    """
    indexes = [index for index, point in enumerate(series.points) if start <= point.time_utc <= end]
    return StateSeries(
        model=states.model,
        step_seconds=states.step_seconds,
        points=tuple(states.points[index] for index in indexes),
    )


def _water_column(
    config: Config,
    location: LocationConfig,
    archive: HourlySeries,
    state_start: datetime,
    settings: RunSettings,
) -> WaterColumn | None:
    """Водный столб на час старта расчёта (1.8.B): глубина, остывание и температура (ICE-103).

    Температура на начало ряда берётся из того же ряда остывания, каким ищется
    ледостав (``onset.strategy: water_cooling``), — считается он по всему архиву, а
    берётся значение на час старта: вода в расчёте не начинается заново с четырёх
    градусов, она продолжается с того места, где её застал старт. Раздела ``onset``
    нет (``find_onset`` не звали) — нет и столба: считать остывание нечем (P7), и
    ``integrate`` получит ``water=None``, то есть прежнее поведение снега в воде.
    Ряд остывания описывает воду **без** льда, поэтому столб, заведённый со льдом на
    воде (``initial_state`` или замер), у нуля ставит вызывающий (1.8.B, ICE-112).
    """
    if config.onset is None:
        return None
    params = config.onset.params()
    temps = water_temperature_series(
        archive.to_forcing(),
        depth_m=location.depth_m,
        params=params,
        step_seconds=settings.step_seconds,
    )
    index = next(
        (
            position
            for position, point in enumerate(archive.points)
            if point.time_utc >= state_start
        ),
        len(temps),
    )
    #: Столб начинает с температуры на **начало** часа старта — последний посчитанный час
    #: ряда до него (``None`` у первого часа архива: там начало и есть ``water_temp_start_c``).
    return WaterColumn(
        depth_m=location.depth_m,
        params=params,
        temp_start_c=temps[index - 1] if index > 0 and temps else None,
    )


def _preset_states(
    config: Config,
    location: LocationConfig,
    settings: RunSettings,
    merged: HourlySeries,
    forcing: Sequence[Forcing],
    state: IceState,
    span: tuple[datetime, datetime],
    seeds: Sequence[StateSeed] = (),
    water: WaterColumn | None = None,
) -> dict[str, StateSeries]:
    """Посчитать эмпирические пресеты по тем же данным — «коридор» отчёта (ICE-50).

    Данные, начальное состояние и параметры берутся те же, что у ядра: коридор
    обязан отличаться только моделью, иначе разброс показывал бы не выбор модели,
    а разницу входов. Полевые замеры (§1.6) приходят сюда теми же
    :class:`~icewizard.state.StateSeed`, что и ядру, — иначе пресеты считали бы лёд
    и снег не по замеру, и коридор разошёлся бы с ядром по входу, а не по модели.
    Пресет, совпавший с моделью прогона (``--model stefan``), считается наравне с
    остальными: тогда его число в коридоре и в строке рейтинга совпадут, и это
    видно, а не скрыто (P7). ``water`` — тот же водный столб (1.8.B), что у ядра:
    пресеты берут из него один снег, а в льде воду не слушают (``WATER_BLIND_MODELS``,
    ICE-123) — иначе тёплый столб гасил бы их рост, и коридор показывал бы нули
    вместо разброса моделей.
    """
    corridor: dict[str, StateSeries] = {}
    for name in PRESET_MODELS:
        preset = integrate(
            forcing,
            model=config.model(name),
            init_state=state,
            step_seconds=settings.step_seconds,
            melt=config.melt_params() if settings.with_melt else None,
            snow=config.snow_params(location),
            water=water,
            seeds=seeds,
        )
        corridor[name] = _clip_states(preset, merged, *span)
    return corridor


def _endpoint_point(provider: ProviderConfig, *, forecast: bool) -> ProviderPoint:
    """Точка запроса к источнику: для архива — станция, для прогноза — пункт (FR-03).

    Поля записи источника служат провайдерам значениями по умолчанию, но прогон
    передаёт их явно: точка вызова важнее записи (FR-03), а одна запись может
    обслуживать несколько локаций — каждая должна получить свою.
    """
    endpoint = provider.forecast if forecast else provider.archive
    return ProviderPoint(
        station_code=provider.station_code,
        settlement=provider.settlement if forecast else None,
        latitude=endpoint.latitude,
        longitude=endpoint.longitude,
    )


def provider_points(provider: ProviderConfig) -> tuple[ProviderPoint, ProviderPoint]:
    """Точки запроса записи ``providers[]``: ``(архив, прогноз)`` — разные точки (FR-03).

    Нужны тому, кто говорит с источником без прогона (``icewizard fetch``, ICE-44):
    правило «архив — по станции, прогноз — по пункту» описано здесь один раз,
    чтобы команда не собирала точки по-своему.
    """
    return (
        _endpoint_point(provider, forecast=False),
        _endpoint_point(provider, forecast=True),
    )


def _point_text(provider: ProviderConfig) -> str:
    """Подпись точки данных для отчёта: станция и, если иная, точка прогноза (FR-37)."""
    archive, forecast = str(provider.archive), str(provider.forecast)
    if forecast and forecast != archive:
        return f"архив {archive}; прогноз {forecast}"
    return archive or forecast or (provider.settlement or provider.station_code)


def _global_thresholds(config: Config) -> RankingThresholds:
    """Пороги прогона для шапки отчёта (FR-39, ICE-34).

    В шапке — глобальные значения ``safety``/``snow``: пороги локации могут быть
    переопределены (``locations[].thresholds``), но строка отчёта говорит о
    прогоне целиком, а локальные значения печатает команда ``locations``.
    """
    return RankingThresholds(
        min_ice_m=config.safety.min_ice_m,
        comfortable_ice_m=config.safety.comfortable_ice_m,
        snow_max_m=config.snow.max_depth_m,
    )


def _wind_blow_threshold(config: Config, location: LocationConfig) -> float | None:
    """Порог сноса снега ветром для дорожки ветра (1.8.E п.10, ICE-135).

    Порог берётся у параметров снега локации — той же настройкой, по которой считает
    модель (:meth:`Config.snow_params`), — и уходит в отчёт, чтобы вёрстка подписала
    его на дорожке ветра. ``None`` — снос в этом прогоне не считается вовсе
    (``snow.enabled`` или ``snow.wind_blow`` выключены): порог, по которому ничего не
    решается, на картинке обещал бы правило, которого прогон не применяет (P7).
    """
    params = config.snow_params(location)
    if not params.enabled or not params.wind_blow:
        return None
    return params.wind_blow_threshold_ms


def _model_params(config: Config) -> dict[str, float]:
    """Числовые параметры модели из конфига для отчёта (FR-32): имя → значение.

    Берётся только то, что задано в ``models.<имя>``: умолчания модели себя не
    называют, а нечисловые параметры (альбедо, ``solar``) описывает модель, а не
    таблица параметров отчёта (P1).
    """
    values = config.models.get(config.general.model, {})
    return {
        name: float(value)
        for name, value in sorted(values.items())
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
