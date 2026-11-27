"""Проверки старта сезона (1.8.B, FR-14, FR-18).

Модель остывания водного столба: глубина задаёт инерцию, лёд появляется, когда
``T_w`` достигла 0 °C при ``T_air < 0 °C``. Кроме неё — две «деревенские»
стратегии (``air_temp_negative``, ``fdd_threshold``). Пропуски температуры не
подменяются нулём (P7), и «ледостава не найдено» — валидный результат.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from icewizard.models.base import Forcing, IceState
from icewizard.onset import (
    OnsetParams,
    WaterColumn,
    find_onset,
    water_column_heat_capacity_j_m2k,
    water_melt_flux_kg_m2_s,
    water_temp_step_c,
    water_temperature_series,
)
from icewizard.snow import SnowParams
from icewizard.state import integrate
from icewizard.units import (
    C_P_W_J_KG_K,
    L_FUSION_J_KG,
    RHO_W_KG_M3,
    SECONDS_PER_HOUR,
)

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


# --- Столб в расчёте: снег в воде и снегопад на тонком льду (1.8.B, 1.8.E п.9) -


def _snowy(count: int, temp_c: float, snowfall_kg_m2: float) -> list[Forcing]:
    """Ряд часов со снегопадом: температура и водный эквивалент твёрдых осадков (FR-20)."""
    return [Forcing(temp_c=temp_c, snowfall_kg_m2=snowfall_kg_m2) for _ in range(count)]


def test_snow_melt_flux_needs_warm_water() -> None:
    """Поток плавления снега — ``h_bulk·T_w/L``: у нуля и ниже вода снег не ест (1.8.B)."""
    bulk = OnsetParams().bulk_coefficient_w_m2k
    assert water_melt_flux_kg_m2_s(0.0) == pytest.approx(0.0)
    assert water_melt_flux_kg_m2_s(-3.0) == pytest.approx(0.0)
    warm = water_melt_flux_kg_m2_s(4.0)
    assert warm == pytest.approx(bulk * 4.0 / L_FUSION_J_KG)
    assert water_melt_flux_kg_m2_s(2.0) == pytest.approx(warm / 2.0)
    # За час вода при 4 °C съедает 0.65 кг/м² — снежок, а не сугроб: ливень её переупрямит.
    assert warm * SECONDS_PER_HOUR == pytest.approx(0.6467, abs=5e-4)


def test_heat_given_to_snow_cools_the_water() -> None:
    """Теплота, отданная снегу, охлаждает столб как мороз: ``ΔT = sink/C_w`` (1.8.B)."""
    calm = OnsetParams(bulk_coefficient_w_m2k=0.0)  # воздух не участвует: виден только снег
    water = WaterColumn(depth_m=2.0, params=calm, temp_start_c=4.0)
    assert water.step(4.0, 4.0, SECONDS_PER_HOUR) == pytest.approx(4.0)
    heat = water.heat_capacity_j_m2k  # ровно градус теплоты двухметрового столба
    assert water.step(4.0, 4.0, SECONDS_PER_HOUR, sink_j_m2=heat) == pytest.approx(3.0)
    # Ниже нуля вода не опускается: у нуля теплоту отдаёт кристаллизация (1.8.B).
    assert water.step(0.5, 0.5, SECONDS_PER_HOUR, sink_j_m2=5.0 * heat) == pytest.approx(0.0)
    # Тот же шаг без столба — та же температура: ``WaterColumn.step`` только подставляет своё.
    assert water_temp_step_c(
        4.0, 4.0, depth_m=2.0, params=calm, sink_j_m2=heat
    ) == pytest.approx(3.0)


def test_snow_melt_per_step_is_capped_by_water_heat() -> None:
    """Больше, чем у воды есть теплоты, шаг снег не съест: ``C_w·T_w/L`` (1.8.B)."""
    puddle = WaterColumn(depth_m=0.01, temp_start_c=1.0)  # сантиметр воды: теплоты мало
    cap = puddle.heat_capacity_j_m2k * 1.0 / L_FUSION_J_KG
    assert cap < water_melt_flux_kg_m2_s(1.0) * SECONDS_PER_HOUR  # запас меньше потока
    assert puddle.melt_kg_m2(1.0, SECONDS_PER_HOUR) == pytest.approx(cap)
    # Дольше шага запас не растёт: вода отдала своё — дальше берётся теплота кристаллизации.
    assert puddle.melt_kg_m2(1.0, 100 * SECONDS_PER_HOUR) == pytest.approx(cap)
    # И вполовину холоднее — вполовину меньше: у воды нет ни запаса, ни потока сверх него.
    assert puddle.melt_kg_m2(0.5, SECONDS_PER_HOUR) == pytest.approx(0.5 * cap)
    # Глубокая вода ограничена не запасом, а потоком через поверхность: 2 м, 4 °C.
    deep = WaterColumn(depth_m=2.0, temp_start_c=4.0)
    assert deep.melt_kg_m2(4.0, SECONDS_PER_HOUR) == pytest.approx(
        water_melt_flux_kg_m2_s(4.0) * SECONDS_PER_HOUR
    )


def test_water_column_start_temp_falls_back_to_params() -> None:
    """Без своей температуры столб начинает с ``onset.water_temp_start_c`` (1.8.B)."""
    assert WaterColumn(depth_m=2.0).start_temp_c == pytest.approx(OnsetParams().water_temp_start_c)
    assert WaterColumn(depth_m=2.0, temp_start_c=1.5).start_temp_c == pytest.approx(1.5)
    assert WaterColumn(depth_m=2.0).heat_capacity_j_m2k == pytest.approx(
        water_column_heat_capacity_j_m2k(2.0)
    )


def test_snow_melts_in_warm_water() -> None:
    """Снегопад над тёплой водой сходит в неё, а не ложится слоем (1.8.B, ICE-103)."""
    forcing = _snowy(3, 1.0, 0.5)
    warm = integrate(
        forcing,
        model="energy",
        snow=SnowParams(),
        water=WaterColumn(depth_m=0.5, temp_start_c=4.0),
    )
    dry = integrate(forcing, model="energy", snow=SnowParams())
    # Вода съела весь снегопад: слоя нет, льда нет, а теплота плавления видна в T_w.
    assert warm.m_snow_kg_m2 == pytest.approx(0.0)
    assert warm.h_ice_m == pytest.approx(0.0)
    assert warm.snow_melted_in_water_kg_m2 == pytest.approx(1.5)
    assert warm.water_temp_c is not None and warm.water_temp_c < 4.0
    # Без столба (``onset`` не задан) снег над водой ложится снежурой — прежнее поведение:
    # часть его съедает и воздух (+1 °C), но слой стоит.
    assert dry.m_snow_kg_m2 > 1.0
    assert dry.water_temp_c is None


def test_snowstorm_sinks_thin_ice() -> None:
    """Сильный снегопад топит тонкий лёд: сутки выходят «льда нет, снежура в воде» (1.8.E п.9).

    6 кг/м² снега в час кладут на 3 см льда 6 кг/м² — тот держит лишь ``83·h`` = 2.5 кг/м²,
    — снегопад перебирает порог ``storm_fresh_kg_m2``, а вода внизу ещё теплее нуля
    (столб 1.8.B). Лёд не переживает затопления: он уходит в ноль, и, пока снегопад идёт,
    новый не нарастает — вода ест его тут же. Снежура остаётся в воде, и вода её
    подъедает с поверхности.
    """
    forcing = _snowy(24, -8.0, 6.0)
    storm = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.03),
        snow=SnowParams(),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),
    )
    assert storm.smothered_hours == 1
    assert storm.h_ice_m == pytest.approx(0.0)
    assert storm.points[0].ice_smothered_m == pytest.approx(0.03)
    assert storm.points[0].dh_ice_m == pytest.approx(-0.03)
    assert storm.m_snow_kg_m2 > 100.0  # снегопад остался в воде слоем, а не ушёл со льдом
    assert storm.points[-1].slush is True
    assert storm.snow_melted_in_water_kg_m2 > 0.0  # вода ест снежуру с поверхности
    assert storm.water_temp_c is not None and storm.water_temp_c < 4.0


def test_snowstorm_leaves_thick_ice() -> None:
    """Тот же снегопад толстому льду не страшен: затопление он переживает (1.8.E п.9)."""
    forcing = _snowy(24, -8.0, 6.0)
    thick = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.12),
        snow=SnowParams(),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),
    )
    assert thick.smothered_hours == 0
    assert thick.h_ice_m > 0.12


def test_light_snowfall_does_not_count_as_a_storm() -> None:
    """Порог ``storm_fresh_kg_m2`` отделяет снегопад от обычного снега (1.8.E п.9).

    Тот же снег и тот же тонкий лёд, но порог поднят выше выпавшего за окно: затопление
    есть, снегопада — нет, и лёд живёт.
    """
    forcing = _snowy(24, -8.0, 6.0)
    mild = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.03),
        snow=SnowParams(storm_fresh_kg_m2=200.0),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),
    )
    assert mild.smothered_hours == 0
    assert mild.h_ice_m > 0.0


def test_cold_water_does_not_smother_the_ice() -> None:
    """На морозе вода над утонувшим льдом мёрзнет: лёд остаётся (1.8.E п.9, P7).

    Тот же снегопад и тот же тонкий лёд, но столба нет: воды теплее нуля под слоем не
    известно, и лёд не снимаем — условие про воду не выполнено, а домысливать его нечем.
    """
    forcing = _snowy(24, -8.0, 6.0)
    cold = integrate(
        forcing, model="energy", init_state=IceState(h_ice_m=0.03), snow=SnowParams()
    )
    assert cold.smothered_hours == 0
    assert cold.h_ice_m > 0.0
    assert cold.m_snow_kg_m2 > 100.0  # слой на льду, а не сходит: снежура стоит и пухнет


def test_snowstorm_then_frost_makes_ice_of_the_slush() -> None:
    """Кончился снегопад и остыла вода — снежура мёрзнет, и лёд возвращается (1.8.E п.9).

    Затопление — не приговор: оно длится, пока идёт снегопад и вода теплее нуля. Дальше
    мороз берётся за воду пор, и толщина растёт заново — из снежуры, а не из ничего.
    """
    forcing = _snowy(24, -8.0, 6.0) + _hours(72, -12.0)
    series = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.03),
        snow=SnowParams(),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),
    )
    assert series.smothered_hours == 1
    assert series.water_temp_c == pytest.approx(0.0)
    assert series.h_ice_m > 0.0
    assert series.m_snow_kg_m2 < series.points[23].m_snow_kg_m2  # слой пошёл в лёд
