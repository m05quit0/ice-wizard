"""Пресет Åjne — «чистое» правило большого пальца в почасовом интеграле.

Первоисточник: книга M. Åjne «Ice physics for recreational ice-users» (стр. 70) и
официальная таблица расчёта (``reference/ajne-thin-ice-growth.ods``); правило:

.. code-block:: text

    dh/dt = 0.05·F + 0.02·V·F + 0.7·(1 − f)   [мм/ч]

где ``F`` — градусы ниже нуля, ``V`` — скорость ветра (в первоисточнике mph, поэтому
коэффициент пересчитывается как ``0.02 / 0.447``), ``f`` — облачность долей.

Пресет — предельный случай ядра ``energy`` при ``R_total = 0`` (нет сопротивления
льда и снега), поэтому в СИ те же коэффициенты выражаются через ``h_eff(V)`` и
``q_rad(f)``. Точные числа воспроизводит ``tools/verify_sources.py`` (разделы 1, 2, 9).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..units import MM_PER_HOUR_TO_M_PER_S, MPH_TO_MS, RHO_L_J_M3
from .base import (
    Forcing,
    IceState,
    StepResult,
    gap_result,
    no_ice_change,
    result_from_flux,
    surface_flux_w_m2,
)

# --- Эмпирические коэффициенты Åjne (первоисточник) --------------------------
AJNE_TEMP_COEF_MM_PER_H_C: float = 0.05
"""Слагаемое температуры, мм/ч на градус ниже нуля."""

AJNE_WIND_COEF_MM_PER_H_C_MPH: float = 0.02
"""Слагаемое ветра (калибровка первоисточника — на mph), мм/ч на (mph·градус)."""

AJNE_SKY_COEF_MM_PER_H: float = 0.7
"""Слагаемое излучения (ясное небо), мм/ч."""

AJNE_WIND_COEF_MM_PER_H_C_MS: float = AJNE_WIND_COEF_MM_PER_H_C_MPH / MPH_TO_MS
"""Тот же коэффициент для м/с: 0.02 / 0.447 = 0.04474272930648768."""

# --- Производные СИ-константы (1.8.C): 1 мм/(ч·К) = 85.0772 Вт/(м²·К) --------
_CONV: float = MM_PER_HOUR_TO_M_PER_S * RHO_L_J_M3

ENERGY_CONDUCTANCE_BASE_W_M2K: float = AJNE_TEMP_COEF_MM_PER_H_C * _CONV
"""Базовое слагаемое ``h_eff`` ≈ 4.253861111111111 Вт/(м²·К)."""

ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS: float = AJNE_WIND_COEF_MM_PER_H_C_MS * _CONV
"""Ветровое слагаемое ``h_eff`` ≈ 3.806587124036789 Вт/(м²·К) на (м/с)."""

ENERGY_RADIATIVE_CLEAR_SKY_W_M2: float = AJNE_SKY_COEF_MM_PER_H * _CONV
"""Радиационные потери при ясном небе ≈ 59.55405555555555 Вт/м²."""


def _wind_coef_mm_per_h_c(wind_unit: str) -> float:
    if wind_unit in ("m/s", "ms"):
        return AJNE_WIND_COEF_MM_PER_H_C_MS
    if wind_unit == "mph":
        return AJNE_WIND_COEF_MM_PER_H_C_MPH
    raise ValueError("wind_unit должен быть 'mph' или 'm/s'")


def rate_mm_per_hour(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    wind_unit: str = "mph",
) -> float:
    """Скорость намерзания по правилу Åjne, мм/ч.

    ``temp_c`` — температура воздуха, °C (рост только при ``< 0``); ``wind`` — ветер в
    единицах ``wind_unit``; ``cloud_percent`` — облачность ``0…100 %``.
    """
    wind_coef = _wind_coef_mm_per_h_c(wind_unit)
    frost_c = max(0.0, -float(temp_c))
    temp_term = AJNE_TEMP_COEF_MM_PER_H_C * frost_c
    wind_term = wind_coef * float(wind) * frost_c
    sky_term = AJNE_SKY_COEF_MM_PER_H * (100.0 - float(cloud_percent)) / 100.0
    return temp_term + wind_term + sky_term


def terms_mm_per_hour(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    wind_unit: str = "mph",
) -> tuple[float, float, float]:
    """Вклады трёх слагаемых (температура, ветер, излучение), мм/ч."""
    wind_coef = _wind_coef_mm_per_h_c(wind_unit)
    frost_c = max(0.0, -float(temp_c))
    return (
        AJNE_TEMP_COEF_MM_PER_H_C * frost_c,
        wind_coef * float(wind) * frost_c,
        AJNE_SKY_COEF_MM_PER_H * (100.0 - float(cloud_percent)) / 100.0,
    )


def growth_mm(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    hours: float,
    wind_unit: str = "mph",
) -> float:
    """Прирост льда за интервал (мм) = скорость × длительность."""
    return rate_mm_per_hour(temp_c, wind, cloud_percent, wind_unit) * float(hours)


def surface_conductance_w_m2k(wind_ms: float) -> float:
    """``h_eff = 4.2539 + 3.8066·V`` — коэффициент «лёд → воздух», Вт/(м²·К)."""
    return ENERGY_CONDUCTANCE_BASE_W_M2K + ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS * float(wind_ms)


def wind_for_conductance_w_m2k(h_eff_w_m2k: float) -> float:
    """Скорость ветра (м/с), при которой ``h_eff`` равна заданной, Вт/(м²·К)."""
    return (float(h_eff_w_m2k) - ENERGY_CONDUCTANCE_BASE_W_M2K) / (
        ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS
    )


def radiative_loss_w_m2(cloud_fraction: float) -> float:
    """``q_rad = 59.554·(1 − f)`` — радиационные потери, Вт/м²; ``f`` — облачность долей."""
    return ENERGY_RADIATIVE_CLEAR_SKY_W_M2 * (1.0 - float(cloud_fraction))


@dataclass(frozen=True)
class AjneParams:
    """Параметры пресета Åjne (производные первоисточника, раздел ``models.ajne``)."""

    coef_temperature_mm_per_h_c: float = AJNE_TEMP_COEF_MM_PER_H_C
    coef_wind_mm_per_h_c_ms: float = AJNE_WIND_COEF_MM_PER_H_C_MS
    coef_radiation_mm_per_h: float = AJNE_SKY_COEF_MM_PER_H
    rho_l_j_m3: float = RHO_L_J_M3

    def surface_conductance_w_m2k(self, wind_ms: float) -> float:
        """``h_eff(V)`` из коэффициентов пресета, Вт/(м²·К)."""
        return self.coef_temperature_mm_per_h_c * _CONV + (
            self.coef_wind_mm_per_h_c_ms * _CONV * float(wind_ms)
        )

    def radiative_loss_w_m2(self, cloud_fraction: float) -> float:
        """``q_rad(f)`` из коэффициентов пресета, Вт/м²."""
        return self.coef_radiation_mm_per_h * _CONV * (1.0 - float(cloud_fraction))


class AjneModel:
    """Пресет Åjne: ``R_total = 0`` и жёсткий гейт ``T_air ≥ 0 → рост 0`` (1.8.C)."""

    name = "ajne"

    def __init__(self, params: AjneParams | None = None) -> None:
        self.params = params or AjneParams()

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        if forcing.temp_c is None:
            return gap_result()
        temp_c = float(forcing.temp_c)
        if temp_c >= 0.0:
            return no_ice_change()
        h_air = self.params.surface_conductance_w_m2k(forcing.wind_or_calm())
        q_rad = self.params.radiative_loss_w_m2(forcing.cloud_or_overcast())
        flux = surface_flux_w_m2(h_air, temp_c, q_rad, r_total_m2k_w=0.0)
        return result_from_flux(flux, dt_s, self.params.rho_l_j_m3)
