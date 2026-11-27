"""Остывание воды и начало льдообразования (1.8.B, FR-14, FR-18).

Модель перемешанного водного столба отвечает на вопрос «когда встал лёд»:
глубина входит именно здесь (FR-18) — теплоёмкость столба
``C_w = ρ_w · c_p,w · depth_m`` задаёт инерцию, а баланс
``dT_w/dt = h_bulk · (T_air − T_w) / C_w`` — скорость остывания. Мелкая вода
(2 м) выхолаживается за сутки, глубокая (20 м) — за недели, поэтому одна и та же
погода даёт разные даты ледостава.

Тот же столб работает и **в расчёте** (:class:`WaterColumn`, ``integrate(..., water=...)``):
пока вода теплее нуля, снег, попавший в неё, тает за счёт её теплоты (``h_bulk·T_w/L``),
а не ложится снежурой; теплота, отданная снегу и утонувшему под ним льду, охлаждает
столб тем же счётом, что и воздух. Поэтому у снегопада над мелкой и глубокой водой
разный исход: мелкая вода успела остыть — снег лежит в ней снежурой, глубокая ещё
хранит теплоту — снег сходит в воду.

Стратегии поиска (``onset.strategy``, 1.8.B):

* ``water_cooling`` (**по умолчанию**) — интегрирование ``T_w`` от
  ``onset.season_start``; лёд появляется в час, когда ``T_w`` достигла 0 °C при
  ``T_air < 0 °C``;
* ``air_temp_negative`` — первый суточный блок, средняя ``T_air`` которого ниже
  ``onset.air_temp_threshold_c`` (без учёта глубины);
* ``fdd_threshold`` — накопление FDD от ``season_start`` до
  ``onset.fdd_threshold_k_day``.

Пропуски температуры не подменяются нулём (P7): час без данных не меняет ``T_w``
и только увеличивает :attr:`OnsetResult.gap_count`. Модуль не ходит в сеть и не
читает файлы (P2) — на вход идёт готовый часовой ряд
:class:`~icewizard.models.base.Forcing`.

Первый час ряда, в котором условие стратегии выполнено, задаёт
:attr:`OnsetResult.index`; ``onset_at`` — момент **начала** этого часа
(``series_start + index · step_seconds``). Найденное состояние — ``h₀ = 0``
(1.8.A п.4, ``initial_state: auto``): дальше лёд растёт моделью 1.8.C.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .models.base import Forcing, IceState
from .units import (
    C_P_W_J_KG_K,
    L_FUSION_J_KG,
    RHO_W_KG_M3,
    SECONDS_PER_DAY,
    SECONDS_PER_HOUR,
    k_s_to_c_day,
)

__all__ = [
    "DEFAULT_AIR_TEMP_THRESHOLD_C",
    "DEFAULT_BULK_COEFFICIENT_W_M2K",
    "DEFAULT_FDD_THRESHOLD_K_DAY",
    "DEFAULT_STRATEGY",
    "DEFAULT_WATER_TEMP_START_C",
    "MIN_BLOCK_COVERAGE",
    "ONSET_STRATEGIES",
    "OnsetParams",
    "OnsetResult",
    "WaterColumn",
    "find_onset",
    "water_column_heat_capacity_j_m2k",
    "water_melt_flux_kg_m2_s",
    "water_temp_step_c",
    "water_temperature_series",
]

#: Стратегии начала льдообразования (1.8.B): от температуры воды, от мороза, от FDD.
ONSET_STRATEGIES: frozenset[str] = frozenset(
    {
        "water_cooling",
        "air_temp_negative",
        "fdd_threshold",
    }
)

DEFAULT_STRATEGY: str = "water_cooling"
"""Стратегия по умолчанию — с учётом глубины (1.8.B)."""

DEFAULT_BULK_COEFFICIENT_W_M2K: float = 15.0
"""Объёмный коэффициент теплоотдачи через поверхность, Вт/(м²·К).

