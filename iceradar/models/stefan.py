"""Пресет Стефан — классическая модель «корень из градусо-суток».

.. code-block:: text

    h = α·sqrt(2k/(ρ·L)·ΔT·t)

``α ≈ 0.6`` («usually found to be about 0.6», Ashton 1989). Не годится для очень
тонкого льда (сингулярность при ``t → 0``), игнорирует ветер, облачность и снег.
Пресет — предельный случай ядра ``energy`` при ``h_air → ∞`` (поверхность мгновенно
принимает температуру воздуха) с ``α²``-масштабом потока; ``R_total = h_ice/k_ice``.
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
)

STEFAN_MIN_H_M: float = 1e-12
"""Порог «нулевой» толщины, ниже которого первый шаг считается аналитически."""


def thickness_m(delta_t_c: float, hours: float, alpha: float = 1.0) -> float:
    """Толщина льда через ``hours`` часов, м — эталон ``tools/verify_sources.py`` (раздел 3)."""
    return float(alpha) * math.sqrt(
        STEFAN_2K_RL * float(delta_t_c) * float(hours) * SECONDS_PER_HOUR
    )


@dataclass(frozen=True)
class StefanParams:
    """Параметры пресета Стефан (раздел ``models.stefan`` конфига)."""

    alpha: float = 0.6
    k_ice_w_mk: float = K_ICE_W_MK
    rho_l_j_m3: float = RHO_L_J_M3


class StefanModel:
    """Пресет Стефан: ``q_rad = 0``, ``h_air → ∞``, ``α``-масштаб потока."""

    name = "stefan"

    def __init__(self, params: StefanParams | None = None) -> None:
        self.params = params or StefanParams()

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        if forcing.temp_c is None:
            return gap_result()
        temp_c = float(forcing.temp_c)
        if temp_c >= 0.0:
            return no_ice_change()
        rho_l = self.params.rho_l_j_m3
        dT = -temp_c
        if state.h_ice_m <= STEFAN_MIN_H_M:
            # Первый шаг от нуля: аналитическая формула (у скорости нет конечного предела).
            dh = thickness_m(dT, dt_s / SECONDS_PER_HOUR, self.params.alpha)
            flux = -dh * rho_l / dt_s if dt_s > 0.0 else 0.0
            return StepResult(q_w_m2=flux, dh_ice_m=dh, dh_ice_m_per_s=dh / dt_s)
        # Предел h_air → ∞: q = T_air·k/h_ice; масштаб роста α² (эквивалент α·sqrt).
        q_w_m2 = temp_c * self.params.k_ice_w_mk / state.h_ice_m
        dh_dt = (self.params.alpha**2) * (-q_w_m2) / rho_l
        return StepResult(q_w_m2=-dh_dt * rho_l, dh_ice_m=dh_dt * dt_s, dh_ice_m_per_s=dh_dt)
