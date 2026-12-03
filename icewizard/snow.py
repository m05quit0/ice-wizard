"""Снег на льду: масса слоя, плотность, уплотнение, теплоизоляция и таяние (1.8.E).

Снег ведётся **массой** слоя (кг/м²), а толщина — производная величина:
``h_snow = m_snow / ρ`` (FR-19). Поэтому уплотнение меняет толщину, а не массу, и
масса сохраняется (FR-22). Каждый час модуль делает две вещи:

1. **До шага модели** — накапливает выпавший снег и «старит» слой: плотность
   ``ρ(t) = ρ_new + (ρ_max − ρ_new)·(1 − e^{−t_age/τ})``, толщина считается по ней,
   а теплоизоляция ``R_snow = h_snow / k_snow(ρ)`` попадает в состояние, откуда её
   берёт цепь модели (``IceState.r_snow_m2k_w``, FR-21). Теплопроводность
   ``k_snow = k_snow_w_mk · (ρ/300)`` — линейное приближение, помеченное ``[!]``
   (не сверено с формулой Штурма/Ена); её опорное значение приходит из конфига
   (``models.energy.k_snow_w_mk``), вместе с остальными коэффициентами цепи.
2. **После шага модели** — если поток направлен вниз (таяние), снег тает **первым**
   (1.8.E п.5): в талую воду уходит снег, а лёд утоньшает только остаток энергии.
   Если поток направлен вверх (мороз), первым мёрзнет **снежура** (п.9): вода в её
   порах и унесённый ею снег становятся льдом, поэтому снег на тонком льду не
   отнимает рост, а отдаёт его (``SnowCover.freeze``). Рост снизу, однако, стоит,
   пока слой пропитан водой: энергия часа уходит в его поры, а не в новый лёд под
   слоем, — «слякоть останавливает рост снизу, пока слой слякоти не замёрзнет»
   (ANALYSIS §5.5, §8 п.2). Вниз идёт только остаток энергии после воды пор.

Снег живёт только на льду: над открытой водой он не копится, а лёд, стаявший до
нуля, уносит слой с собой. Исключение — снежура (п.9): снег, попавший в воду (над
открытой водой или на слишком тонкий лёд, который он топит), не сходит, а
пропитывается водой и с первым морозом примерзает к нижнему льду. Вода при этом не
безразлична: пока она теплее нуля, она съедает снег, попавший в неё
(``SnowCover.accumulate``, ``water_melt_kg_m2`` из 1.8.B), — глубокие водоёмы
растапливают снегопад, а остывшие мелкие не успевают, и снежура стоит в воде.
**Сильный снегопад** топит и сам лёд: если за окно ``snow.storm_window_h`` выпало
не меньше ``snow.storm_fresh_kg_m2``, а слой утопил лёд тоньше
``snow.smother_ice_m``, лёд не переживает затопления — вода стоит над ним и
отнимает его теплоту, сутки выходят «льда нет, снежура в воде»
(``SnowCover.smothers_ice``). Данные о снеге — осадки с типом (``Forcing.precip_type``)
плюс температура (FR-20): если типа нет или он не разделён («смешанные», «неизвестно»),
масса берётся по порогу ``snow.rain_snow_threshold_c`` и помечается флагом
``snow_uncertain`` (P7: пропуск температуры массу не домысливает). Измеренная высота
покрова (``Forcing.snow_depth_m``, у rp5 — колонка ``sss``) сравнивается с моделью:
расхождение более чем вдвое — флаг ``snow_mismatch`` (1.8.E п.6). Полевой замер
снега (§1.6) даёт ту же высоту покрова, но не сверяется с моделью, а **заводит**
слой: :meth:`SnowCover.column_from_depth` переводит наблюдённую толщину в массу и
возраст по плотности ``snow.observed_density_kg_m3``. Отсечка
``snow.max_depth_m`` вычисляется по ряду состояний —
:meth:`icewizard.state.StateSeries.snow_blocked` (FR-23).

Модуль не ходит в сеть и не читает файлы (P2): на вход идут готовые
:class:`~icewizard.models.base.Forcing`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .models.base import Forcing, PrecipType
from .models.energy import K_SNOW_W_MK_DEFAULT
from .units import RHO_ICE_KG_M3, RHO_W_KG_M3, SECONDS_PER_HOUR

__all__ = [
    "DEFAULT_COMPACTION_TAU_H",
    "DEFAULT_DENSITY_MAX_KG_M3",
    "DEFAULT_DENSITY_NEW_KG_M3",
    "DEFAULT_MAX_DEPTH_M",
    "DEFAULT_OBSERVED_DENSITY_KG_M3",
    "DEFAULT_RAIN_SNOW_THRESHOLD_C",
    "DEFAULT_SLUSH_DENSITY_KG_M3",
    "DEFAULT_SMOTHER_ICE_M",
    "DEFAULT_STORM_FRESH_KG_M2",
    "DEFAULT_STORM_WINDOW_H",
    "FLOODING_LOAD_KG_M2_PER_M",
    "SNOW_DENSITY_REFERENCE_KG_M3",
    "SNOW_MISMATCH_FACTOR",
    "SNOW_MISMATCH_FLOOR_M",
    "SnowColumn",
    "SnowCover",
    "SnowParams",
    "SnowStep",
]

# --- Значения по умолчанию (раздел ``snow`` конфига, 1.6) ---------------------
DEFAULT_DENSITY_NEW_KG_M3: float = 100.0
"""Плотность свежевыпавшего снега, кг/м³."""

DEFAULT_DENSITY_MAX_KG_M3: float = 400.0
"""Предел уплотнения: старше этого плотность не растёт, кг/м³."""

DEFAULT_COMPACTION_TAU_H: float = 120.0
"""Характерное время уплотнения ``τ``, ч (пять суток)."""

DEFAULT_RAIN_SNOW_THRESHOLD_C: float = 0.5
"""Выше этой температуры осадки без типа считаются дождём, °C."""

DEFAULT_MAX_DEPTH_M: float = 0.05
"""Отсечка по глубине снега: глубже — ``snow_blocked``, м (FR-23)."""

SNOW_DENSITY_REFERENCE_KG_M3: float = 300.0
"""Плотность, при которой ``k_snow`` равен опорному значению, кг/м³ (1.8.E п.3)."""

DEFAULT_OBSERVED_DENSITY_KG_M3: float = SNOW_DENSITY_REFERENCE_KG_M3
"""Плотность наблюдённого полевого слоя снега, кг/м³ (``snow.observed_density_kg_m3``).

