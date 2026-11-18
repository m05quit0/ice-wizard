"""Проверки старта сезона (1.8.B, FR-14, FR-18).

Модель остывания водного столба: глубина задаёт инерцию, лёд появляется, когда
``T_w`` достигла 0 °C при ``T_air < 0 °C``. Кроме неё — две «деревенские»
стратегии (``air_temp_negative``, ``fdd_threshold``). Пропуски температуры не
подменяются нулём (P7), и «ледостава не найдено» — валидный результат.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from icewizard.models.base import Forcing
from icewizard.onset import (
    OnsetParams,
    find_onset,
    water_column_heat_capacity_j_m2k,
    water_temperature_series,
)
from icewizard.state import integrate
from icewizard.units import C_P_W_J_KG_K, RHO_W_KG_M3

START = datetime(2024, 10, 15, 0, 0)


def _hours(count: int, temp_c: float | None) -> list[Forcing]:
    """Ряд часов с одной температурой (``None`` — пропуск измерения)."""
    return [Forcing(temp_c=temp_c) for _ in range(count)]


def _with_gaps(count: int, temp_c: float, gaps: int) -> list[Forcing]:
    """Ряд, в котором последние ``gaps`` часов — пропуски (P7)."""
    return _hours(count - gaps, temp_c) + _hours(gaps, None)


# --- Теплоёмкость столба: здесь работает глубина (FR-18) ----------------------


def test_heat_capacity_is_proportional_to_depth() -> None:
    """``C_w = ρ_w · c_p,w · depth_m``: 2 м воды — 8.372 МДж/(м²·К)."""
    assert water_column_heat_capacity_j_m2k(2.0) == pytest.approx(RHO_W_KG_M3 * C_P_W_J_KG_K * 2.0)
    assert water_column_heat_capacity_j_m2k(20.0) == pytest.approx(
        10.0 * water_column_heat_capacity_j_m2k(2.0)
    )
    with pytest.raises(ValueError):
        water_column_heat_capacity_j_m2k(0.0)


def test_deep_water_cools_slower() -> None:
    """Одна и та же погода: 2 м остывают за двое суток, 20 м — не успевают (FR-18)."""
    forcing = _hours(96, -10.0)
    shallow = find_onset(forcing, depth_m=2.0)
    deep = find_onset(forcing, depth_m=20.0)
    assert shallow.found
    assert shallow.index is not None and 40 <= shallow.index <= 70
    assert not deep.found
    assert deep.water_temp_c is not None and deep.water_temp_c > 2.0


def test_water_temperature_series_is_monotonic() -> None:
    """Ряд ``T_w`` не растёт при морозе и не опускается ниже нуля (1.8.B)."""
    forcing = _hours(120, -10.0)
    series = water_temperature_series(forcing, depth_m=2.0)
    assert len(series) == len(forcing)
    # Ряд — температура на конец часа, поэтому первый элемент уже ниже начальной (4 °C).
    assert 3.8 < series[0] < 4.0
    assert all(later <= earlier for earlier, later in zip(series, series[1:], strict=False))
    assert series[-1] == pytest.approx(0.0)


# --- Стратегия ``water_cooling`` (по умолчанию) -------------------------------


def test_water_cooling_finds_onset_and_date() -> None:
    """Ледостав: ``T_w`` дошла до нуля при морозе; ``onset_at`` — начало этого часа."""
    forcing = _hours(48, -5.0)
    result = find_onset(forcing, depth_m=0.5, series_start=START)
    assert result.found
    assert result.index is not None and 0 < result.index < 30
    assert result.onset_at == START + timedelta(hours=result.index)
    assert result.water_temp_c == pytest.approx(0.0)
    assert result.air_temp_c == pytest.approx(-5.0)
    assert result.water_temp_start_c == pytest.approx(4.0)
    series = water_temperature_series(forcing, depth_m=0.5)
    assert series[result.index - 1] > 0.0


def test_water_cooling_needs_frost_at_the_crossing() -> None:
    """Тёплая погода не даёт ледостава: ``T_w`` стремится к ``T_air > 0``, но не к нулю."""
    result = find_onset(_hours(72, 2.0), depth_m=0.5)
    assert not result.found
    assert result.water_temp_c is not None and result.water_temp_c > 0.0
    assert result.initial_state.h_ice_m == pytest.approx(0.0)


def test_gap_hour_does_not_cool_the_water() -> None:
    """Час без температуры не охлаждает воду и виден в ``gap_count`` (P7)."""
    forcing = _with_gaps(24, -10.0, 1)
    series = water_temperature_series(forcing, depth_m=2.0)
    assert series[23] == pytest.approx(series[22])
    result = find_onset(forcing, depth_m=2.0)
    assert result.gap_count == 1


def test_all_gaps_means_no_onset() -> None:
    """Ряд без температуры вовсе: ледостава не найдено, а не ошибка расчёта."""
    result = find_onset(_hours(24, None), depth_m=2.0)
    assert not result.found
    assert result.gap_count == 24
    with pytest.raises(ValueError):
        find_onset(_hours(24, -10.0), depth_m=0.0)


# --- Стратегия ``air_temp_negative``: без глубины, по суточной средней --------


def test_air_temp_negative_fires_on_first_cold_day() -> None:
    """Первый суточный блок со средней ниже порога задаёт час ледостава (1.8.B)."""
    forcing = _hours(24, 1.0) + _hours(24, -3.0)
    result = find_onset(forcing, depth_m=20.0, params=OnsetParams(strategy="air_temp_negative"))
    assert result.index == 24
    assert result.air_temp_c == pytest.approx(-3.0)
    assert not find_onset(
        _hours(24, 1.0), depth_m=20.0, params=OnsetParams(strategy="air_temp_negative")
    ).found


def test_air_temp_negative_threshold() -> None:
    """Порог ``air_temp_threshold_c``: день со средней −0.5 °C порог −1 °C не проходит."""
    forcing = _hours(24, -0.5) + _hours(24, -3.0)
    result = find_onset(
        forcing,
        depth_m=20.0,
        params=OnsetParams(strategy="air_temp_negative", air_temp_threshold_c=-1.0),
    )
    assert result.index == 24


def test_air_temp_negative_skips_day_without_coverage() -> None:
    """Сутки, где данные есть меньше чем в половине часов, не считаются (P7)."""
    forcing = _with_gaps(24, 5.0, 13) + _hours(24, -3.0)
    result = find_onset(forcing, depth_m=20.0, params=OnsetParams(strategy="air_temp_negative"))
    assert result.index == 24
    assert result.gap_count == 13


# --- Стратегия ``fdd_threshold``: накопление FDD ------------------------------


def test_fdd_threshold_accumulates_frost_only() -> None:
    """Порог 5 К·сут при −10 °C набирается за 12 часов; тепло в FDD не входит."""
    result = find_onset(
        _hours(24, -10.0),
        depth_m=20.0,
        params=OnsetParams(strategy="fdd_threshold", fdd_threshold_k_day=5.0),
    )
    assert result.index == 11
    assert result.fdd_k_day == pytest.approx(5.0)
    warm = find_onset(
        _hours(24, 5.0), depth_m=20.0, params=OnsetParams(strategy="fdd_threshold")
    )
    assert not warm.found
    assert warm.fdd_k_day == pytest.approx(0.0)


def test_unknown_strategy_is_rejected() -> None:
    """Опечатка в стратегии — ошибка с перечнем допустимых (не молчаливый ноль)."""
    with pytest.raises(ValueError):
        find_onset(_hours(24, -10.0), depth_m=2.0, params=OnsetParams(strategy="ice_magic"))


def test_initial_state_is_zero_ice() -> None:
    """``initial_state: auto`` начинает лёд с нуля (1.8.A п.4)."""
    result = find_onset(_hours(48, -5.0), depth_m=0.5, series_start=START)
    assert result.initial_state.h_ice_m == pytest.approx(0.0)
    assert result.initial_state.m_snow_kg_m2 == pytest.approx(0.0)


# --- Сквозной сценарий: 1.8.B → 1.8.C ----------------------------------------


def test_season_flow_cooling_then_ice_growth() -> None:
    """Вода остывает (1.8.B), затем лёд растёт с нуля той же погоды (1.8.C)."""
    forcing = _hours(72, -5.0)
    onset = find_onset(forcing, depth_m=0.5, series_start=START)
    assert onset.found
    assert onset.index is not None
    series = integrate(forcing[onset.index :], model="energy", init_state=onset.initial_state)
    assert series.onset_index == 0
    assert series.h_ice_m > 0.0
    assert series.coverage == pytest.approx(1.0)