.. note::
   Значение оценочное (``[!]``): калибруется по фактическим датам ледостава
   (Q9, ICE-49).
"""

DEFAULT_FDD_THRESHOLD_K_DAY: float = 5.0
"""Порог накопленных FDD для стратегии ``fdd_threshold``, К·сут."""

DEFAULT_AIR_TEMP_THRESHOLD_C: float = 0.0
"""Порог суточной средней температуры для ``air_temp_negative``, °C."""

DEFAULT_WATER_TEMP_START_C: float = 4.0
"""Температура воды на ``season_start`` для ``initial_state: auto``, °C.

.. note::
   Оценка (``[!]``): вода после осеннего перемешивания близка к 4 °C (плотность
   максимальна). Если известна измеренная температура — она задаётся в
   ``initial_state: {date, water_temp_c}`` (1.8.A п.3) и приходит сюда как
   ``water_temp_start_c``.
"""

MIN_BLOCK_COVERAGE: float = 0.5
"""Минимальная доля часов с данными внутри суток ``air_temp_negative`` (P7)."""


@dataclass(frozen=True)
class OnsetParams:
    """Параметры поиска начала льдообразования (раздел ``onset`` конфига)."""

    strategy: str = DEFAULT_STRATEGY
    season_start: date | None = None
    fdd_threshold_k_day: float = DEFAULT_FDD_THRESHOLD_K_DAY
    bulk_coefficient_w_m2k: float = DEFAULT_BULK_COEFFICIENT_W_M2K
    air_temp_threshold_c: float = DEFAULT_AIR_TEMP_THRESHOLD_C
    water_temp_start_c: float = DEFAULT_WATER_TEMP_START_C


@dataclass(frozen=True)
class OnsetResult:
    """Итог поиска начала льдообразования (1.8.A п.4, 1.8.B)."""

    strategy: str
    index: int | None
    """Номер часа, в котором условие стратегии выполнено; ``None`` — не найдено."""

    series_start: datetime | None = None
    """Момент начала ряда; нужен для перевода :attr:`index` в дату."""

    onset_at: datetime | None = None
    """Дата и время начала часа :attr:`index` (``None``, если не найдено)."""

    water_temp_start_c: float | None = None
    """``T_w`` на начало ряда (только ``water_cooling``)."""

    water_temp_c: float | None = None
    """``T_w`` на конец часа :attr:`index` (только ``water_cooling``)."""

    air_temp_c: float | None = None
    """Характерная температура воздуха: час ледостава / суточная средняя."""

    fdd_k_day: float = 0.0
    """Накопленные FDD на момент ледостава, К·сут (для ``fdd_threshold``)."""

    gap_count: int = 0
    """Сколько часов ряда пропущено из-за отсутствия температуры (P7)."""

    @property
    def found(self) -> bool:
        """Найдено ли начало льдообразования."""
        return self.index is not None

    @property
    def initial_state(self) -> IceState:
        """Начальное состояние ``auto``: лёд начинается с нуля (1.8.A п.4)."""
        return IceState()


def water_column_heat_capacity_j_m2k(depth_m: float) -> float:
    """Теплоёмкость водного столба ``C_w = ρ_w · c_p,w · depth_m``, Дж/(м²·К)."""
    if depth_m <= 0.0:
        raise ValueError(f"depth_m должно быть положительным, получено {depth_m}")
    return RHO_W_KG_M3 * C_P_W_J_KG_K * float(depth_m)


def water_melt_flux_kg_m2_s(water_temp_c: float, *, params: OnsetParams | None = None) -> float:
    """Сколько снега вода съедает в секунду, кг/(м²·с) — плавление за счёт её теплоты (1.8.B).

    .. code-block:: text

        h_melt = h_bulk · max(0, T_w) / L

    Тот же объёмный коэффициент ``h_bulk``, которым вода остывает через поверхность
    (1.8.B), переносит её теплоту и в снег, попавший в воду: ``T_w`` — движущая сила,
    ``L`` — теплота плавления. У нуля и ниже поток нулевой: вода теплоты не отдаёт, и
    снег в ней не тает (ложится снежурой, 1.8.E п.9).
    """
    active = params or OnsetParams()
    return active.bulk_coefficient_w_m2k * max(0.0, float(water_temp_c)) / L_FUSION_J_KG


def water_temp_step_c(
    water_temp_c: float,
    air_temp_c: float,
    *,
    depth_m: float,
    params: OnsetParams | None = None,
    dt_s: float = SECONDS_PER_HOUR,
    sink_j_m2: float = 0.0,
) -> float:
    """Температура воды на конец шага, °C (1.8.B), с учётом отданной теплоты.

    ``sink_j_m2`` — теплота часа, которую вода отдала не воздуху, а снегу и льду:
    она ушла на плавление снега, попавшего в воду, и на тонкий лёд, утонувший под
    снегопадом. Считается тем же столбом ``C_w``, поэтому теплота, отданная снегу,
    охлаждает воду ровно так же, как мороз с поверхности.

    Ниже нуля ``T_w`` не опускается: у нуля вода отдаёт теплоту кристаллизации, и
    дальше остывание описывает рост льда (1.8.C).
    """
    active = params or OnsetParams()
    capacity = water_column_heat_capacity_j_m2k(depth_m)
    warming_w_m2 = active.bulk_coefficient_w_m2k * (float(air_temp_c) - float(water_temp_c))
    return max(0.0, float(water_temp_c) + (warming_w_m2 * dt_s - float(sink_j_m2)) / capacity)


def water_temperature_series(
    forcing: Iterable[Forcing],
    *,
    depth_m: float,
    params: OnsetParams | None = None,
    step_seconds: float = SECONDS_PER_HOUR,
) -> tuple[float, ...]:
    """Температура воды ``T_w`` на конец каждого часа, °C (1.8.B).

    Шаг — явная схема Эйлера: ``ΔT_w = h_bulk · (T_air − T_w) / C_w · Δt``
    (:func:`water_temp_step_c`). ``T_w`` не опускается ниже 0 °C: достигнув нуля,
    вода начинает отдавать теплоту кристаллизации, и дальше охлаждение описывает
    рост льда (1.8.C). Час без температуры не меняет ``T_w`` — пропуск не
    подменяется нулём (P7). Снег в этом ряду не участвует: поиску ледостава снег
    не нужен, а в расчёте столб ведёт :class:`WaterColumn` — там теплота,
    отданная снегу, из той же теплоты и вычитается.
    """
    active = params or OnsetParams()
    water_temp = float(active.water_temp_start_c)
    series: list[float] = []
    for hour in forcing:
        if hour.temp_c is not None:
            water_temp = water_temp_step_c(
                water_temp,
                float(hour.temp_c),
                depth_m=depth_m,
                params=active,
                dt_s=step_seconds,
            )
        series.append(water_temp)
    return tuple(series)


@dataclass(frozen=True)
class WaterColumn:
    """Водный столб в расчёте льда и снега: глубина, остывание и теплота для снега (1.8.B).

    В :func:`find_onset` вода только выбирает час старта; в
    :func:`~icewizard.state.integrate` она живёт рядом с состоянием льда
    (``water=WaterColumn(...)``) и решает три вещи: тает ли снег, попавший в воду
    (:meth:`melt_kg_m2`), сколько теплоты он у неё отнимает (:meth:`step`) и сколько
    её остаётся морозу (``T_w = 0`` — вода теплоты не отдаёт).

    ``temp_start_c`` — температура на начало ряда: у ряда, заведённого найденным
    ледоставом, это ноль (вода уже остыла), а у ряда от начала архива — значение
    того же ряда остывания на час старта (``onset.water_temp_start_c``, если не
    задано своё).
    """

    depth_m: float
    params: OnsetParams = OnsetParams()
    temp_start_c: float | None = None

    @property
    def heat_capacity_j_m2k(self) -> float:
        """Теплоёмкость столба ``C_w``, Дж/(м²·К)."""
        return water_column_heat_capacity_j_m2k(self.depth_m)

    @property
    def start_temp_c(self) -> float:
        """Температура на начало ряда, °C: своя или ``onset.water_temp_start_c``."""
        if self.temp_start_c is None:
            return float(self.params.water_temp_start_c)
        return float(self.temp_start_c)

    def melt_kg_m2(self, water_temp_c: float, dt_s: float) -> float:
        """Сколько снега вода успевает растопить за шаг, кг/м² (1.8.B).

        Поток :func:`water_melt_flux_kg_m2_s` за ``dt_s`` секунд, ограниченный
        теплотой, которая у воды есть: больше ``C_w · T_w / L`` шаг растопить не
        может — иначе вода ушла бы ниже нуля, а нуль она держит (``T_w`` не
        опускается ниже нуля, 1.8.B). Сколько из этого съест сам слой, решает
        модуль снега: у него масса слоя ограничена.
        """
        melt_kg_m2 = water_melt_flux_kg_m2_s(water_temp_c, params=self.params) * float(dt_s)
        heat_kg_m2 = self.heat_capacity_j_m2k * max(0.0, float(water_temp_c)) / L_FUSION_J_KG
        return min(melt_kg_m2, heat_kg_m2)

    def step(
        self,
        water_temp_c: float,
        air_temp_c: float,
        dt_s: float = SECONDS_PER_HOUR,
        *,
        sink_j_m2: float = 0.0,
    ) -> float:
        """Температура воды на конец шага, °C — :func:`water_temp_step_c` для этого столба."""
        return water_temp_step_c(
            water_temp_c,
            air_temp_c,
            depth_m=self.depth_m,
            params=self.params,
            dt_s=dt_s,
            sink_j_m2=sink_j_m2,
        )


def _onset_at(
    series_start: datetime | None, index: int | None, step_seconds: float
) -> datetime | None:
    """Момент начала часа ``index`` (``series_start`` задаёт владелец ряда)."""
    if series_start is None or index is None:
        return None
    return series_start + timedelta(seconds=index * step_seconds)


def _gaps(hours: Sequence[Forcing]) -> int:
    """Часы ряда без температуры (пропуски, P7)."""
    return sum(1 for hour in hours if hour.temp_c is None)


def _water_cooling(
    hours: Sequence[Forcing],
    *,
    depth_m: float,
    params: OnsetParams,
    series_start: datetime | None,
    step_seconds: float,
) -> OnsetResult:
    """``water_cooling``: ``T_w`` достигла 0 °C при ``T_air < 0 °C`` (1.8.B)."""
    temps = water_temperature_series(
        hours, depth_m=depth_m, params=params, step_seconds=step_seconds
    )
    gap_count = _gaps(hours)
    for index, (water_temp_c, hour) in enumerate(zip(temps, hours, strict=True)):
        air_temp_c = hour.temp_c
        if water_temp_c <= 0.0 and air_temp_c is not None and float(air_temp_c) < 0.0:
            return OnsetResult(
                strategy=params.strategy,
                index=index,
                series_start=series_start,
                onset_at=_onset_at(series_start, index, step_seconds),
                water_temp_start_c=float(params.water_temp_start_c),
                water_temp_c=water_temp_c,
                air_temp_c=float(air_temp_c),
                gap_count=gap_count,
            )
    return OnsetResult(
        strategy=params.strategy,
        index=None,
        series_start=series_start,
        water_temp_start_c=float(params.water_temp_start_c),
        water_temp_c=temps[-1] if temps else None,
        gap_count=gap_count,
    )


def _air_temp_negative(
    hours: Sequence[Forcing],
    *,
    params: OnsetParams,
    series_start: datetime | None,
    step_seconds: float,
) -> OnsetResult:
    """``air_temp_negative``: первые холодные сутки без учёта глубины (1.8.B).

    Сутки считаются от начала ряда блоками по ``SECONDS_PER_DAY``; неполный
    последний блок оценивается по доступным часам. Блок с покрытием меньше
    :data:`MIN_BLOCK_COVERAGE` пропускается — средняя по нему не строится (P7).
    """
    hours_per_day = max(1, round(SECONDS_PER_DAY / step_seconds))
    gap_count = _gaps(hours)
    for block_start in range(0, len(hours), hours_per_day):
        block = hours[block_start : block_start + hours_per_day]
        temps = [float(hour.temp_c) for hour in block if hour.temp_c is not None]
        if len(temps) < MIN_BLOCK_COVERAGE * len(block):
            continue
        mean_c = sum(temps) / len(temps)
        if mean_c < params.air_temp_threshold_c:
            return OnsetResult(
                strategy=params.strategy,
                index=block_start,
                series_start=series_start,
                onset_at=_onset_at(series_start, block_start, step_seconds),
                air_temp_c=mean_c,
                gap_count=gap_count,
            )
    return OnsetResult(
        strategy=params.strategy, index=None, series_start=series_start, gap_count=gap_count
    )


def _fdd_threshold(
    hours: Sequence[Forcing],
    *,
    params: OnsetParams,
    series_start: datetime | None,
    step_seconds: float,
) -> OnsetResult:
    """``fdd_threshold``: накопление FDD до порога (1.8.B)."""
    accumulated_k_s = 0.0
    gap_count = _gaps(hours)
    for index, hour in enumerate(hours):
        if hour.temp_c is None:
            continue
        accumulated_k_s += max(0.0, -float(hour.temp_c)) * step_seconds
        fdd_k_day = k_s_to_c_day(accumulated_k_s)
        if fdd_k_day >= params.fdd_threshold_k_day:
            return OnsetResult(
                strategy=params.strategy,
                index=index,
                series_start=series_start,
                onset_at=_onset_at(series_start, index, step_seconds),
                air_temp_c=float(hour.temp_c),
                fdd_k_day=fdd_k_day,
                gap_count=gap_count,
            )
    return OnsetResult(
        strategy=params.strategy,
        index=None,
        series_start=series_start,
        fdd_k_day=k_s_to_c_day(accumulated_k_s),
        gap_count=gap_count,
    )


def find_onset(
    forcing: Sequence[Forcing],
    *,
    depth_m: float,
    params: OnsetParams | None = None,
    series_start: datetime | None = None,
    step_seconds: float = SECONDS_PER_HOUR,
) -> OnsetResult:
    """Найти начало льдообразования выбранной стратегией (1.8.B).

    ``forcing`` — часовой ряд, ``series_start`` — момент его первого часа (ряд
    обычно уже обрезан по ``onset.season_start``: раньше этой даты
    льдообразование не ищем). Ряд без температуры даёт ``found == False``, а не
    исключение: «ледостава не найдено» — валидный результат расчёта.
    """
    hours = list(forcing)
    active = params or OnsetParams()
    if active.strategy not in ONSET_STRATEGIES:
        known = ", ".join(sorted(ONSET_STRATEGIES))
        raise ValueError(
            f"неизвестная стратегия старта сезона {active.strategy!r}; известны: {known}"
        )
    if active.strategy == "water_cooling":
        return _water_cooling(
            hours,
            depth_m=depth_m,
            params=active,
            series_start=series_start,
            step_seconds=step_seconds,
        )
    if active.strategy == "air_temp_negative":
        return _air_temp_negative(
            hours, params=active, series_start=series_start, step_seconds=step_seconds
        )
    return _fdd_threshold(
        hours, params=active, series_start=series_start, step_seconds=step_seconds
    )
