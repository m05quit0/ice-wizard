"""Ядро модели ice-wizard — почасовой интеграл правила Åjne, записанный в СИ (1.8.C).

Одно уравнение задаёт и рост, и таяние (решения Q14/Q15):

.. code-block:: text

    q = (h_air·T_air − q_rad(f)) / (1 + h_air·R_total)          [Вт/м²]
    R_total = h_ice/k_ice + R_snow,   q_rad(f) = 59.554·(1 − f)
    h_air(V) = h_eff(V) = 4.2539 + 3.8066·V

``q < 0`` — поток вверх, лёд нарастает; ``q > 0`` — поток вниз, лёд и снег тают.
При ``R_total = 0`` и морозе модель тождественна пресету ``ajne`` (численно —
``tools/compare_models.py``); при большей толщине сопротивления льда и снега
тормозят рост, которых в «чистом» правиле нет.

Сопротивление снега берётся из состояния (``IceState.r_snow_m2k_w``): его ведёт
модуль снега; ядро только использует результат.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..units import K_ICE_W_MK, RHO_L_J_M3
from .ajne import (
    ENERGY_CONDUCTANCE_BASE_W_M2K,
    ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS,
    ENERGY_RADIATIVE_CLEAR_SKY_W_M2,
)
from .base import Forcing, IceState, StepResult, gap_result, result_from_flux

K_SNOW_W_MK_DEFAULT: float = 0.20
"""Опорная теплопроводность снега, Вт/(м·К).

.. note::
   Значение условное (зависит от плотности) и помечено в конфиге как калибруемое.
   Из него модуль снега считает ``k_snow(ρ) = k_snow_w_mk · (ρ/300)`` (1.8.E п.3),
   а ядро пользуется уже готовым сопротивлением ``IceState.r_snow_m2k_w``: поэтому
   ``EnergyParams.k_snow_w_mk`` в самом ядре не участвует, а читается
   :meth:`icewizard.config.Config.snow_params`.
"""


@dataclass(frozen=True)
class EnergyParams:
    """Параметры ядра (раздел ``models.energy`` конфига)."""

    k_ice_w_mk: float = K_ICE_W_MK
    k_snow_w_mk: float = K_SNOW_W_MK_DEFAULT
    conductance_base_w_m2k: float = ENERGY_CONDUCTANCE_BASE_W_M2K
    conductance_wind_w_m2k_per_ms: float = ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS
    radiative_loss_clear_sky_w_m2: float = ENERGY_RADIATIVE_CLEAR_SKY_W_M2
    max_thin_ice_m: float = 0.05
    effective_temperature: bool = True
    solar: bool = False
    albedo_ice: float = 0.5
    albedo_snow: float = 0.8
    rho_l_j_m3: float = RHO_L_J_M3


class EnergyModel:
    """Ядро: ``h_eff(V)``, излучение, сопротивление льда и снега, знак потока → рост/таяние."""

    name = "energy"

    def __init__(self, params: EnergyParams | None = None) -> None:
        self.params = params or EnergyParams()

    def surface_conductance_w_m2k(self, wind_ms: float) -> float:
        """``h_eff(V)``, Вт/(м²·К)."""
        return self.params.conductance_base_w_m2k + (
            self.params.conductance_wind_w_m2k_per_ms * float(wind_ms)
        )

    def radiative_loss_w_m2(self, cloud_fraction: float) -> float:
        """``q_rad(f)``, Вт/м²."""
        return self.params.radiative_loss_clear_sky_w_m2 * (1.0 - float(cloud_fraction))

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        if forcing.temp_c is None:
            return gap_result()
        temp_c = float(forcing.temp_c)
        wind_ms = forcing.wind_or_calm()
        cloud_fraction = forcing.cloud_or_overcast()

        h_air = self.surface_conductance_w_m2k(wind_ms)
        q_rad = self.radiative_loss_w_m2(cloud_fraction)
        r_total = max(0.0, state.h_ice_m) / self.params.k_ice_w_mk + max(0.0, state.r_snow_m2k_w)

        driving = h_air * temp_c - q_rad
        driving += self._absorbed_solar_w_m2(state, forcing)

        if not self.params.effective_temperature and temp_c >= 0.0 and driving < 0.0:
            # Отключённая «приведённая температура»: жёсткий гейт — роста при плюсе нет (Q14).
            return StepResult(q_w_m2=0.0, dh_ice_m=0.0, dh_ice_m_per_s=0.0)

        flux = driving / (1.0 + h_air * r_total)
        return result_from_flux(flux, dt_s, self.params.rho_l_j_m3)

    def _absorbed_solar_w_m2(self, state: IceState, forcing: Forcing) -> float:
        """Поглощённая коротковолновая радиация (опция ``melt.solar``), Вт/м²."""
        if not self.params.solar or forcing.shortwave_w_m2 is None:
            return 0.0
        albedo = self.params.albedo_snow if state.m_snow_kg_m2 > 0.0 else self.params.albedo_ice
        return (1.0 - albedo) * float(forcing.shortwave_w_m2)
