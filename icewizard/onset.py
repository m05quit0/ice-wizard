"""Остывание воды и начало льдообразования (1.8.B, FR-14, FR-18).

Модель перемешанного водного столба отвечает на вопрос «когда встал лёд»:
глубина входит именно здесь (FR-18) — теплоёмкость столба
``C_w = ρ_w · c_p,w · depth_m`` задаёт инерцию, а баланс
``dT_w/dt = h_bulk · (T_air − T_w) / C_w`` — скорость остывания. Мелкая вода
(2 м) выхолаживается за сутки, глубокая (20 м) — за недели, поэтому одна и та же
погода даёт разные даты ледостава.

Вся глубина в теплообмене участвует, пока вода тепла; у четырёх градусов вода
самая плотная, холодная поверхность перестаёт мешаться с глубьём, и остывает уже
один перемешанный слой ``onset.mixed_layer_depth_m``
(:func:`active_layer_depth_m`, ICE-125). Отсюда две ступени остывания: длинная
(вся глубина — и потому глубина водоёма сдвигает сезон на недели) и короткая
(слой перемешивания — последние градусы вода отдаёт за считаные дни, и лёд встаёт
по погоде).

Тот же столб работает и **в расчёте** (:class:`WaterColumn`, ``integrate(..., water=...)``):
пока вода теплее нуля, снег, попавший в неё, тает за счёт её теплоты (``h_bulk·T_w/L``),
а не ложится снежурой; тем же счётом теплоты вода съедает и лёд снизу
(:meth:`WaterColumn.ice_melt_m`, 1.8.D), а теплота, отданная снегу, льду и утонувшему
под снегопадом льду, охлаждает столб так же, как воздух. Поэтому у снегопада над
мелкой и глубокой водой разный исход: мелкая вода успела остыть — снег лежит в ней
снежурой, глубокая ещё хранит теплоту — снег сходит в воду. Отсюда же и правило
роста (1.8.B): лёд не нарастает, пока ``T_w`` выше нуля, — мороз часа вода отняла бы
у нового льда тут же (гейт ставит :func:`~icewizard.state.integrate`).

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
    RHO_ICE_KG_M3,
    RHO_W_KG_M3,
    SECONDS_PER_DAY,
    SECONDS_PER_HOUR,
    k_s_to_c_day,
)

__all__ = [
    "DEFAULT_AIR_TEMP_THRESHOLD_C",
    "DEFAULT_BULK_COEFFICIENT_W_M2K",
    "DEFAULT_FDD_THRESHOLD_K_DAY",
    "DEFAULT_MIXED_LAYER_DEPTH_M",
    "DEFAULT_STRATEGY",
    "DEFAULT_WATER_TEMP_START_C",
    "DEFAULT_WATER_WARMING",
    "DENSITY_MAX_TEMP_C",
    "MIN_BLOCK_COVERAGE",
    "ONSET_STRATEGIES",
    "OnsetParams",
    "OnsetResult",
    "WaterColumn",
    "active_heat_capacity_j_m2k",
    "active_layer_depth_m",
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

DEFAULT_BULK_COEFFICIENT_W_M2K: float = 25.0
"""Объёмный коэффициент теплоотдачи через поверхность, Вт/(м²·К).

.. note::
   Значение оценочное (``[!]``): калибруется по фактическим датам ледостава
   (Q9, ICE-49). Калибровка по 41 полевому замеру владельца (ICE-125) дала
   25 Вт/(м²·К) при слое перемешивания 1.5 м: со прежними 15 вода не успевала
   остыть к тем датам, когда лёд уже стоит (средняя ошибка толщины 2.0 см против
   1.2 см, и в 8 случаях из 18 лёд вместо 3…7 см выходил нулевым). Воздух в
   формуле — один (`T_air`), ветра в ней нет: 25 — это его среднее по погоде
   сезона, а не табличная величина.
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

DENSITY_MAX_TEMP_C: float = 4.0
"""Температура наибольшей плотности воды, °C: ниже неё столб не мешается (1.8.B, ICE-125)."""