Полевой замер даёт **толщину** снега, а модель ведёт слой массой, поэтому
наблюдение переводится в массу по этой плотности (:meth:`SnowCover.column_from_depth`).
По умолчанию берётся справочная плотность 1.8.E п.3: слой, лежащий на льду,
пришёл сюда не свежевыпавшим, а уже уплотнённым — тогда 5 см наблюдения дают
``R_snow`` ≈ 0.25 м²·К/Вт, как и в ориентире 1.8.E п.4.

.. note::
   ``[!]`` Значение — оценка: середину зимы и весеннюю оттепель один и тот же
   слой проходит с разной плотностью, а замер её не сообщает (в ``1.6``
   хранится только толщина). Калибруется вместе с ``k_snow`` (Q9, Q20).
"""

DEFAULT_SLUSH_DENSITY_KG_M3: float = 450.0
"""Плотность снежуры — слоя снега, пропитанного водой, кг/м³ (1.8.E п.9).

Плотность всей массы слоя — снега вместе с водой в порах. Вода занимает пустоты,
и плотность растёт примерно в полтора раза против сухого снега на льду
(300…400 кг/м³, п.2): кубометр снежуры — это 300 кг снега и 150 кг воды в нём.
Отсюда масса воды, которую держит слой: ``m_water = m_snow·(ρ_slush/ρ_snow − 1)``,
а толщина слоя не меняется — воду держит тот же объём (п.9).

.. note::
   ``[!]`` Значение — оценка: замер снежуры даёт разброс от «подтаявший снег»
   до «вода со снегом». Калибруется вместе с ``observed_density`` и ``k_snow``
   (Q9, Q20).
"""

FLOODING_LOAD_KG_M2_PER_M: float = RHO_W_KG_M3 - RHO_ICE_KG_M3
"""Сколько снега (кг/м²) топит метр льда: ``ρ_w − ρ_ice`` ≈ 83 кг/м² на метр (1.8.E п.9).

Критерий затопления — из плавучести: лёд с плотностью ``ρ_ice`` держит над водой
``(ρ_w − ρ_ice)·h_ice`` килограммов на квадратный метр, и если снег тяжелее, лёд
садится, вода выступает на его поверхность, и снег превращается в снежуру.
Снежное сопротивление этому не мешает: слой снега сам опирается на лёд, а не
плавает.
"""

SNOW_MISMATCH_FACTOR: float = 2.0
"""Во сколько раз модель может разойтись с наблюдением, прежде чем поднять флаг (1.8.E п.6)."""

SNOW_MISMATCH_FLOOR_M: float = 0.005
"""Толщина, ниже которой модель и наблюдение считаются совпавшими (точность наблюдения), м."""

DEFAULT_STORM_FRESH_KG_M2: float = 5.0
"""Сколько снега за окно считать сильным снегопадом, кг/м² (``snow.storm_fresh_kg_m2``).

Снегопад, который топит тонкий лёд (1.8.E п.9): он кладёт на воду столько снега,
что лёд не переживает затопления, а сам снег остаётся в воде снежурой. Порог задан
в водном эквиваленте (1 кг/м² ≡ 1 мм слоя воды) и складывается за
:data:`DEFAULT_STORM_WINDOW_H` часов.

.. note::
   ``[!]`` Значение — оценка по наблюдениям владельца (2026-11-23, ICE-103): за
   сутки снегопада на озёрах региона выпало 7…16 кг/м², у водоёмов «вне снегопада»
   — 0…2.6 кг/м². Калибруется вместе с ``smother_ice_m`` (Q9, ICE-48).
