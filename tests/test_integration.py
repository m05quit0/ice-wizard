"""Интеграционные проверки ядра: монотонность, знак потока, пропуски, тождества.

Ядро — одно уравнение (1.8.C): переключение «рост/таяние» задаёт знак потока,
пропуски данных не подменяются нулём, а пресеты — предельные случаи того же
уравнения (``energy`` при ``R_total = 0`` совпадает с ``ajne``).
"""

from __future__ import annotations

from itertools import pairwise

import pytest
from icewizard.models import AjneModel, EnergyModel
from icewizard.models.ajne import surface_conductance_w_m2k
from icewizard.models.base import Forcing, IceState
from icewizard.state import integrate
from icewizard.units import SECONDS_PER_HOUR


def _hours(count: int, temp_c: float, wind_ms: float, cloud_fraction: float) -> list[Forcing]:
    return [
        Forcing(temp_c=temp_c, wind_ms=wind_ms, cloud_fraction=cloud_fraction)
        for _ in range(count)
    ]


def test_growth_is_monotonic_under_frost() -> None:
    """При постоянном морозе толщина льда растёт на каждом часу."""
    series = integrate(_hours(48, -15.0, 3.0, 0.5), model="energy")
    assert series.steps == 48
    assert series.coverage == pytest.approx(1.0)
    heights = [point.h_ice_m for point in series.points]
    assert all(later > earlier for earlier, later in pairwise(heights))
    assert all(point.growing for point in series.points)
    assert series.has_ice


def test_ajne_preset_never_grows_above_zero() -> None:
    """Пресет Åjne: при ``T_air ≥ 0`` роста нет вовсе."""
    series = integrate(_hours(24, 5.0, 10.0, 0.0), model="ajne")
    assert series.h_ice_m == pytest.approx(0.0)
    assert all(point.dh_ice_m == 0.0 for point in series.points)


def test_energy_grows_at_two_degrees_clear_sky() -> None:
    """Ядро: при +2 °C и ясном небе поток ещё направлен вверх — лёд растёт."""
    result = EnergyModel().step(IceState(), Forcing(temp_c=2.0, wind_ms=0.0, cloud_fraction=0.0),
                               SECONDS_PER_HOUR)
    assert result.q_w_m2 < 0.0
    assert result.dh_ice_m > 0.0


def test_flux_switches_sign_at_equilibrium_temperature() -> None:
    """Переключение «рост/таяние» — при ``T_air = q_rad(f)/h_air`` (поток = 0)."""
    h_air = surface_conductance_w_m2k(0.0)
    q_rad = 59.55405555555555
    temp_eq = q_rad / h_air
    result = EnergyModel().step(
        IceState(), Forcing(temp_c=temp_eq, wind_ms=0.0, cloud_fraction=0.0), SECONDS_PER_HOUR
    )
    assert result.q_w_m2 == pytest.approx(0.0, abs=1e-9)
    assert result.dh_ice_m == pytest.approx(0.0, abs=1e-15)


def test_melting_goes_through_the_same_chain() -> None:
    """Таяние — тот же поток при ``q > 0``: тёплый пасмурный час утоньшает лёд."""
    result = EnergyModel().step(
        IceState(h_ice_m=0.10), Forcing(temp_c=10.0, wind_ms=0.0, cloud_fraction=1.0),
        SECONDS_PER_HOUR,
    )
    assert result.q_w_m2 > 0.0
    assert result.dh_ice_m < 0.0
    assert not result.growing


def test_energy_matches_ajne_without_resistances() -> None:
    """Тождество (1.8.C): при ``R_total = 0`` и морозе ``energy`` = ``ajne``."""
    forcing = Forcing(temp_c=-10.0, wind_ms=5.0, cloud_fraction=0.0)
    energy_step = EnergyModel().step(IceState(), forcing, SECONDS_PER_HOUR)
    ajne_step = AjneModel().step(IceState(), forcing, SECONDS_PER_HOUR)
    assert energy_step.q_w_m2 == pytest.approx(ajne_step.q_w_m2, rel=1e-12)
    assert energy_step.dh_ice_m == pytest.approx(ajne_step.dh_ice_m, rel=1e-12)


def test_ice_and_snow_resistance_slows_growth() -> None:
    """Сопротивление толстого льда тормозит рост относительно пресета Åjne."""
    forcing = Forcing(temp_c=-10.0, wind_ms=5.0, cloud_fraction=0.0)
    thick = EnergyModel().step(IceState(h_ice_m=0.30), forcing, SECONDS_PER_HOUR)
    preset = AjneModel().step(IceState(h_ice_m=0.30), forcing, SECONDS_PER_HOUR)
    assert 0.0 < thick.dh_ice_m < preset.dh_ice_m


def test_gap_does_not_change_state() -> None:
    """Пропуск температуры не подменяется нулём и не меняет состояние (P7)."""
    forcing = [Forcing(temp_c=-10.0, wind_ms=3.0, cloud_fraction=0.5)]
    forcing.append(Forcing(temp_c=None, wind_ms=3.0, cloud_fraction=0.5))
    forcing.append(Forcing(temp_c=-10.0, wind_ms=3.0, cloud_fraction=0.5))
    series = integrate(forcing, model="energy")
    assert series.gap_count == 1
    assert series.coverage == pytest.approx(2.0 / 3.0)
    assert series.points[1].gap
    assert series.points[1].h_ice_m == pytest.approx(series.points[0].h_ice_m)


def test_melt_to_zero_leaves_open_water() -> None:
    """Лёд, полностью стаявший, дальше остаётся открытой водой."""
    series = integrate(
        _hours(24, 10.0, 0.0, 1.0), model="energy", init_state=IceState(h_ice_m=0.005)
    )
    assert series.h_ice_m == pytest.approx(0.0)
    assert not series.has_ice
    assert series.max_h_ice_m == pytest.approx(series.points[0].h_ice_m)
    assert series.max_h_ice_m < 0.005
