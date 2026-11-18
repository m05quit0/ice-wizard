"""Проверки производных СИ-констант ядра (ICE-22, 1.8.C).

Эталоны: ``0.05 мм/(ч·°C)``, ``0.02/0.447 мм/(ч·°C·(м/с))`` и ``0.7 мм/ч``,
переведённые в Вт/м²-единицы; свободный член сравнивается с ``H_ia = 4.6`` из
уточнения Åjne-2014, а ``h_eff(V)`` — с вилкой Эштона 10…30 Вт/(м²·К).
"""

from __future__ import annotations

import pytest
from icewizard.models.ajne import (
    ENERGY_CONDUCTANCE_BASE_W_M2K,
    ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS,
    ENERGY_RADIATIVE_CLEAR_SKY_W_M2,
    radiative_loss_w_m2,
    surface_conductance_w_m2k,
    wind_for_conductance_w_m2k,
)
from icewizard.units import SIGMA_W_M2_K4, T0_K


def test_derived_conductance_base() -> None:
    """Слагаемое температуры → 4.253861111111111 Вт/(м²·К)."""
    assert ENERGY_CONDUCTANCE_BASE_W_M2K == pytest.approx(4.253861111111111, abs=1e-9)


def test_derived_conductance_wind() -> None:
    """Слагаемое ветра → 3.806587124036789 Вт/(м²·К) на (м/с)."""
    assert ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS == pytest.approx(3.806587124036789, abs=1e-9)


def test_derived_radiative_clear_sky() -> None:
    """Слагаемое излучения (ясно) → 59.55405555555555 Вт/м²."""
    assert ENERGY_RADIATIVE_CLEAR_SKY_W_M2 == pytest.approx(59.55405555555555, abs=1e-9)


def test_radiative_loss_is_zero_when_overcast() -> None:
    """При полной облачности излучение не теряется."""
    assert radiative_loss_w_m2(1.0) == pytest.approx(0.0)
    assert radiative_loss_w_m2(0.0) == pytest.approx(ENERGY_RADIATIVE_CLEAR_SKY_W_M2)


def test_free_term_matches_ajne_2014() -> None:
    """Свободный член отличается от ``4.6`` (Åjne-2014) менее чем на 10 %."""
    deviation_pct = abs(surface_conductance_w_m2k(0.0) - 4.6) / 4.6 * 100.0
    assert 0.0 <= deviation_pct <= 10.0


def test_free_term_equals_boltzmann_derivative() -> None:
    """``4·σ·T0³ ≈ 4.6`` Вт/(м²·К) — физический смысл свободного члена."""
    assert 4.5 <= 4 * SIGMA_W_M2_K4 * T0_K**3 <= 4.7


def test_conductance_wind_scale() -> None:
    """Вилка Эштона 10…30 Вт/(м²·К) достигается при V ≈ 1.51…6.76 м/с."""
    assert wind_for_conductance_w_m2k(10.0) == pytest.approx(1.51, abs=0.02)
    assert wind_for_conductance_w_m2k(20.0) == pytest.approx(4.1366, abs=0.01)
    assert wind_for_conductance_w_m2k(30.0) == pytest.approx(6.76, abs=0.02)
    assert surface_conductance_w_m2k(wind_for_conductance_w_m2k(20.0)) == pytest.approx(20.0)
