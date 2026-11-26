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
только пропитаться водой и примерзнуть первым морозом.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .melt import MeltParams, wrap_with_melt
from .models import IceModel, create_model
from .models.base import Forcing, IceState
from .snow import SnowColumn, SnowCover, SnowParams
from .units import SECONDS_PER_HOUR, m_to_mm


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
    """Вода в порах слоя — снежура (1.8.E п.9), кг/м²; ``> 0`` — слой пропитан."""

    slush: bool = False
    """Слой на конец часа был снежурой (1.8.E п.9)."""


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
    )


def integrate(
    forcing: Iterable[Forcing],
    *,
    model: IceModel | str = "energy",
    init_state: IceState | None = None,
    step_seconds: float = SECONDS_PER_HOUR,
    melt: MeltParams | None = None,
    snow: SnowParams | None = None,
    seeds: Sequence[StateSeed] = (),
) -> StateSeries:
    """Проинтегрировать часовой ряд: :class:`Forcing` → :class:`StateSeries`.

    ``model`` — имя из реестра или готовая модель; ``init_state`` — состояние на
    начало ряда; ``step_seconds`` — длительность шага (по умолчанию 1 ч);
    ``melt`` — параметры таяния (1.8.D); ``snow`` — параметры снега (1.8.E);
    ``seeds`` — полевые замеры: часы ряда, с которых состояние берётся из
    наблюдения (§1.6).

    Без ``melt`` модель работает как есть: ядро ``energy`` тает само, а пресеты —
    нет (см. :mod:`icewizard.melt`). Без ``snow`` снег не ведётся вовсе: модели
    пользуются сопротивлением ``init_state.r_snow_m2k_w``, как задал вызывающий.
    Со ``snow`` масса и плотность слоя считаются по осадкам и возрасту (1.8.E), а
    ``init_state.m_snow_kg_m2`` задаёт снег на начало ряда — слой считается свежим,
    потому что возраст слоя в конфиге не хранится, а ``init_state.m_water_kg_m2`` —
    уже пропитанный водой слой (снежура, 1.8.E п.9). Зерно замера (``seeds``, 1.6)
    этим не ограничено: оно названо своим часом, задаёт и лёд, и массу с возрастом
    слоя, и заменяет накопленное до него состояние — замер важнее расчёта, а от
    его часа и лёд, и снег снова идут своим ходом.

    Порядок внутри часа: слой накопил снег и пропитался (если утопил лёд), затем
    шаг модели, затем расход энергии — намерзание морозит снежуру (п.9), таяние
    съедает снег (п.5). Поток ``q_w_m2`` в точке — поток модели через поверхность,
    а ``dh_ice_m`` — фактическое изменение льда: кроме остатка энергии после таяния
    снега туда входит и домёрзшая снежура. Пропуски не меняют состояние (в том
    числе не добавляют снега) и лишь уменьшают :attr:`StateSeries.coverage`; лёд не
    уходит ниже нуля, а стаявший до нуля уносит снег с собой.
    """
    active: IceModel = _resolve_model(model)
    if melt is not None:
        active = wrap_with_melt(active, melt)
    cover = SnowCover(snow) if snow is not None and snow.enabled else None
    state = init_state or IceState()
    column = SnowColumn(
        m_snow_kg_m2=max(0.0, state.m_snow_kg_m2),
        m_water_kg_m2=max(0.0, state.m_water_kg_m2),
    )
    by_index = {seed.index: seed for seed in seeds}
    points: list[StatePoint] = []
    for index, hour in enumerate(forcing):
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
        state_before, column_before = state, column
        uncertain = False
        if cover is not None and hour.temp_c is not None:
            # Слой ведётся и без льда: снег, утопивший лёд (или лежащий на открытой
            # воде), становится снежурой, а не сходит (1.8.E п.9).
            accumulated = cover.accumulate(column, hour, step_seconds, h_ice_m=state.h_ice_m)
            column, uncertain = accumulated.column, accumulated.uncertain
            state = _state_with_snow(state, h_ice_m=state.h_ice_m, column=column, cover=cover)
        result = active.step(state, hour, step_seconds)
        if result.gap:
            # Пропуск часа не меняет состояние: слой возвращается к началу часа (P7).
            state, column = state_before, column_before
            points.append(
                _point(
                    index, state, column, cover, dh_ice_m=0.0, q_w_m2=0.0, gap=True, growing=False
                )
            )
            continue
        dh_ice = result.dh_ice_m
        if cover is not None:
            # Энергия часа тратится по порядку: снежура мёрзнет первой (п.9), снег тает
            # первым (п.5), а лёд получает то, что осталось.
            frozen = cover.freeze(column, dh_ice)
            column, dh_ice = frozen.column, frozen.dh_ice_m
            melted = cover.melt(column, dh_ice)
            column, dh_ice = melted.column, melted.dh_ice_m
        if state.h_ice_m + dh_ice <= 0.0:
            # Лёд стаял: снег сходит вместе с ним, дальше состояние — «открытая вода».
            dh_ice = -state.h_ice_m
            column = SnowColumn()
        state = _state_with_snow(state, h_ice_m=state.h_ice_m + dh_ice, column=column, cover=cover)
        mismatch = cover is not None and cover.observed_mismatch(column, hour.snow_depth_m)
        points.append(
            _point(
                index,
                state,
                column,
                cover,
                dh_ice_m=dh_ice,
                q_w_m2=result.q_w_m2,
                gap=False,
                growing=result.growing,
                uncertain=uncertain,
                mismatch=mismatch,
            )
        )
    return StateSeries(model=active.name, step_seconds=step_seconds, points=tuple(points))

