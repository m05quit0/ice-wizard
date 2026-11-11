"""Пошаговый интегратор состояния льда (1.8.C, шаг 1 ч).

Один час — один вызов модели; переключение «рост/таяние» задаёт знак потока
(решения Q14/Q15), состояние не уходит ниже нуля, а пропуски данных не
подменяются нулём (P7): час без температуры помечается ``gap`` и не меняет
состояние. Модуль не знает про сеть и файлы (P2) — на вход идут готовые
:class:`~iceradar.models.base.Forcing`.

Таяние подключается необязательным аргументом ``melt`` (1.8.D): пресетам
``ajne``/``ashton``/``stefan`` его добавляет :mod:`iceradar.melt`, а ядру
``energy`` оно не нужно — там обе ветви суть одно уравнение.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .melt import MeltParams, wrap_with_melt
from .models import IceModel, create_model
from .models.base import Forcing, IceState
from .units import SECONDS_PER_HOUR, m_to_mm


@dataclass(frozen=True)
class StatePoint:
    """Состояние льда на конец часа вместе с итогом шага."""

    index: int
    h_ice_m: float
    r_snow_m2k_w: float
    m_snow_kg_m2: float
    dh_ice_m: float
    q_w_m2: float
    gap: bool
    growing: bool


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
    def end_state(self) -> IceState:
        """Состояние на конец ряда (для продолжения интегрирования)."""
        if not self.points:
            return IceState()
        last = self.points[-1]
        return IceState(
            h_ice_m=last.h_ice_m,
            r_snow_m2k_w=last.r_snow_m2k_w,
            m_snow_kg_m2=last.m_snow_kg_m2,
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


def _resolve_model(model: IceModel | str) -> IceModel:
    return create_model(model) if isinstance(model, str) else model


def integrate(
    forcing: Iterable[Forcing],
    *,
    model: IceModel | str = "energy",
    init_state: IceState | None = None,
    step_seconds: float = SECONDS_PER_HOUR,
    melt: MeltParams | None = None,
) -> StateSeries:
    """Проинтегрировать часовой ряд: :class:`Forcing` → :class:`StateSeries`.

    ``model`` — имя из реестра или готовая модель; ``init_state`` — состояние на
    начало ряда; ``step_seconds`` — длительность шага (по умолчанию 1 ч);
    ``melt`` — параметры таяния (1.8.D). Без ``melt`` модель работает как есть:
    ядро ``energy`` тает само, а пресеты — нет (см. :mod:`iceradar.melt`).

    Пропуски не меняют состояние и лишь уменьшают :attr:`StateSeries.coverage`.
    Таяние до нуля обнуляет снег на льду (снега без льда не бывает).
    """
    active: IceModel = _resolve_model(model)
    if melt is not None:
        active = wrap_with_melt(active, melt)
    state = init_state or IceState()
    points: list[StatePoint] = []
    for index, hour in enumerate(forcing):
        result = active.step(state, hour, step_seconds)
        if result.gap:
            points.append(
                StatePoint(
                    index=index,
                    h_ice_m=state.h_ice_m,
                    r_snow_m2k_w=state.r_snow_m2k_w,
                    m_snow_kg_m2=state.m_snow_kg_m2,
                    dh_ice_m=0.0,
                    q_w_m2=0.0,
                    gap=True,
                    growing=False,
                )
            )
            continue
        new_h_ice = state.h_ice_m + result.dh_ice_m
        if new_h_ice <= 0.0:
            # Лёд стаял: остаток шага съедает снег, дальше состояние — «открытая вода».
            points.append(
                StatePoint(
                    index=index,
                    h_ice_m=0.0,
                    r_snow_m2k_w=0.0,
                    m_snow_kg_m2=0.0,
                    dh_ice_m=-state.h_ice_m,
                    q_w_m2=result.q_w_m2,
                    gap=False,
                    growing=result.growing,
                )
            )
            state = IceState()
            continue
        state = IceState(
            h_ice_m=new_h_ice,
            r_snow_m2k_w=state.r_snow_m2k_w,
            m_snow_kg_m2=state.m_snow_kg_m2,
        )
        points.append(
            StatePoint(
                index=index,
                h_ice_m=state.h_ice_m,
                r_snow_m2k_w=state.r_snow_m2k_w,
                m_snow_kg_m2=state.m_snow_kg_m2,
                dh_ice_m=result.dh_ice_m,
                q_w_m2=result.q_w_m2,
                gap=False,
                growing=result.growing,
            )
        )
    return StateSeries(model=active.name, step_seconds=step_seconds, points=tuple(points))
