"""Пошаговый интегратор состояния льда и снега (1.8.C, 1.8.E, шаг 1 ч).

Один час — один вызов модели; переключение «рост/таяние» задаёт знак потока
(решения Q14/Q15), состояние не уходит ниже нуля, а пропуски данных не
подменяются нулём (P7): час без температуры помечается ``gap`` и не меняет
состояние. Модуль не знает про сеть и файлы (P2) — на вход идут готовые
:class:`~icewizard.models.base.Forcing`.

Таяние подключается необязательным аргументом ``melt`` (1.8.D): пресетам
``ajne``/``ashton``/``stefan`` его добавляет :mod:`icewizard.melt`, а ядру
``energy`` оно не нужно — там обе ветви суть одно уравнение.

Снег подключается аргументом ``snow`` (1.8.E). Порядок внутри часа задан
алгоритмом: до шага модели слой накапливает снег и стареет (плотность растёт,
толщина и теплоизоляция пересчитываются), после — намерзание сначала морозит
снежуру (снег, пропитанный водой, 1.8.E п.9), а таяние сначала съедает снег и
только остатком утоньшает лёд. Лёд, стаявший до нуля, уносит слой с собой: снега
без льда не бывает, поэтому над открытой водой он не копится — там он может
только пропитаться водой и примерзнуть первым морозом. Исключение — снежура:
слой, уже лежащий в воде, с уходом льда не сходит, а ждёт мороза.

Вода подключается аргументом ``water`` (1.8.B, :class:`~icewizard.onset.WaterColumn`):
до шага модели она решает, что станет со снегом, попавшим в открытую воду, — пока
``T_w > 0``, вода съедает снег за счёт своей теплоты (``SnowCover.accumulate`` с
``water_melt_kg_m2``), а теплота, отданная снегу и утонувшему под снегопадом льду,
вычитается из той же воды (``WaterColumn.step``). Тем же столбом вода слушается и в
самом льде: пока ``T_w > 0``, лёд снизу тает (``WaterColumn.ice_melt_m``), а наросший
часа не переживает — морозить при тёплой воде нечего, и лёд не нарастает, пока не
встал (1.8.B, ICE-112). Стоящий лёд воздуха к воде не пускает: под ним её поверхность
не теплее нуля (``WaterColumn.step_under_ice``, ICE-139), поэтому оттепель на воздухе
столб не греет — теплота у воды подо льдом одна: та, что осталась с осени, пока лёд
ещё не встал. Обе эти ветви выключаются разом (``onset.water_warming:
false``): тогда воде остаётся один снег, а лёд идёт по одному морозу, как до ICE-112.
Снег вода ест всегда, а в льде её слушают не все модели: эмпирические пресеты воду не
знают (``WATER_BLIND_MODELS``) — они формулы роста по температуре воздуха, и тёплый
столб их не держит (ICE-123). Без ``water`` столб не ведётся: снег в воде не тает, а
ложится снежурой, и лёд растёт по одному морозу (прежнее поведение).

Лёд, вернувшийся на воду замером (1.6), ставит столб у нуля (1.8.A): под стоящим
льдом вода у нуля, а не у температуры ряда остывания, который описывает воду **без**
льда, — иначе тёплая вода ела бы измеренный лёд снизу (1.8.D, ICE-112).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .melt import MeltParams, wrap_with_melt
from .models import WATER_BLIND_MODELS, IceModel, create_model
from .models.base import Forcing, IceState
from .onset import WaterColumn
from .snow import SnowColumn, SnowCover, SnowParams
from .units import L_FUSION_J_KG, RHO_ICE_KG_M3, SECONDS_PER_HOUR, m_to_mm


@dataclass(frozen=True)
class StatePoint:
    """Состояние льда и снега на конец часа вместе с итогом шага."""

    index: int
    h_ice_m: float
    r_snow_m2k_w: float
    m_snow_kg_m2: float
    dh_ice_m: float
    q_w_m2: float
    gap: bool
    growing: bool
    h_snow_m: float = 0.0
    """Толщина снега на конец часа, м (производная от массы и плотности, FR-19)."""

    snow_uncertain: bool = False
    """Масса снега часа взята по эвристике «осадки + температура» (FR-20)."""

    snow_mismatch: bool = False
    """Модель разошлась с измеренной высотой покрова более чем вдвое (1.8.E п.6)."""

    m_water_kg_m2: float = 0.0
    """Вода в порах слоя — снежура (1.8.E п.9), кг/м²; ``> 0`` — в слое есть снежура.

    Пропитан у слоя низ: вода встаёт над льдом на высоту ``SnowCover.flood_depth_m``
    и выше не поднимается, а верх остаётся сухим снегом (п.9). Толщина слоя от этого
    не меняется — воду держат поры, — а изоляцию считает ``r_snow_m2k_w`` по двум
    зонам сразу.
    """

    slush: bool = False
    """Слой на конец часа был снежурой (1.8.E п.9): его низ пропитан водой."""

    h_slush_m: float = 0.0
    """Толщина пропитанного водой низа слоя на конец часа, м (1.8.E п.9).

    Ноль — слой сухой. Из замера с названной толщиной низа (``slush_depth_m``,
    ICE-132) она приходит как есть, а у слоя в воде и у наблюдённой снежуры без
    толщины равна всей толщине слоя: там пропитан весь низ, и сухого верха нет.
    Величина производная (``SnowCover.soaked_h_m``) и толщины слоя не меняет:
    воду держат поры, а объём слоя задаёт плотность сухой упаковки.
    """

    m_snow_blown_kg_m2: float = 0.0
    """Сколько снега унёс ветер за этот час, кг/м² (1.8.E п.10).

    Снос — потеря массы, как и таяние (п.5), только снег уходит не в талую воду, а в
    ветер. Ноль — ветра сверх порога в часе не было либо слой мокрый или слежавшийся
    (сносится только сухой и рыхлый, :meth:`~icewizard.snow.SnowCover.blown_share`).
    """

    h_snow_blown_m: float = 0.0
    """Толщина, которую заняла бы снесённая ветром масса, м (1.8.E п.10).

    Толщины у снесённого снега уже нет — слой её лишился, — и в высоту масса
    переводится плотностью слоя того же часа
    (:meth:`~icewizard.snow.SnowCover.blown_h_m`). По этой величине дорожка суток
    показывает снос: слой такой толщины ветер и снял (FR-30).
    """

    water_temp_c: float | None = None
    """Температура воды на конец часа, °C (1.8.B); ``None`` — столб не ведётся.

    Столб ведётся, когда расчёт получил ``water`` (:class:`~icewizard.onset.WaterColumn`):
    он решает, тает ли снег в воде и сколько теплоты вода отдаёт снегу и льду. Под
    стоящим льдом вода теплоты из воздуха не берёт — поверхность под ним не теплее
    нуля (``WaterColumn.step_under_ice``, ICE-139), и приходит к воде одна теплота:
    та, что осталась с осени (ICE-112).
    """

    snow_melted_in_water_kg_m2: float = 0.0
    """Сколько снега вода съела за этот час, кг/м² (1.8.B).

    Снег, попавший в открытую воду теплее нуля, не ложится снежурой, а сходит в
    воду: масса слоя его не видит, а теплота, ушедшая на плавление, — видна в
    :attr:`water_temp_c`.
    """

    ice_smothered_m: float = 0.0
    """Сколько льда утонуло под снегопадом за этот час, м (1.8.E п.9).

    Сильный снегопад сажает лёд под воду (``SnowCover.smothers_ice``): лёд не
    переживает затопления, и сутки выходят «льда нет, снежура в воде».
    """

    ice_melted_in_water_m: float = 0.0
    """Сколько льда вода съела снизу за этот час, м (1.8.B, 1.8.D).

    Пока ``T_w > 0``, теплота воды уходит и в лёд под ней
    (``WaterColumn.ice_melt_m``): поток этот идёт снизу, поэтому в ``q_w_m2``
    (поток через поверхность) его нет — он виден здесь и в ``dh_ice_m``, а вода
    остывает на отданную теплоту.
    """


@dataclass(frozen=True)
class StateSeries:
    """Результат интегрирования: ряд состояний и сводки по нему."""

    model: str
    step_seconds: float
    points: tuple[StatePoint, ...]

    @property
    def steps(self) -> int:
        """Число шагов (часов) в ряду."""
        return len(self.points)

    @property
    def gap_count(self) -> int:
        """Сколько часов пропущено из-за отсутствия данных."""
        return sum(1 for point in self.points if point.gap)

    @property
    def coverage(self) -> float:
        """Доля часов с данными (1.0 — полное покрытие); пустой ряд — ``0.0``."""
        if not self.points:
            return 0.0
        return 1.0 - self.gap_count / len(self.points)

    def coverage_ok(self, min_coverage: float) -> bool:
        """Достаточно ли данных для доверия к ряду (``data.min_coverage``)."""
        return self.coverage >= min_coverage

    @property
    def h_ice_m(self) -> float:
        """Толщина льда в конце ряда, м (``0.0`` для пустого ряда)."""
        return self.points[-1].h_ice_m if self.points else 0.0

    @property
    def h_ice_mm(self) -> float:
        """Толщина льда в конце ряда, мм."""
        return m_to_mm(self.h_ice_m)

    @property
    def max_h_ice_m(self) -> float:
        """Максимальная толщина льда за ряд, м."""
        return max((point.h_ice_m for point in self.points), default=0.0)

    @property
    def h_snow_m(self) -> float:
        """Толщина снега в конце ряда, м (производная от массы и плотности, FR-19)."""
        return self.points[-1].h_snow_m if self.points else 0.0

    @property
    def m_snow_kg_m2(self) -> float:
        """Масса снега в конце ряда, кг/м²."""
        return self.points[-1].m_snow_kg_m2 if self.points else 0.0

    @property
    def max_h_snow_m(self) -> float:
        """Максимальная толщина снега за ряд, м — целевое окно отсечки (FR-23)."""
        return max((point.h_snow_m for point in self.points), default=0.0)

    def snow_blocked(self, max_depth_m: float) -> bool:
        """Попала ли отсечка снега ``snow.max_depth_m``: снег глубже — ``snow_blocked`` (FR-23)."""
        return self.max_h_snow_m > max_depth_m

    @property
    def snow_uncertain_hours(self) -> int:
        """Сколько часов масса снега получена эвристикой «осадки + температура» (FR-20)."""
        return sum(1 for point in self.points if point.snow_uncertain)

    @property
    def snow_mismatch_hours(self) -> int:
        """Сколько часов модель расходилась с наблюдением более чем вдвое (1.8.E п.6)."""
        return sum(1 for point in self.points if point.snow_mismatch)

    @property
    def slush_hours(self) -> int:
        """Сколько часов слой был пропитан водой — снежурой (1.8.E п.9)."""
        return sum(1 for point in self.points if point.slush)

    @property
    def m_water_kg_m2(self) -> float:
        """Вода в порах слоя в конце ряда, кг/м² (снежура, 1.8.E п.9)."""
        return self.points[-1].m_water_kg_m2 if self.points else 0.0

    @property
    def water_temp_c(self) -> float | None:
        """Температура воды в конце ряда, °C (1.8.B); ``None`` — столб не ведётся."""
        return self.points[-1].water_temp_c if self.points else None

    @property
    def snow_melted_in_water_kg_m2(self) -> float:
        """Сколько снега за ряд съела вода, кг/м² (1.8.B): сумма по часам.

        Это снегопад, который сходил в воду, а не ложился снежурой: у глубоких
        водоёмов вода теплее нуля дольше, и снег тает в ней, а у остывших мелких
        он остаётся в воде слоем (1.8.E п.9).
        """
        return sum(point.snow_melted_in_water_kg_m2 for point in self.points)

    @property
    def smothered_hours(self) -> int:
        """Сколько часов снегопад топил тонкий лёд (``SnowCover.smothers_ice``)."""
        return sum(1 for point in self.points if point.ice_smothered_m > 0.0)

    @property
    def ice_melted_in_water_m(self) -> float:
        """Сколько льда за ряд съела вода снизу, м (1.8.B, 1.8.D): сумма по часам.

        Теплота воды, ушедшая в лёд под ней (``WaterColumn.ice_melt_m``). У ряда без
        столба (``water=None``) эта ветвь не работает, и сумма нулевая (ICE-112).
        """
        return sum(point.ice_melted_in_water_m for point in self.points)

    @property
    def end_state(self) -> IceState:
        """Состояние на конец ряда (для продолжения интегрирования)."""
        if not self.points:
            return IceState()
        last = self.points[-1]
        return IceState(
            h_ice_m=last.h_ice_m,
            r_snow_m2k_w=last.r_snow_m2k_w,
            m_snow_kg_m2=last.m_snow_kg_m2,
            m_water_kg_m2=last.m_water_kg_m2,
        )

    @property
    def onset_index(self) -> int | None:
        """Индекс первого часа с непустым льдом (``None``, если лёд так и не появился)."""
        for point in self.points:
            if point.h_ice_m > 0.0:
                return point.index
        return None

    @property
    def has_ice(self) -> bool:
        """Появился ли лёд к концу ряда."""
        return self.h_ice_m > 0.0


@dataclass(frozen=True)
class StateSeed:
    """Полевой замер, с часа которого состояние заводится заново (1.6, 1.8.A, 1.8.E).

    Замер — то, что владелец увидел на льду своими глазами, поэтому он важнее
    расчёта: с его часа состояние берётся из наблюдения, а не из накопленного до
    него хода модели. Так заводится не только начало ряда: замер внутри окна
    возвращает расчёт к измеренной толщине, и полоса после него идёт своим ходом —
    с видимым разрывом там, где расчёт перезаведён (1.6).

    ``index`` — позиция часа в ряду, переданном в :func:`integrate` (ряд
    упорядочен, точка ряда и :class:`~icewizard.models.base.Forcing` стоят в нём
    на одном месте), начиная с которого действует наблюдение. Составляющие замера
    необязательны каждая по себе: ``h_ice_m`` пусто — толщина льда не измерена,
    и лёд идёт своим ходом (P7: отсутствие измерения не превращается в ноль), а
    ``column`` пусто — слой снега замером не задаётся. Если лёд замером обнулён
    (``h_ice_m=0`` — «льда нет, на воде снежура»), слой не сходит: он пропитан
    водой и примерзает первым морозом (1.8.E п.9); без снежуры (``snow.slush``
    выключена) слой по-прежнему сходит — «снега без льда не бывает» (1.8.E п.5).
    """

    index: int
    h_ice_m: float | None = None
    column: SnowColumn | None = None


def _resolve_model(model: IceModel | str) -> IceModel:
    return create_model(model) if isinstance(model, str) else model


def _state_with_snow(
    state: IceState, *, h_ice_m: float, column: SnowColumn, cover: SnowCover | None
) -> IceState:
    """Состояние с текущим слоем снега: его массу и сопротивление ведёт модуль снега (1.8.E)."""
    if cover is None:
        return IceState(
            h_ice_m=h_ice_m,
            r_snow_m2k_w=state.r_snow_m2k_w,
            m_snow_kg_m2=state.m_snow_kg_m2,
            m_water_kg_m2=state.m_water_kg_m2,
        )
    return IceState(
        h_ice_m=h_ice_m,
        r_snow_m2k_w=cover.r_snow_m2k_w(column),
        m_snow_kg_m2=column.m_snow_kg_m2,
        m_water_kg_m2=column.m_water_kg_m2,
    )


def _seeded(
    state: IceState, column: SnowColumn, seed: StateSeed, cover: SnowCover | None
) -> IceState:
    """Состояние с замера: лёд из его толщины, слой снега из его слоя (1.6, 1.8.A).

    Что в замере не измерено, то остаётся у расчёта: замер без толщины льда не
    обнуляет лёд и не подставляет ему чужое число (P7).
    """
    h_ice_m = state.h_ice_m if seed.h_ice_m is None else seed.h_ice_m
    return _state_with_snow(state, h_ice_m=h_ice_m, column=column, cover=cover)


def _point(
    index: int,
    state: IceState,
    column: SnowColumn,
    cover: SnowCover | None,
    *,
    dh_ice_m: float,
    q_w_m2: float,
    gap: bool,
    growing: bool,
    uncertain: bool = False,
    mismatch: bool = False,
    water_temp_c: float | None = None,
    snow_melted_in_water_kg_m2: float = 0.0,
    ice_smothered_m: float = 0.0,
    ice_melted_in_water_m: float = 0.0,
    blown_kg_m2: float = 0.0,
) -> StatePoint:
    """Собрать точку ряда: слой снега описан массой, а толщина — производная (FR-19)."""
    return StatePoint(
        index=index,
        h_ice_m=state.h_ice_m,
        r_snow_m2k_w=state.r_snow_m2k_w,
        m_snow_kg_m2=state.m_snow_kg_m2,
        h_snow_m=cover.h_snow_m(column) if cover is not None else 0.0,
        dh_ice_m=dh_ice_m,
        q_w_m2=q_w_m2,
        gap=gap,
        growing=growing,
        snow_uncertain=uncertain,
        snow_mismatch=mismatch,
        m_water_kg_m2=column.m_water_kg_m2,
        slush=column.is_wet,
        h_slush_m=cover.soaked_h_m(column) if cover is not None else 0.0,
        # Снесённая ветром масса толщины не имеет — слой её лишился, — поэтому высота
        # считается по плотности слоя того же часа (1.8.E п.10).
        m_snow_blown_kg_m2=blown_kg_m2,
        h_snow_blown_m=cover.blown_h_m(column, blown_kg_m2) if cover is not None else 0.0,
        water_temp_c=water_temp_c,
        snow_melted_in_water_kg_m2=snow_melted_in_water_kg_m2,
        ice_smothered_m=ice_smothered_m,
        ice_melted_in_water_m=ice_melted_in_water_m,
    )


def integrate(
    forcing: Iterable[Forcing],
    *,
    model: IceModel | str = "energy",
    init_state: IceState | None = None,
    step_seconds: float = SECONDS_PER_HOUR,
    melt: MeltParams | None = None,
    snow: SnowParams | None = None,
    water: WaterColumn | None = None,
    seeds: Sequence[StateSeed] = (),
) -> StateSeries:
    """Проинтегрировать часовой ряд: :class:`Forcing` → :class:`StateSeries`.

    ``model`` — имя из реестра или готовая модель; ``init_state`` — состояние на
    начало ряда; ``step_seconds`` — длительность шага (по умолчанию 1 ч);
    ``melt`` — параметры таяния (1.8.D); ``snow`` — параметры снега (1.8.E);
    ``water`` — водный столб (1.8.B); ``seeds`` — полевые замеры: часы ряда, с
    которых состояние берётся из наблюдения (§1.6).

    Без ``melt`` модель работает как есть: ядро ``energy`` тает само, а пресеты —
    нет (см. :mod:`icewizard.melt`). Без ``snow`` снег не ведётся вовсе: модели
    пользуются сопротивлением ``init_state.r_snow_m2k_w``, как задал вызывающий.
    Со ``snow`` масса и плотность слоя считаются по осадкам и возрасту (1.8.E), а
    ``init_state.m_snow_kg_m2`` задаёт снег на начало ряда — слой считается свежим,
    потому что возраст слоя в конфиге не хранится, а ``init_state.m_water_kg_m2`` —
    уже пропитанный водой слой (снежура, 1.8.E п.9). Зерно замера (``seeds``, 1.6)
    этим не ограничено: оно названо своим часом, задаёт и лёд, и массу с возрастом
    слоя, и заменяет накопленное до него состояние — замер важнее расчёта, а от
    его часа и лёд, и снег снова идут своим ходом. Зерно называет час **этого** ряда:
    индекс вне ряда (``< 0`` или дальше его конца) — ошибка, а не молча пропущенный
    замер (P7) — ряд, обрезанный вызывающим, обязан пересесть и зёрна. Без ``water``
    столб воды не ведётся: снег в воде не тает, а ложится снежурой, как было до ICE-103,
    и лёд растёт по одному морозу. Температура столба — данные вызывающего: ряд, начатый
    водой теплее нуля со льдом на ней, эту воду покажет и лёд станет есть снизу
    (1.8.D) — сборкой состояния такое противоречие разводит :mod:`icewizard.pipeline`
    (под стоящим льдом вода у нуля, 1.8.B). Стоящий лёд и в самом расчёте не даёт воде
    теплоты из воздуха: до воды воздух не доходит, и шаг столба идёт по поверхности не
    теплее нуля (``WaterColumn.step_under_ice``, ICE-139), поэтому оттепель воду подо
    льдом не греет и льда собою не ест — теплота у неё одна: та, что осталась с осени,
    пока лёд не встал (ICE-112).

    Модель, которая воды не знает (``WATER_BLIND_MODELS`` — эмпирические пресеты,
    1.8.C), в льде её не слушается: ``water`` остаётся ей для снега, а лёд идёт по
    одному морозу и снизу не тает (ICE-123). Так «коридор» отчёта (ICE-50) не гаснет
    у водоёма, который ещё не остыл, — и его разброс остаётся разбросом моделей.

    Порядок внутри часа: слой накопил снег (и пропал в тёплой воде, если она его
    съела) и пропитался (если утопил лёд), тонкий лёд под сильным снегопадом ушёл
    под воду, затем шаг модели, затем расход энергии — намерзание морозит снежуру
    (п.9), таяние съедает снег (п.5), а теплота воды ест лёд снизу (1.8.D). Поток
    ``q_w_m2`` в точке — поток модели через поверхность (таяния снизу в нём нет:
    у него другая поверхность), а ``dh_ice_m`` — фактическое изменение льда: кроме
    остатка энергии после таяния снега туда входят и домёрзшая снежура, и лёд,
    съеденный водой снизу (``ice_melted_in_water_m``), а утонувший под снегопадом
    лёд вычтен целиком. Пока вода теплее нуля, лёд не нарастает у той модели, которая
    её слушается: морозить энергии часа нечего — вода съела бы новый лёд тут же
    (1.8.B, 1.8.E п.9), поэтому ``growing`` у таких часов описывает поток, а не толщину.
    Пропуски не меняют состояние (в том числе не добавляют снега и не охлаждают воду)
    и лишь уменьшают :attr:`StateSeries.coverage`; лёд не уходит ниже нуля, а стаявший
    до нуля уносит снег с собой (п.5). Слой, поставленный замером «льда нет» на воду,
    держится там, пока его час не посчитан: пропуск состояния не меняет, а первый
    посчитанный час слой либо домораживает в лёд (п.9), либо сносит его вместе с
    водой (п.5).
    """
    active: IceModel = _resolve_model(model)
    #: Знает ли модель воду (1.8.B): эмпирические пресеты — формулы роста по температуре
    #: воздуха, водного столба они не знают, и лёд их тёплая вода не держит (ICE-123).
    #: Проверяется до обёртки таяния: она модель не меняет, только добавляет ветвь 1.8.D.
    knows_water = active.name not in WATER_BLIND_MODELS
    if melt is not None:
        active = wrap_with_melt(active, melt)
    hours = list(forcing)
    for grain in seeds:
        # Зерно называет час **этого** ряда: чужой индекс — замер, который не встал бы
        # в расчёт молча (P7, 1.6). Ряд, обрезанный вызывающим (окно отчёта, коридор,
        # сводка от факта до факта), обязан пересесть и зёрна — ядро о таком молчит
        # ровно до той поры, пока измерения не потеряются без следа.
        if not 0 <= grain.index < len(hours):
            raise ValueError(
                f"зерно замера на час {grain.index} вне ряда ({len(hours)} ч): "
                "замер не встал бы в расчёт молча (P7, 1.6)"
            )
    cover = SnowCover(snow) if snow is not None and snow.enabled else None
    state = init_state or IceState()
    column = SnowColumn(
        m_snow_kg_m2=max(0.0, state.m_snow_kg_m2),
        m_water_kg_m2=max(0.0, state.m_water_kg_m2),
    )
    by_index = {seed.index: seed for seed in seeds}
    #: Окно снегопада: за него складывается свежий снег, который топит тонкий лёд (п.9).
    storm_window_s = 0.0 if snow is None else max(0.0, snow.storm_window_h) * SECONDS_PER_HOUR
    fresh_storm: deque[tuple[float, float]] = deque()
    #: Режим затопления: лёд утонул под снегопадом и, пока снегопад идёт, а вода
    #: теплее нуля, заново не нарастает — новый лёд под снежурой ждёт мороза (п.9).
    drowned = False
    water_temp_c = None if water is None else water.start_temp_c
    points: list[StatePoint] = []
    for index, hour in enumerate(hours):
        elapsed_s = index * step_seconds
        seed = by_index.get(index)
        if seed is not None:
            # Замер важнее расчёта: с его часа состояние берётся из наблюдения (1.6).
            if seed.column is not None and cover is None:
                raise ValueError(
                    f"зерно замера на час {index} задаёт слой снега, а снег не ведётся "
                    "(``snow`` не задан или выключен): слой был бы отброшен молча (P7)"
                )
            if seed.column is not None:
                column = seed.column
            state = _seeded(state, column, seed, cover)
            if water is not None and state.h_ice_m > 0.0:
                # Замер вернул лёд на воду: столб у нуля, как и лёд (1.8.A, 1.8.B).
                # Ряд остывания (и оценка ``water_temp_start_c``) описывает воду **без**
                # льда, поэтому без этого тёплая вода ела бы измеренный лёд снизу
                # (1.8.D, ICE-112) — и на старте ряда, и внутри него.
                water_temp_c = 0.0
        state_before, column_before = state, column
        water_at_start = water_temp_c
        #: Вода ещё теплее нуля (1.8.B): теплота у неё есть, и лёд её слушается.
        water_warm = water_at_start is not None and float(water_at_start) > 0.0
        #: Слушается ли лёд воды: ``onset.water_warming`` выключает разом и запрет роста,
        #: и таяние снизу, а снег вода ест в любом случае (1.8.B, ICE-103, ICE-112).
        #: У модели, которая воды не знает (``WATER_BLIND_MODELS``), ветвей нет вовсе:
        #: тёплый столб держал бы её лёд нулём, и «коридор» пресетов погас бы (ICE-123).
        ice_follows_water = (
            water_warm and knows_water and (water is None or water.params.water_warming)
        )
        uncertain = False
        melted_in_water_kg_m2 = 0.0
        smothered_m = 0.0
        blown_kg_m2 = 0.0
        melted_from_below_m = 0.0
        sink_j_m2 = 0.0
        if cover is not None and hour.temp_c is not None:
            # Слой ведётся и без льда: снег, утопивший лёд (или лежащий на открытой
            # воде), становится снежурой, а не сходит (1.8.E п.9). Вода под ним
            # (1.8.B) решает, останется ли снег в ней: пока T_w > 0, она его ест.
            water_melt_kg_m2 = 0.0
            if water is not None and water_at_start is not None and state.h_ice_m <= 0.0:
                water_melt_kg_m2 = water.melt_kg_m2(water_at_start, step_seconds)
            accumulated = cover.accumulate(
                column,
                hour,
                step_seconds,
                h_ice_m=state.h_ice_m,
                water_melt_kg_m2=water_melt_kg_m2,
            )
            column, uncertain = accumulated.column, accumulated.uncertain
            melted_in_water_kg_m2 = accumulated.melted_in_water_kg_m2
            sink_j_m2 += melted_in_water_kg_m2 * L_FUSION_J_KG
            # Ветер уносит рыхлый сухой снег того же часа (1.8.E п.10): снегопад часа
            # уже в слое, а затопление (п.9, ``smothers_ice``) считается по сдутой
            # массе — снесённый снег лёд не топит, а ``R_snow`` отвечает лежащему слою.
            blown = cover.wind_blow(column, hour, step_seconds)
            column, blown_kg_m2 = blown.column, blown.blown_kg_m2
            state = _state_with_snow(state, h_ice_m=state.h_ice_m, column=column, cover=cover)
            if storm_window_s > 0.0:
                fresh_storm.append((elapsed_s, accumulated.fresh_kg_m2))
                while fresh_storm and elapsed_s - fresh_storm[0][0] >= storm_window_s:
                    fresh_storm.popleft()
                fresh_window_kg_m2 = sum(mass for _, mass in fresh_storm)
                storm_over = fresh_window_kg_m2 >= cover.params.storm_fresh_kg_m2
                if drowned and not (storm_over and water_warm):
                    # Снегопад кончился или вода замёрзла: затопление пережито — лёд
                    # снова нарастает как обычно, а снежура мёрзнет первой (п.9).
                    drowned = False
                if drowned or cover.smothers_ice(
                    column,
                    state.h_ice_m,
                    fresh_window_kg_m2=fresh_window_kg_m2,
                    water_temp_c=water_at_start,
                ):
                    # Сильный снегопад утопил тонкий лёд: он не переживает затопления —
                    # вода стоит над ним и отнимает его теплоту (1.8.E п.9, ICE-103).
                    drowned = True
                    smothered_m = state.h_ice_m
                    sink_j_m2 += smothered_m * RHO_ICE_KG_M3 * L_FUSION_J_KG
                    state = _state_with_snow(state, h_ice_m=0.0, column=column, cover=cover)
        result = active.step(state, hour, step_seconds)
        if result.gap:
            # Пропуск часа не меняет состояние: слой возвращается к началу часа (P7),
            # вместе с ним — и окно снегопада: снега этого часа в слое нет.
            state, column = state_before, column_before
            if storm_window_s > 0.0 and fresh_storm and fresh_storm[-1][0] == elapsed_s:
                fresh_storm.pop()
            points.append(
                _point(
                    index,
                    state,
                    column,
                    cover,
                    dh_ice_m=0.0,
                    q_w_m2=0.0,
                    gap=True,
                    growing=False,
                    water_temp_c=water_at_start,
                )
            )
            continue
        dh_ice = result.dh_ice_m
        if drowned:
            # Под снежурой в тёплой воде льда нет и не будет, пока стоит снегопад:
            # морозить энергии часа нечего, а лёд, наросший было, вода съела бы тут же
            # (1.8.E п.9). Снежура ждёт первого мороза (п.9).
            dh_ice = 0.0
        else:
            if ice_follows_water and state.h_ice_m <= 0.0 and dh_ice > 0.0:
                # Лёд ещё не встал, а вода теплее нуля (1.8.B): морозить нечего — новый
                # лёд вода отняла бы тут же (ICE-112). Потока таяния это не касается:
                # там энергии часа расходуется вниз, как и раньше (1.8.E п.5). Опция
                # ``onset.water_warming: false`` выключает ворота вместе с таянием.
                dh_ice = 0.0
            if cover is not None:
                # Энергия часа тратится по порядку: снежура мёрзнет первой (п.9), снег
                # тает первым (п.5), а лёд получает то, что осталось.
                frozen = cover.freeze(column, dh_ice)
                column, dh_ice = frozen.column, frozen.dh_ice_m
                melted = cover.melt(column, dh_ice)
                column, dh_ice = melted.column, melted.dh_ice_m
            remaining_m = state.h_ice_m + dh_ice
            if (
                remaining_m > 0.0
                and water is not None
                and ice_follows_water
                and water_at_start is not None
            ):
                # Теплота воды ест лёд снизу (1.8.B, 1.8.D): поток идёт от воды в лёд, и
                # вода остывает на него тем же столбом C_w, что и на съеденный снег.
                melted_from_below_m = min(
                    water.ice_melt_m(water_at_start, step_seconds), remaining_m
                )
                dh_ice -= melted_from_below_m
                sink_j_m2 += melted_from_below_m * RHO_ICE_KG_M3 * L_FUSION_J_KG
            if state.h_ice_m + dh_ice <= 0.0:
                if state.h_ice_m <= 0.0 and column.is_wet:
                    # Снежура в воде льда не ждёт: слой уже лежал в воде (п.9), его
                    # съедает вода с поверхности, а остаток мёрзнет первым морозом. Со
                    # льдом он не «сходит вместе»: льда под ним и не было (ICE-101).
                    dh_ice = 0.0
                else:
                    # Лёд стаял: снег сходит вместе с ним, дальше — «открытая вода».
                    dh_ice = -state.h_ice_m
                    column = SnowColumn()
            state = _state_with_snow(
                state, h_ice_m=state.h_ice_m + dh_ice, column=column, cover=cover
            )
        if water is not None and water_at_start is not None and hour.temp_c is not None:
            # Снег и лёд, ушедшие в воду, отнимают её теплоту (1.8.B): столб остывает
            # и от них тоже, а не только от воздуха. Стоящий лёд воздуха к воде не
            # пускает: под ним её поверхность не теплее нуля, поэтому оттепель столб не
            # греет (``step_under_ice``, ICE-139) — иначе теплота у воды подо льдом
            # появлялась бы из воздуха, которого лёд к ней не пускает, а вода ела бы ею
            # лёд снизу и топила бы его, как только снегопад перекрыл бы порог (ICE-103).
            if state_before.h_ice_m > 0.0:
                water_temp_c = water.step_under_ice(
                    water_at_start, float(hour.temp_c), step_seconds, sink_j_m2=sink_j_m2
                )
            else:
                water_temp_c = water.step(
                    water_at_start, float(hour.temp_c), step_seconds, sink_j_m2=sink_j_m2
                )
        mismatch = cover is not None and cover.observed_mismatch(column, hour.snow_depth_m)
        #: Изменение льда для точки: утонувший под снегопадом лёд ушёл из состояния
        #: до шага модели, поэтому в приращении часа он тоже виден (1.8.E п.9).
        dh_reported = dh_ice - smothered_m
        points.append(
            _point(
                index,
                state,
                column,
                cover,
                dh_ice_m=dh_reported,
                q_w_m2=result.q_w_m2,
                gap=False,
                growing=result.growing,
                uncertain=uncertain,
                mismatch=mismatch,
                water_temp_c=water_temp_c,
                snow_melted_in_water_kg_m2=melted_in_water_kg_m2,
                ice_smothered_m=smothered_m,
                ice_melted_in_water_m=melted_from_below_m,
                blown_kg_m2=blown_kg_m2,
            )
        )
    return StateSeries(model=active.name, step_seconds=step_seconds, points=tuple(points))

