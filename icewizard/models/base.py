"""Общий интерфейс и представления состояния моделей роста/таяния льда.

Ядро проекта (FR-12) — чистая функция «часовой ряд метеоданных + начальное
состояние → ряд состояний льда». Все модели (ядро ``energy`` и её предельные
случаи ``ajne``/``ashton``/``stefan``) реализуют один протокол :class:`IceModel`
и различаются только параметрами и способом учёта тепловых сопротивлений.

Модуль не ходит в сеть и не читает файлы (P2): это позволяет тестировать ядро
на эталонах без данных.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, runtime_checkable

from ..units import RHO_L_J_M3


class PrecipType(str, Enum):
    """Тип осадков часа (FR-07).

    Живёт в ядре, а не в слое данных: это часть контракта входа ядра
    (:class:`Forcing`, FR-12), а не формат конкретного источника. Источники
    приводят свои подписи к этим значениям и складывают вид часа из нескольких
    сводок сами (:func:`icewizard.providers.base.combine_precip_types`).
    """

    NONE = "none"
    RAIN = "rain"
    SNOW = "snow"
    MIXED = "mixed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Forcing:
    """Метеоданные одного часа (СИ).

    Пропуск измерения — ``None``, а не ноль (P7). Ключевое поле для расчёта —
    ``temp_c``; при ``None`` шаг модели помечается как пропуск (``StepResult.gap``).
    ``precip_type``, ``snowfall_kg_m2`` и ``snow_depth_m`` — данные для модели
    снега (FR-19…FR-22): сама модель роста их не читает.
    """

    temp_c: float | None
    wind_ms: float | None = None
    cloud_fraction: float | None = None
    shortwave_w_m2: float | None = None
    snowfall_kg_m2: float | None = None
    precip_kg_m2: float | None = None
    precip_type: PrecipType | None = None
    """Тип осадков часа; ``None`` — источник его не сообщил (FR-20)."""

    snow_depth_m: float | None = None
    """Измеренная высота снежного покрова (у rp5 — колонка ``sss``), м (FR-20)."""


    def wind_or_calm(self) -> float:
        """Ветер для расчёта: пропуск трактуется как штиль (консервативно — меньше рост)."""
        return 0.0 if self.wind_ms is None else float(self.wind_ms)

    def cloud_or_overcast(self) -> float:
        """Облачность для расчёта: пропуск трактуется как полная (меньше радиационных потерь)."""
        return 1.0 if self.cloud_fraction is None else float(self.cloud_fraction)


@dataclass(frozen=True)
class IceState:
    """Состояние льда и снега на начало шага интегрирования."""

    h_ice_m: float = 0.0
    r_snow_m2k_w: float = 0.0
    m_snow_kg_m2: float = 0.0
    m_water_kg_m2: float = 0.0
    """Вода в порах снега — снежура (1.8.E п.9), кг/м².

    Модель роста её не читает: ``r_snow_m2k_w`` уже посчитан по пропитанному слою,
    а вода нужна, чтобы продолжить ведение слоя (продолжение интегрирования,
    ``StateSeries.end_state``) и чтобы замерзание снежуры знало свой бюджет.
    Пропитана водой только нижняя часть слоя — до уровня воды над льдом (п.9), —
    и ``r_snow_m2k_w`` посчитан с этим: у слоя две зоны, сухой снег и снежура.
    """


@dataclass(frozen=True)
class StepResult:
    """Результат одного шага модели."""

    q_w_m2: float
    """Поток через поверхность: ``> 0`` вниз (таяние), ``< 0`` вверх (намерзание)."""

    dh_ice_m: float
    """Изменение толщины льда за шаг (м); при таянии отрицательно."""

    dh_ice_m_per_s: float
    """Скорость изменения толщины льда, м/с."""

    gap: bool = False
    """Шаг пропущен из-за отсутствия ключевых данных (``temp_c is None``)."""

    @property
    def growing(self) -> bool:
        """``True``, если поток направлен вверх и лёд нарастает."""
        return self.q_w_m2 < 0.0


def gap_result() -> StepResult:
    """Пустой результат для часа без данных: состояние не меняется."""
    return StepResult(q_w_m2=0.0, dh_ice_m=0.0, dh_ice_m_per_s=0.0, gap=True)


def no_ice_change() -> StepResult:
    """Нулевое приращение без метки пропуска (например, жёсткий гейт ``T_air ≥ 0``)."""
    return StepResult(q_w_m2=0.0, dh_ice_m=0.0, dh_ice_m_per_s=0.0)


@runtime_checkable
class IceModel(Protocol):
    """Протокол модели роста/таяния льда."""

    name: str

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        """Выполнить один шаг интегрирования длительностью ``dt_s`` секунд."""
        ...


def surface_flux_w_m2(
    h_air_w_m2k: float,
    t_air_c: float,
    q_rad_w_m2: float,
    r_total_m2k_w: float,
) -> float:
    """Поток тепла через поверхность льда, Вт/м² (ядро 1.8.C).

    .. code-block:: text

        q = (h_air·T_air − q_rad) / (1 + h_air·R_total)

    ``q < 0`` — поток вверх (лёд нарастает), ``q > 0`` — поток вниз (таяние): знак
    потока и есть переключатель «рост/таяние» (решения Q14/Q15). При
    ``R_total = 0`` и ``q_rad = 0`` формула переходит в классическую связь
    «температура → приращение», а при ``R_total = 0`` — в правило Åjne (1.8.C).
    """
    return (h_air_w_m2k * t_air_c - q_rad_w_m2) / (1.0 + h_air_w_m2k * r_total_m2k_w)


def dh_ice_m_per_s_from_flux(q_w_m2: float, rho_l_j_m3: float = RHO_L_J_M3) -> float:
    """Скорость изменения толщины льда из потока: ``dh/dt = −q/(ρ·L)``, м/с."""
    return -q_w_m2 / rho_l_j_m3


def result_from_flux(q_w_m2: float, dt_s: float, rho_l_j_m3: float = RHO_L_J_M3) -> StepResult:
    """Собрать :class:`StepResult` из потока и длительности шага."""
    dh_dt = dh_ice_m_per_s_from_flux(q_w_m2, rho_l_j_m3)
    return StepResult(q_w_m2=q_w_m2, dh_ice_m=dh_dt * dt_s, dh_ice_m_per_s=dh_dt)


def r_snow_m2k_w(h_snow_m: float, k_snow_w_mk: float) -> float:
    """Тепловое сопротивление слоя снега ``h/k``, м²·К/Вт."""
    if k_snow_w_mk <= 0.0:
        raise ValueError("k_snow_w_mk должно быть положительным")
    return max(0.0, float(h_snow_m)) / k_snow_w_mk