"""

DEFAULT_STORM_WINDOW_H: float = 24.0
"""Окно, за которое складывается свежий снег снегопада, ч (``snow.storm_window_h``)."""

DEFAULT_SMOTHER_ICE_M: float = 0.05
"""Тонкий лёд, который не переживает затопления снегом, м (``snow.smother_ice_m``).

Лёд держит над водой ``(ρ_w − ρ_ice)·h`` кг/м² (1.8.E п.9), и слой тяжелее этой
ноши садится: вода выступает над льдом. Тонкий лёд при этом не просто пропитывает
снег — он уходит под воду, и стоящая над ним вода отнимает его теплоту. Толстый
лёд затопление переживает: он остаётся, а снег становится снежурой на нём.

.. note::
   ``[!]`` Значение взято из области применимости эмпирики Åjne, которая описывает
   только тонкий лёд (``models.energy.max_thin_ice_m``, 1.8.C), и помечено как
   калибруемое по наблюдениям владельца (Q9, ICE-48).
"""


@dataclass(frozen=True)
class SnowParams:
    """Параметры снега: раздел ``snow`` конфига плюс ``k_snow`` ядра (1.8.E)."""

    enabled: bool = True
    density_new_kg_m3: float = DEFAULT_DENSITY_NEW_KG_M3
    density_max_kg_m3: float = DEFAULT_DENSITY_MAX_KG_M3
    compaction_tau_h: float = DEFAULT_COMPACTION_TAU_H
    observed_density_kg_m3: float = DEFAULT_OBSERVED_DENSITY_KG_M3
    """Плотность слоя из полевого замера — наблюдение даёт толщину, а не массу (1.6).

    ``[!]`` Значение оценочное (:data:`DEFAULT_OBSERVED_DENSITY_KG_M3`), калибруется
    вместе с ``k_snow`` (Q9, Q20).
    """

    rain_snow_threshold_c: float = DEFAULT_RAIN_SNOW_THRESHOLD_C
    slush: bool = True
    """Вести снежуру: пропитывать водой снег, утопивший лёд, и морозить её в лёд (1.8.E п.9).

    Выключенный (``snow.slush: false``) — прежнее поведение: снег на тонком льду
    только изолирует, а над открытой водой не держится вовсе. Нужен для сверки
    двух картин и для отладки, как ``melt.model: none``.
    """

    slush_density_kg_m3: float = DEFAULT_SLUSH_DENSITY_KG_M3
    """Плотность пропитанного водой слоя, кг/м³ (1.8.E п.9, ``[!]``).

    Это плотность **всей** массы слоя — снега вместе с водой в порах: кубометр снежуры.
    Толщины она не задаёт (воду держит тот же объём, что занимал сухой снег), а по ней
    считаются масса воды в порах (:meth:`SnowCover.saturation_water_kg_m2`) и
    теплопроводность (``k(ρ)``): вода в порах проводит тепло лучше снега.
    """

    max_depth_m: float = DEFAULT_MAX_DEPTH_M
    storm_fresh_kg_m2: float = DEFAULT_STORM_FRESH_KG_M2
    """Порог сильного снегопада: сколько свежего снега за окно топит тонкий лёд, кг/м²."""

    storm_window_h: float = DEFAULT_STORM_WINDOW_H
    """Окно, за которое складывается свежий снег снегопада, ч."""

    smother_ice_m: float = DEFAULT_SMOTHER_ICE_M
    """Толщина, ниже которой лёд не переживает затопления снегом, м."""

    k_snow_w_mk: float = K_SNOW_W_MK_DEFAULT
    """Опорная теплопроводность снега при :data:`SNOW_DENSITY_REFERENCE_KG_M3`, Вт/(м·К).

    .. note::
       ``[!]`` Значение и линейный вид зависимости ``k(ρ)`` — приближение;
       калибруется по наблюдениям вместе с ``h_bulk`` и ``k_melt`` (Q9).
    """


@dataclass(frozen=True)
class SnowColumn:
    """Состояние снежного слоя: масса (кг/м²), возраст (с) и вода в порах (кг/м²)."""

    m_snow_kg_m2: float = 0.0
    age_s: float = 0.0
    m_water_kg_m2: float = 0.0
    """Сколько воды держат поры слоя, кг/м² (снежура, 1.8.E п.9).

    Вода не добавляет толщины — она занимает поры, а не ложится сверху, — и не входит
    в ``m_snow_kg_m2``: это отдельная «жидкая» часть слоя, которая мёрзнет первой.
    Плотность, которой вода наполняет поры, — ``snow.slush_density_kg_m3``: столько
    весит кубометр снежуры, если считать снег и воду вместе (1.8.E п.9).
    """

    @property
    def is_empty(self) -> bool:
        """Слоя нет: пустой слой не даёт ни массы, ни сопротивления.

        Вода без снега невозможна: она приходит только из пропитывания
        (:meth:`SnowCover.soaked`), поэтому признак смотрит на массу снега.
        """
        return self.m_snow_kg_m2 <= 0.0

    @property
    def is_wet(self) -> bool:
        """Слой пропитан водой — снежура (1.8.E п.9)."""
        return self.m_water_kg_m2 > 0.0


@dataclass(frozen=True)
class SnowStep:
    """Итог одной операции над слоем за час (накопление, таяние или замерзание)."""

    column: SnowColumn
    """Слой после операции."""

    dh_ice_m: float = 0.0
    """Изменение толщины льда после правила «сначала снег»: часть потока съел снег (1.8.E п.5)."""

    melted_kg_m2: float = 0.0
    """Сколько снега ушло в талую воду за час, кг/м²."""

    frozen_kg_m2: float = 0.0
    """Сколько снежуры ушло в лёд за час, кг/м²: вода пор и унесённый ею снег (1.8.E п.9)."""

    uncertain: bool = False
    """Масса снега получена эвристикой «осадки + температура» вместо типа осадков (FR-20)."""

    fresh_kg_m2: float = 0.0
    """Сколько снега выпало за час, кг/м², — сколько бы из него ни осталось в слое.

    Выпавший снег виден целиком, даже когда вода его растопила: по этой массе
    считается снегопад (``snow.storm_fresh_kg_m2``, ``state.integrate``), и она же
    идёт в отчёт — «выпало столько, на льду столько».
    """

    melted_in_water_kg_m2: float = 0.0
    """Сколько снега съела вода, в которой он оказался, кг/м² (1.8.B).

    Снег, попавший в открытую воду, пока та теплее нуля, не ложится снежурой, а
    тает за её счёт; теплота, ушедшая на это плавление, охлаждает воду
    (``WaterColumn.step``).
    """


class SnowCover:
    """Однослойная модель снега на льду: масса, плотность, теплоизоляция, таяние (1.8.E)."""

    name = "snow"

    def __init__(self, params: SnowParams | None = None) -> None:
        self.params = params or SnowParams()

    # --- плотность, толщина, теплоизоляция (1.8.E п.2–4) ----------------------

    def _tau_seconds(self) -> float:
        """Характерное время уплотнения ``τ`` в секундах (FR-22)."""
        tau_h = self.params.compaction_tau_h
        if tau_h <= 0.0:
            raise ValueError(f"compaction_tau_h должно быть положительным, получено {tau_h}")
        return tau_h * SECONDS_PER_HOUR

    def density_kg_m3(self, age_s: float) -> float:
        """Плотность слоя возраста ``age_s``: ``ρ_new + (ρ_max − ρ_new)·(1 − e^{−t/τ})``.

        Уплотнение — «старение»: слой сам тяжелеет, масса при этом сохраняется
        (FR-22), поэтому толщина падает.
        """
        spread = self.params.density_max_kg_m3 - self.params.density_new_kg_m3
        return self.params.density_new_kg_m3 + spread * (
            1.0 - math.exp(-max(0.0, float(age_s)) / self._tau_seconds())
        )

    def age_for_density(self, density_kg_m3: float) -> float:
        """Возраст слоя, при котором закон уплотнения даёт эту плотность, с (1.8.E п.2).

        Обратная задача к :meth:`density_kg_m3`: нужна полевому наблюдению, которое
        сообщает толщину слоя и его плотность, а модель хранит массу и возраст.
        Свежий слой (или более лёгкий) — возраст ``0``; плотность предела
        уплотнения законом не достигается, и это ошибка входа, а не ``inf``.
        """
        fresh = self.params.density_new_kg_m3
        spread = self.params.density_max_kg_m3 - fresh
        if density_kg_m3 <= fresh:
            return 0.0
        share = (float(density_kg_m3) - fresh) / spread
        if share >= 1.0:
            raise ValueError(
                f"плотность {density_kg_m3:g} кг/м³ недостижима: предел уплотнения "
                f"{self.params.density_max_kg_m3:g} кг/м³"
            )
        return -self._tau_seconds() * math.log(1.0 - share)

    def column_from_depth(
        self, h_snow_m: float, *, on_water: bool = False, slush: bool = False
    ) -> SnowColumn:
        """Слой по наблюдённой толщине: масса и возраст из плотности наблюдения (1.6).

        Полевой замер даёт толщину снега, а состояние модели — массу и возраст
        (FR-19): масса считается по ``snow.observed_density_kg_m3``, а возраст — из
        закона уплотнения (1.8.E п.2), поэтому толщина слоя равна наблюдённой, а его
        теплоизоляция — той, что даёт эта плотность. Ноль наблюдения — пустой слой
        («снега на льду нет»), а не отсутствие данных (P7).

        ``on_water`` — замер сделан там, где льда нет (``ice_thickness_m: 0``):
        слой лежит не на льду, а в воде, поэтому он сразу пропитан водой
        (снежура, 1.8.E п.9) — обмеления (критерия :meth:`floods`) не требуется.

        ``slush`` — владелец увидел мокрый снег (``slush: true`` в наблюдении):
        слой тоже заводится пропитанным (1.8.E п.9), но не потому, что ему не на
        чём лежать, а потому, что так его увидели. Место слоя называет измеренный
        лёд: без ``on_water`` это снежура на льду.
        """
        depth = max(0.0, float(h_snow_m))
        if depth <= 0.0:
            return SnowColumn()
        density = self.params.observed_density_kg_m3
        if density <= 0.0:
            raise ValueError(
                f"observed_density_kg_m3 должно быть положительным, получено {density}"
            )
        column = SnowColumn(
            m_snow_kg_m2=depth * density,
            age_s=self.age_for_density(density),
        )
        if on_water or slush:
            return self.soaked(column)
        return column

    def _packing_density_kg_m3(self, column: SnowColumn) -> float:
        """Плотность сухой упаковки слоя ``ρ_snow``, кг/м³: она задаёт его объём (1.8.E п.2).

        Уплотнение — «старение»: слой сам тяжелеет, масса при этом сохраняется, поэтому
        толщина падает (FR-22). Вода в порах эту плотность не меняет: она занимает
        пустоты между снежинками, а не место самого снега (п.9), поэтому объём слоя
        остаётся ``m_snow/ρ_snow`` и у сухого, и у пропитанного.
        """
        return self.density_kg_m3(column.age_s)

    def _k_density_kg_m3(self, column: SnowColumn) -> float:
        """Плотность, по которой считается теплопроводность ``k(ρ)`` (1.8.E п.3, п.9).

        У сухого слоя это плотность его упаковки, у пропитанного — плотность снежуры:
        вода в порах проводит тепло лучше снега, поэтому пропитанный слой изолирует
        хуже, чем обещает его упаковка (``k`` = 0.45 при 400 против ≈ 0.57 при 450),
        и это смещает рост льда в сторону большего теплоотвода — то есть замерзания.
        """
        if column.is_wet:
            return self.params.slush_density_kg_m3
        return self.density_kg_m3(column.age_s)

    def h_snow_m(self, column: SnowColumn) -> float:
        """Толщина слоя ``h = m_snow/ρ_snow``, м (производная величина, FR-19).

        Считается по плотности сухой упаковки: воду пор пропитанный слой держит в том
        же объёме (1.8.E п.9), поэтому пропитывание толщины не меняет — у слоя той же
        массы и возраста она та же, что была сухой. Плотность всей массы при этом
        растёт: ``(m_snow + m_water)/h = ρ_slush``, — и по ней же считается ``k``.
        """
        if column.is_empty:
            return 0.0
        return column.m_snow_kg_m2 / self._packing_density_kg_m3(column)

    def k_snow_w_mk(self, column: SnowColumn) -> float:
        """``k = k_snow_w_mk · (ρ / 300)`` — линейное приближение (1.8.E п.3, ``[!]``).

        У снежуры в формулу идёт плотность пропитанного слоя (1.8.E п.9): вода в
        порах проводит тепло втрое лучше самой плотной снежной «сухой» упаковки
        (``k`` = 0.45 при 400 против ≈ 0.57 при 450), и это смещает рост льда в
        сторону большего теплоотвода — то есть замерзания.
        """
        if self.params.k_snow_w_mk <= 0.0:
            raise ValueError("k_snow_w_mk должно быть положительным")
        density = self._k_density_kg_m3(column)
        return self.params.k_snow_w_mk * density / SNOW_DENSITY_REFERENCE_KG_M3

    def r_snow_m2k_w(self, column: SnowColumn) -> float:
        """Теплоизоляция слоя ``R_snow = h_snow / k_snow``, м²·К/Вт (FR-21); пустого — ``0``.

        Ориентир 1.8.E п.4: 5 см снега при ``k`` = 0.2 дают ``R`` ≈ 0.25 м²·К/Вт —
        столько же, сколько 0.56 м льда (``0.56/2.24``), то есть рост почти встаёт.
        """
        h_snow = self.h_snow_m(column)
        if h_snow <= 0.0:
            return 0.0
        return h_snow / self.k_snow_w_mk(column)

    # --- накопление и уплотнение (1.8.E п.1–2, FR-19…FR-22) -------------------

    def fresh_snow_kg_m2(self, forcing: Forcing) -> tuple[float, bool]:
        """Масса снега за час и признак «взято по эвристике» (FR-20).

        Приоритет — прямые данные: ``snowfall_kg_m2`` (водный эквивалент твёрдых
        осадков) или тип «снег». Если источник не разделил осадки (смешанные,
        неизвестные, тип не объявлен), вид часа решает температура: ниже порога
        ``snow.rain_snow_threshold_c`` осадки считаются снегом, но масса помечается
        неуверенной. Пропуск температуры массу не домысливает (P7).
        """
        snowfall = forcing.snowfall_kg_m2
        if snowfall is not None:
            return max(0.0, float(snowfall)), False
        precip = forcing.precip_kg_m2
        if precip is None or precip <= 0.0:
            return 0.0, False
        kind = forcing.precip_type
        if kind == PrecipType.SNOW:
            return float(precip), False
        if kind == PrecipType.RAIN or kind == PrecipType.NONE:
            return 0.0, False
        if forcing.temp_c is None:
            return 0.0, False
        if float(forcing.temp_c) < self.params.rain_snow_threshold_c:
            return float(precip), True
        return 0.0, False

    # --- снежура: затопление, пропитывание, замерзание (1.8.E п.9) ------------

    def saturation_water_kg_m2(self, column: SnowColumn) -> float:
        """Сколько воды держат поры слоя при плотности снежуры, кг/м² (1.8.E п.9).

        ``m_water = m_snow·(ρ_slush/ρ_snow − 1)``: вода занимает пустоты слоя, а объём
        слоя задаёт плотность сухой упаковки (толщина от пропитывания не меняется).
        Поэтому полная масса слоя делится на ту же толщину ровно по параметру:
        ``(m_snow + m_water)/h = ρ_slush``. Слой, уплотнившийся выше плотности снежуры,
        воды не берёт (при ``density_max_kg_m3`` < ``slush_density_kg_m3`` такого не
        бывает).

        .. note::
           ``[!]`` Уплотнение воду не отжимает (:meth:`soaked`): у слоя, пропитавшегося
           молодым и потом долго лежащего, упаковка сжимается, а вода, налитая в час
           затопления, остаётся — всей массой такой слой становится плотнее
           ``slush_density_kg_m3``. Модель считает это редким случаем (воду из слоя
           уносит только мороз и таяние) и держит границу проверкой схемы
           ``[ρ_max, ρ_w)``: плотность воды остаётся пределом, при котором в порах уже
           не снег со водой, а вода со снегом.
        """
        if column.is_empty:
            return 0.0
        density = self._packing_density_kg_m3(column)
        slush = self.params.slush_density_kg_m3
        if density <= 0.0 or slush <= density:
            return 0.0
        return column.m_snow_kg_m2 * (slush / density - 1.0)

    def soaked(self, column: SnowColumn) -> SnowColumn:
        """Пропитать слой водой — снежура (1.8.E п.9).

        Пропитывание одностороннее: вода приходит от затопления, а уходит только
        таянием или замерзанием. Уплотнение воду не «отжимает»: пористость с ростом
        плотности падает, но уже налитая вода остаётся, поэтому здесь вода только
        растёт — иначе слой терял бы массу без повода (P7). Чем это ограничено, сказано
        в примечании к :meth:`saturation_water_kg_m2`.
        """
        water_kg_m2 = self.saturation_water_kg_m2(column)
        if water_kg_m2 <= column.m_water_kg_m2:
            return column
        return replace(column, m_water_kg_m2=water_kg_m2)

    def floods(self, column: SnowColumn, h_ice_m: float) -> bool:
        """Топит ли снег лёд: так и образуется снежура (1.8.E п.9).

        Критерий — из плавучести: лёд держит над водой ``(ρ_w − ρ_ice)·h_ice`` кг/м²
        (:data:`FLOODING_LOAD_KG_M2_PER_M`), и если снег на нём тяжелее, лёд садится,
        вода выступает на его поверхность, а снег пропитывается. На открытой воде
        (``h_ice_m`` = 0) тонет любой снег.

        Теплоизоляция затоплению не мешает: снег опирается на лёд и давит на него
        всей массой, а не плавает сам. При ``snow.slush: false`` критерий выключен —
        снег только изолирует лёд, как в прежней модели.
        """
        if not self.params.slush or column.is_empty:
            return False
        return column.m_snow_kg_m2 > FLOODING_LOAD_KG_M2_PER_M * max(0.0, float(h_ice_m))

    def smothers_ice(
        self,
        column: SnowColumn,
        h_ice_m: float,
        *,
        fresh_window_kg_m2: float,
        water_temp_c: float | None = None,
    ) -> bool:
        """Топит ли снегопад тонкий лёд: он не переживает затопления (1.8.E п.9).

        Четыре условия вместе: слой утопил лёд (:meth:`floods`), лёд тоньше
        ``snow.smother_ice_m``, за окно ``snow.storm_window_h`` выпало не меньше
        ``snow.storm_fresh_kg_m2`` свежего снега и вода теплее нуля
        (``water_temp_c``, 1.8.B). Тогда лёд садится под воду, вода стоит над ним и
        отнимает его теплоту: лёд не переживает затопления, а снег остаётся в воде
        снежурой. Лёгкий снег тонкий лёд не топит: слой пропитывается водой, вода
        намерзает белым льдом, и толщина растёт (п.9).

        Условие про снегопад отделяет снежуру от простого затопления: даже толстый
        лёд садится под тяжёлым снегом, и вода выступает на его поверхность — но
        там это белый лёд на живом льду, а не открытая вода. Условие про воду —
        от мороза: лёд губят не сама ноша, а вода, которая его ест; на морозе вода
        над утонувшим льдом сразу мёрзнет, и лёд становится снежным (п.9). Воды не
        знаем (``None``, столб 1.8.B не ведётся) — лёд не снимаем (P7: не по чему
        решать). Без окна снегопада (``state.integrate``) лёд снимался бы по одной
        массе слоя, то есть и от вчерашней снежуры, которой снегопад уже не нужен.
        """
        if not self.params.slush or column.is_empty:
            return False
        if float(h_ice_m) <= 0.0 or float(h_ice_m) >= self.params.smother_ice_m:
            return False
        if float(fresh_window_kg_m2) < self.params.storm_fresh_kg_m2:
            return False
        if water_temp_c is None or float(water_temp_c) <= 0.0:
            return False
        return self.floods(column, h_ice_m)

    def accumulate(
        self,
        column: SnowColumn,
        forcing: Forcing,
        dt_s: float,
        *,
        h_ice_m: float | None = None,
        water_melt_kg_m2: float = 0.0,
    ) -> SnowStep:
        """Накопление и старение слоя за час: масса растёт, толщина — по плотности.

        Свежий снег приходит с нулевым возрастом, поэтому возраст слоя — среднее,
        взвешенное по массе (однослойная модель 1.8.E): непрерывный снегопад не
        сбрасывает уплотнение, а лишь замедляет его.

        ``h_ice_m`` — толщина льда под слоем: по ней проверяется затопление
        (:meth:`floods`) и выполняется пропитывание (:meth:`soaked`, 1.8.E п.9).
        Снега без льда не бывает (п.5) — но если снежура ведётся, слой не сходит,
        а становится снежурой на открытой воде. Без ``h_ice_m`` (``None``) лёд
        вызывающему не известен: слой ведётся сухим.

        ``water_melt_kg_m2`` — сколько снега успевает съесть вода под слоем за этот
        час (:meth:`icewizard.onset.WaterColumn.melt_kg_m2`, 1.8.B). Снег, попавший
        в открытую воду, тает в ней, а не ложится на неё снежурой: пока водоём не
        остыл, снегопад сходит в воду (``melted_in_water_kg_m2`` в итоге шага), а
        вчерашний слой при этом теряет массу вместе с ушедшей водой пор. На льду
        (``h_ice_m > 0``) вода не тратится: снег лежит на льду, и его таяние ведёт
        :meth:`melt` — по энергии часа.

        Выпавшая за час масса видна в итоге целиком (``fresh_kg_m2``), даже когда
        вода её растопила: по ней считается снегопад, который топит тонкий лёд
        (:meth:`smothers_ice`).
        """
        fresh, uncertain = self.fresh_snow_kg_m2(forcing)
        if h_ice_m is not None and float(h_ice_m) <= 0.0 and not self.params.slush:
            return SnowStep(column=SnowColumn(), uncertain=uncertain, fresh_kg_m2=fresh)
        total = column.m_snow_kg_m2 + fresh
        if total <= 0.0:
            return SnowStep(column=SnowColumn(), uncertain=uncertain, fresh_kg_m2=fresh)
        age_s = column.age_s + dt_s
        mixed_age_s = column.m_snow_kg_m2 * age_s / total
        grown = replace(column, m_snow_kg_m2=total, age_s=mixed_age_s)
        if h_ice_m is not None and self.floods(grown, h_ice_m):
            grown = self.soaked(grown)
        if (
            h_ice_m is not None
            and float(h_ice_m) <= 0.0
            and grown.is_wet
            and water_melt_kg_m2 > 0.0
        ):
            melted_kg_m2 = min(float(water_melt_kg_m2), grown.m_snow_kg_m2)
            rest_kg_m2 = grown.m_snow_kg_m2 - melted_kg_m2
            if rest_kg_m2 <= 0.0:
                thinned = SnowColumn()
            else:
                share = rest_kg_m2 / grown.m_snow_kg_m2
                thinned = SnowColumn(
                    m_snow_kg_m2=rest_kg_m2,
                    age_s=grown.age_s,
                    m_water_kg_m2=grown.m_water_kg_m2 * share,
                )
            return SnowStep(
                column=thinned,
                uncertain=uncertain,
                fresh_kg_m2=fresh,
                melted_in_water_kg_m2=melted_kg_m2,
            )
        return SnowStep(column=grown, uncertain=uncertain, fresh_kg_m2=fresh)

    # --- таяние: сначала снег, потом лёд (1.8.E п.5, 1.8.D) -------------------

    def melt(self, column: SnowColumn, dh_ice_m: float) -> SnowStep:
        """Отдать часть таяния снегу: лёд получает только остаток энергии.

        Энергия часа выражена в водном эквиваленте (``−Δh_ice · ρ_ice``, кг/м²) и
        сначала съедает снег; если снега не хватило — остаток утоньшает лёд, если
        хватило — лёд в этот час не меняется вовсе («снег тает первым», 1.8.E п.5).
        Во втором случае прирост возвращается ровно нулём: энергия часа кончилась в
        снеге, и льду она не досталась — иначе в состоянии оставался бы «лёд» из
        шума округления (``1e-20`` м), а он в следующих часах читается как настоящий
        (по `h_ice > 0` снег уже лежал бы на льду, а не в воде, 1.8.B).

        У снежуры вместе со снегом уходит и вода пор, той же долей: талая вода с
        поверхности льда стекает, а не остаётся стоять прудом (п.9).
        """
        if column.is_empty or dh_ice_m >= 0.0:
            return SnowStep(column=column, dh_ice_m=dh_ice_m)
        demand_kg_m2 = -float(dh_ice_m) * RHO_ICE_KG_M3
        melted_kg_m2 = min(demand_kg_m2, column.m_snow_kg_m2)
        rest_kg_m2 = column.m_snow_kg_m2 - melted_kg_m2
        if rest_kg_m2 <= 0.0:
            rest = SnowColumn()
        else:
            share = rest_kg_m2 / column.m_snow_kg_m2
            rest = SnowColumn(
                m_snow_kg_m2=rest_kg_m2,
                age_s=column.age_s,
                m_water_kg_m2=column.m_water_kg_m2 * share,
            )
        rest_dh_ice_m = (
            0.0 if melted_kg_m2 >= demand_kg_m2 else dh_ice_m + melted_kg_m2 / RHO_ICE_KG_M3
        )
        return SnowStep(
            column=rest,
            dh_ice_m=rest_dh_ice_m,
            melted_kg_m2=melted_kg_m2,
        )

    def freeze(self, column: SnowColumn, dh_ice_m: float) -> SnowStep:
        """Отдать часть намерзания снежуре: её вода мёрзнет первой (1.8.E п.9).

        Энергия часа выражена в водном эквиваленте (``Δh_ice · ρ_ice``, кг/м²) — тем
        же счётом, что и таяние (п.5), но с обратным знаком. Мёрзнет вода пор вместе
        с унесённым ею снегом: оставшаяся от слоя доля уходит в лёд целиком, а не
        остаётся снегом, поэтому снег на тонком льду не отнимает рост, а отдаёт его
        (``frozen_kg_m2``). Рост снизу при этом **стоит**: пока слой пропитан водой,
        вся энергия часа уходит в его поры, и новый лёд под слоем не нарастает —
        «слякоть останавливает рост снизу, пока слой слякоти не замёрзнет»
        (ANALYSIS §5.5, §8 п.2). Вниз идёт только то, что осталось после воды пор
        (``surplus``): она кончилась — слой стал льдом, и рост продолжается как
        обычно. Поэтому прирост в мокрые сутки меньше, чем у голого льда: слой не
        только изолирует (п.4), но и забирает энергию часа себе.

        Вода пор, ставшая льдом, толщины не прибавляет: она занимает тот же объём
        (п.9). В толщину идут унесённый ею снег и остаток энергии.

        Сухой слой (без воды пор) и ``snow.slush: false`` не трогаем: снег идёт в
        лёд только через снежуру, а сам по себе не намерзает.
        """
        if not self.params.slush or column.m_water_kg_m2 <= 0.0 or dh_ice_m <= 0.0:
            return SnowStep(column=column, dh_ice_m=dh_ice_m)
        budget_kg_m2 = float(dh_ice_m) * RHO_ICE_KG_M3
        frozen_kg_m2 = min(budget_kg_m2, column.m_water_kg_m2)
        surplus_kg_m2 = budget_kg_m2 - frozen_kg_m2
        share = frozen_kg_m2 / column.m_water_kg_m2
        snow_kg_m2 = column.m_snow_kg_m2 * share
        rest_kg_m2 = column.m_snow_kg_m2 - snow_kg_m2
        if rest_kg_m2 <= 0.0:
            rest = SnowColumn()
        else:
            rest = SnowColumn(
                m_snow_kg_m2=rest_kg_m2,
                age_s=column.age_s,
                m_water_kg_m2=column.m_water_kg_m2 - frozen_kg_m2,
            )
        return SnowStep(
            column=rest,
            dh_ice_m=(surplus_kg_m2 + snow_kg_m2) / RHO_ICE_KG_M3,
            frozen_kg_m2=frozen_kg_m2 + snow_kg_m2,
        )

    # --- контроль по наблюдениям и отсечка (1.8.E п.6–7, FR-23) ---------------

    def observed_mismatch(self, column: SnowColumn, observed_snow_depth_m: float | None) -> bool:
        """Разошлась ли модель с измеренной высотой покрова более чем вдвое (1.8.E п.6).

        Пропуск наблюдения — не расхождение (P7), а оба слоя ниже точности
        наблюдения (:data:`SNOW_MISMATCH_FLOOR_M`) считаются совпавшими.
        """
        if observed_snow_depth_m is None:
            return False
        modelled = self.h_snow_m(column)
        observed = max(0.0, float(observed_snow_depth_m))
        big, small = max(modelled, observed), min(modelled, observed)
        if big <= SNOW_MISMATCH_FLOOR_M:
            return False
        return big > SNOW_MISMATCH_FACTOR * small

    def blocked(self, column: SnowColumn) -> bool:
        """Глубже отсечки ``snow.max_depth_m`` — локация помечается ``snow_blocked`` (FR-23)."""
        return self.h_snow_m(column) > self.params.max_depth_m