DEFAULT_MIXED_LAYER_DEPTH_M: float = 1.5
"""Толщина слоя, который вода остывает у самого нуля, м (``onset.mixed_layer_depth_m``).

.. note::
   Оценка (``[!]``): 1.5 м — калибровка по 41 полевому замеру владельца вместе с
   ``bulk_coefficient_w_m2k`` (Q9, ICE-125); со слоем 2 м средняя ошибка толщины
   выходит 1.3 см против 1.2 см, а промахов «льда нет, а модель его не видит»
   больше (7 из 18 против 0). Толще двух метров слой последних градусов в этих
   данных не подтверждается: вода не успевает дойти до нуля к датам замера.

Как она работает — см. :func:`active_layer_depth_m`: пока вода тепла, в теплообмене
участвует вся глубина, а у нуля — один перемешанный слой, поэтому последние градусы
вода отдаёт много быстрее, чем первые.
"""

DEFAULT_WATER_WARMING: bool = True
"""Отдаёт ли вода свою теплоту льду снизу (1.8.B → 1.8.D).

Пока ``T_w > 0``, вода греет лёд снизу (``WaterColumn.ice_melt_m``) и не даёт ему
расти, пока он не встал (1.8.B). Опция раздела ``onset`` (``onset.water_warming``):
``false`` возвращает прежнее поведение, когда теплота воды шла только снегу,
попавшему в неё, а лёд её не слушался (ICE-112).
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
    mixed_layer_depth_m: float = DEFAULT_MIXED_LAYER_DEPTH_M
    """Толщина перемешанного слоя: им вода остывает у нуля (1.8.B, ICE-125)."""
    water_warming: bool = DEFAULT_WATER_WARMING
    """Слушает ли лёд воду: ``True`` — при ``T_w > 0`` вода тает лёд снизу и не даёт ему
    расти, пока он не встал (1.8.B, 1.8.D); ``False`` — прежнее поведение (ICE-112)."""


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


def active_layer_depth_m(
    water_temp_c: float,
    *,
    depth_m: float,
    params: OnsetParams | None = None,
) -> float:
    """Толщина слоя, который участвует в теплообмене, м (1.8.B, ICE-125).

    Пока вода тепла, осеннее перемешивание достаёт до дна, и столб остывает всей
    глубиной: ``h = depth_m``. У четырёх градусов вода самая плотная — она уходит
    вниз, и холодная поверхность перестаёт мешаться с глубьём: в теплообмене
    остаётся перемешанный слой ``mixed_layer_depth_m``, а вода под ним держится у
    4 °C и в остывании не участвует. Поэтому последние градусы вода отдаёт во много
    раз быстрее первых, и лёд встаёт по погоде, а не по одной глубине:

    .. code-block:: text

        h(T_w) = m + (depth_m − m) · clamp(T_w / 4 °C),   m = min(mixed_layer_depth_m, depth_m)

    где ``T_w`` не выходит за пределы ``0…4 °C``: выше четырёх градусов вода мешается
    вся, у четырёх — вниз уходит она сама (плотность максимальна), и остывает один
    слой. Мелкий водоём (``depth_m ≤ m``) остывает всей глубиной всегда: мешаться там
    не с чем.

    Оценка ``[!]`` и калибруется вместе с ``h_bulk`` по датам ледостава (Q9): без неё
    столб у нуля остывал бы всей глубиной, и на 5…8 м вода не доходила до нуля к тем
    датам, когда лёд уже стоит (сверка с замерами, ICE-124).
    """
    active = params or OnsetParams()
    layer = min(float(active.mixed_layer_depth_m), float(depth_m))
    ratio = max(0.0, min(1.0, float(water_temp_c) / DENSITY_MAX_TEMP_C))
    return layer + (float(depth_m) - layer) * ratio


def active_heat_capacity_j_m2k(
    water_temp_c: float,
    *,
    depth_m: float,
    params: OnsetParams | None = None,
) -> float:
    """Теплоёмкость активного слоя ``C_w(T_w)``, Дж/(м²·К) — :func:`active_layer_depth_m`."""
    return water_column_heat_capacity_j_m2k(
        active_layer_depth_m(water_temp_c, depth_m=depth_m, params=params)
    )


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
    дальше остывание описывает рост льда (1.8.C). Теплоёмкость шага — теплоёмкость
    **активного слоя** (:func:`active_heat_capacity_j_m2k`, ICE-125): теплота часа
    уходит в воздух с поверхности, и остывает ею тот слой, который с ней перемешан,
    а не вся глубина.
    """
    active = params or OnsetParams()
    capacity = active_heat_capacity_j_m2k(
        float(water_temp_c), depth_m=depth_m, params=active
    )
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
    (``water=WaterColumn(...)``) и решает четыре вещи: тает ли снег, попавший в воду
    (:meth:`melt_kg_m2`), тает ли лёд снизу (:meth:`ice_melt_m`), сколько теплоты за это
    у неё отнимается (:meth:`step`) и сколько её остаётся морозу (``T_w = 0`` — вода
    теплоты не отдаёт).

    ``temp_start_c`` — температура на начало ряда: у ряда, заведённого найденным
    ледоставом, это ноль (вода уже остыла), а у ряда от начала архива — значение
    того же ряда остывания на час старта (``onset.water_temp_start_c``, если не
    задано своё).

    Греет столб только воздух **открытой** воды (:meth:`step`): у воды под стоящим
    льдом поверхность не теплее нуля (:meth:`step_under_ice`, ICE-139), и теплоты
    из оттепели в ней не появляется.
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

    def _meltable_mass_kg_m2(self, water_temp_c: float, dt_s: float) -> float:
        """Сколько массы вода успевает растопить за шаг, кг/м² (1.8.B).

        Поток :func:`water_melt_flux_kg_m2_s` за ``dt_s`` секунд, ограниченный
        теплотой, которая у воды есть: больше ``C_w · T_w / L`` шаг растопить не
        может — иначе вода ушла бы ниже нуля, а нуль она держит (``T_w`` не
        опускается ниже нуля, 1.8.B). Масса одна и для снега, и для льда: теплота
        плавления у воды одна, различается только толщина, которую эта масса даёт
        (:meth:`melt_kg_m2`, :meth:`ice_melt_m`).
        """
        melt_kg_m2 = water_melt_flux_kg_m2_s(water_temp_c, params=self.params) * float(dt_s)
        heat_kg_m2 = self.heat_capacity_j_m2k * max(0.0, float(water_temp_c)) / L_FUSION_J_KG
        return min(melt_kg_m2, heat_kg_m2)

    def melt_kg_m2(self, water_temp_c: float, dt_s: float) -> float:
        """Сколько снега вода успевает растопить за шаг, кг/м² (1.8.B).

        Запас, который вода может отдать (:meth:`_meltable_mass_kg_m2`). Сколько из
        этого съест сам слой, решает модуль снега: у него масса слоя ограничена.
        """
        return self._meltable_mass_kg_m2(water_temp_c, dt_s)

    def ice_melt_m(self, water_temp_c: float, dt_s: float) -> float:
        """Сколько льда вода съедает снизу за шаг, м (1.8.B → 1.8.D).

        Та же масса, что и у снега (:meth:`_meltable_mass_kg_m2`), но выраженная в
        толщине льда: ``Δh = m / ρ_i``. Теплота приходит в лёд из воды, поэтому вода
        остывает на неё так же, как на снег (``step(sink_j_m2=...)``), а теплоты
        сверх ``C_w · T_w`` у неё нет. Опция ``onset.water_warming`` выключает эту
        ветвь целиком: ``false`` — вода теплотою со льдом не делится (ICE-112). Не
        слушают её и модели, которым вода неведома (``models.WATER_BLIND_MODELS`` —
        эмпирические пресеты): их лёд до этой ветви не доходит вовсе (ICE-123).
        """
        if not self.params.water_warming:
            return 0.0
        return self._meltable_mass_kg_m2(water_temp_c, dt_s) / RHO_ICE_KG_M3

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

    def step_under_ice(
        self,
        water_temp_c: float,
        air_temp_c: float,
        dt_s: float = SECONDS_PER_HOUR,
        *,
        sink_j_m2: float = 0.0,
    ) -> float:
        """Температура воды под стоящим льдом, °C (1.8.B, ICE-139).

        Лёд стоит между водой и воздухом — до воды воздух не доходит, и поверхность,
        которой она отдаёт теплоту, не теплее нуля. Поэтому шаг подо льдом считает
        :func:`water_temp_step_c` по ``min(T_air, 0)``: мороз остужает столб как
        прежде, а оттепель его не греет. Греть воду воздухом можно только по открытой
        воде (:meth:`step`) — и набирает она теплоту затем, чтобы отдать её льду
        (1.8.B). Без этого правила у воды подо льдом появлялась бы теплота, которой
        взяться неоткуда: лёд к воде воздуха не пускает, а вода ела бы ею лёд снизу
        (:meth:`ice_melt_m`) и топила бы его, как только снегопад перекрыл бы порог
        (:meth:`~icewizard.snow.SnowCover.smothers_ice`, ICE-103).
        """
        return self.step(water_temp_c, min(float(air_temp_c), 0.0), dt_s, sink_j_m2=sink_j_m2)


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
