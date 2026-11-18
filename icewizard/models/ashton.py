"""Пресет Эштон (1989) — рост тонкого льда с теплоотдачей «лёд → воздух».

Первоисточник: G. D. Ashton, «Thin Ice Growth», *Water Resources Research*
25(3):564–566, 1989. Аналитическое решение (уравнения (4)–(6)):

.. code-block:: text

    h(t) = sqrt((h0 + k/H_ia)² + 2k/(ρ·L)·ΔT·t) − k/H_ia

При ``t → 0`` скорость роста конечна (в отличие от Стефана). ``H_ia`` — объёмный
коэффициент теплоотдачи, Вт/(м²·К): 10 — штиль, 20…25 — типично, до 30 — открытые
ветреные места; уточнение Åjne (2014): ``H_ia = 4.6 + 2·V``.

Пресет — предельный случай ядра ``energy`` при ``q_rad = 0`` и ``h_air = H_ia``
(``R_total`` как в ядре). Таяния в пресете нет: жёсткий гейт ``T_air ≥ 0 → рост 0``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..units import K_ICE_W_MK, RHO_L_J_M3, SECONDS_PER_HOUR, STEFAN_2K_RL
from .base import (
    Forcing,
    IceState,
    StepResult,
    gap_result,
    no_ice_change,
    result_from_flux,
    surface_flux_w_m2,
)


def h_ia_from_wind(
    wind_ms: float,
    radiant_windless_w_m2k: float = 4.6,
    per_ms_w_m2k: float = 2.0,
) -> float:
    """``H_ia = 4.6 + 2·V`` (уточнение Åjne, 2014), Вт/(м²·К)."""
    return float(radiant_windless_w_m2k) + float(per_ms_w_m2k) * float(wind_ms)


def thickness_m(delta_t_c: float, hours: float, h_ia: float = 20.0, h0_m: float = 0.0) -> float:
    """Толщина льда через ``hours`` часов, м (аналитика Ashton, эталон первоисточника)."""
    a = K_ICE_W_MK / float(h_ia)
    inner = (float(h0_m) + a) ** 2 + (
        STEFAN_2K_RL * float(delta_t_c) * float(hours) * SECONDS_PER_HOUR
    )
    return math.sqrt(inner) - a


@dataclass(frozen=True)
class AshtonParams:
    """Параметры пресета Эштон (раздел ``models.ashton`` конфига)."""

    h_ia_w_m2k: float = 20.0
    wind_dependent: bool = True
    radiant_windless_w_m2k: float = 4.6
    per_ms_w_m2k: float = 2.0
    k_ice_w_mk: float = K_ICE_W_MK
    rho_l_j_m3: float = RHO_L_J_M3

    def h_ia_for(self, wind_ms: float) -> float:
        """Действующий ``H_ia``: константа либо ``4.6 + 2·V``, Вт/(м²·К)."""
        if self.wind_dependent:
            return h_ia_from_wind(wind_ms, self.radiant_windless_w_m2k, self.per_ms_w_m2k)
        return self.h_ia_w_m2k


class AshtonModel:
    """Пресет Эштон: ``q_rad = 0``, ``h_air = H_ia``, ``R_total`` как в ядре."""

    name = "ashton"

    def __init__(self, params: AshtonParams | None = None) -> None:
        self.params = params or AshtonParams()

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        if forcing.temp_c is None:
            return gap_result()
        temp_c = float(forcing.temp_c)
        if temp_c >= 0.0:
            return no_ice_change()
        h_air = self.params.h_ia_for(forcing.wind_or_calm())
        r_total = max(0.0, state.h_ice_m) / self.params.k_ice_w_mk + max(0.0, state.r_snow_m2k_w)
        flux = surface_flux_w_m2(h_air, temp_c, q_rad_w_m2=0.0, r_total_m2k_w=r_total)
        return result_from_flux(flux, dt_s, self.params.rho_l_j_m3)
