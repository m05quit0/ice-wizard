"""Проверки старта сезона (1.8.B, FR-14, FR-18).

Модель остывания водного столба: глубина задаёт инерцию, лёд появляется, когда
``T_w`` достигла 0 °C при ``T_air < 0 °C``. Кроме неё — две «деревенские»
стратегии (``air_temp_negative``, ``fdd_threshold``). Пропуски температуры не
подменяются нулём (P7), и «ледостава не найдено» — валидный результат.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from icewizard.models import PRESET_MODELS
from icewizard.models.base import Forcing, IceState
from icewizard.onset import (
    OnsetParams,
    WaterColumn,
    active_heat_capacity_j_m2k,
    active_layer_depth_m,
    find_onset,
    water_column_heat_capacity_j_m2k,
    water_melt_flux_kg_m2_s,
    water_temp_step_c,
    water_temperature_series,
)
from icewizard.snow import SnowParams
from icewizard.state import StateSeed, integrate
from icewizard.units import (
    C_P_W_J_KG_K,
    L_FUSION_J_KG,
    RHO_ICE_KG_M3,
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


def test_active_layer_depth_shrinks_to_the_mixed_layer() -> None:
    """Активный слой: вся глубина у четырёх градусов, слой перемешивания у нуля (1.8.B, ICE-125)."""
    params = OnsetParams(mixed_layer_depth_m=1.5)
    # У четырёх градусов вода самая плотная — мешается вся глубина.
    assert active_layer_depth_m(4.0, depth_m=8.0, params=params) == pytest.approx(8.0)
    assert active_layer_depth_m(9.0, depth_m=8.0, params=params) == pytest.approx(8.0)
    # Вполовину холоднее — вдвое меньше столба участвует в теплообмене.
    assert active_layer_depth_m(2.0, depth_m=8.0, params=params) == pytest.approx(1.5 + 6.5 / 2)
    # У нуля остаётся один слой перемешивания, ниже нуля он не сужается.
    assert active_layer_depth_m(0.0, depth_m=8.0, params=params) == pytest.approx(1.5)
    assert active_layer_depth_m(-3.0, depth_m=8.0, params=params) == pytest.approx(1.5)
    # Мелкий водоём остывает всей глубиной: мешаться там не с чем (слой глубже дна).
    assert active_layer_depth_m(0.0, depth_m=0.5, params=params) == pytest.approx(0.5)
    assert active_heat_capacity_j_m2k(0.0, depth_m=8.0, params=params) == pytest.approx(
        water_column_heat_capacity_j_m2k(1.5)
    )


def test_last_degrees_cool_faster_than_the_first() -> None:
    """Тот же мороз отнимает у нуля больше, чем у четырёх: остывает активный слой (ICE-125).

    Теплота часа уходит в воздух с поверхности, а остывает ею тот слой, который с ней
    перемешан. Пока вода тепла, это вся глубина — и водоём держит теплоту; у нуля
    остаётся слой перемешивания, и падение температуры на градус выходит в разы больше.
    """
    params = OnsetParams(mixed_layer_depth_m=1.5)
    warm = 3.5 - water_temp_step_c(3.5, -1.5, depth_m=8.0, params=params)  # разница 5 K
    cold = 0.5 - water_temp_step_c(0.5, -4.5, depth_m=8.0, params=params)  # та же разница
    assert cold > warm
    assert cold / warm == pytest.approx(
        active_heat_capacity_j_m2k(3.5, depth_m=8.0, params=params)
        / active_heat_capacity_j_m2k(0.5, depth_m=8.0, params=params)
    )


def test_onset_comes_by_weather_and_depth_still_counts() -> None:
    """Одна погода: 8 м остывает позже 2 м, но разница — сутки, а не недели (1.8.B, ICE-125)."""
    forcing = _hours(24 * 30, -5.0)
    shallow = find_onset(forcing, depth_m=2.0, series_start=START)
    deep = find_onset(forcing, depth_m=8.0, series_start=START)
    assert shallow.found and deep.found
    assert shallow.index is not None and deep.index is not None
    assert shallow.index < deep.index  # глубокая вода остывает дольше
    assert deep.index - shallow.index < 24 * 5  # но последние градусы отдаёт слой, а не глубина


def test_deep_water_cools_slower() -> None:
    """Одна и та же погода: 2 м остывают за сутки, 20 м — не успевают (FR-18, ICE-125)."""
    forcing = _hours(96, -10.0)
    shallow = find_onset(forcing, depth_m=2.0)
    deep = find_onset(forcing, depth_m=20.0)
    assert shallow.found
    assert shallow.index is not None and 20 <= shallow.index <= 40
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
    # За час вода при 4 °C съедает 1.08 кг/м² — снежок, а не сугроб: ливень её переупрямит.
    assert warm * SECONDS_PER_HOUR == pytest.approx(1.0778, abs=5e-4)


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


def test_water_melts_ice_from_below() -> None:
    """Теплота воды ест лёд снизу: та же масса, что у снега, но в толщине льда (1.8.D)."""
    puddle = WaterColumn(depth_m=0.01, temp_start_c=1.0)  # сантиметр воды: теплоты мало
    cap_kg_m2 = puddle.heat_capacity_j_m2k * 1.0 / L_FUSION_J_KG
    assert puddle.ice_melt_m(1.0, SECONDS_PER_HOUR) == pytest.approx(cap_kg_m2 / RHO_ICE_KG_M3)
    # Теплота плавления одна: лёд и снег берут из воды ровно одно и то же, а толщина
    # отличается плотностью — лёд плотнее, и той же массы на него уходит меньше.
    assert puddle.ice_melt_m(1.0, SECONDS_PER_HOUR) == pytest.approx(
        puddle.melt_kg_m2(1.0, SECONDS_PER_HOUR) / RHO_ICE_KG_M3
    )
    # У нуля и ниже вода теплотою не делится: лёд не тает.
    assert puddle.ice_melt_m(0.0, SECONDS_PER_HOUR) == pytest.approx(0.0)
    assert puddle.ice_melt_m(-3.0, SECONDS_PER_HOUR) == pytest.approx(0.0)
    # Глубокая вода ограничена потоком h_bulk·T_w/L, а не запасом: 2 м, 4 °C — 1.2 мм/ч.
    deep = WaterColumn(depth_m=2.0, temp_start_c=4.0)
    assert deep.ice_melt_m(4.0, SECONDS_PER_HOUR) == pytest.approx(
        water_melt_flux_kg_m2_s(4.0) * SECONDS_PER_HOUR / RHO_ICE_KG_M3
    )
    assert deep.ice_melt_m(4.0, SECONDS_PER_HOUR) == pytest.approx(1.1754e-3, abs=1e-5)


def test_water_warming_switch_stops_the_melt() -> None:
    """``onset.water_warming: false``: вода теплотою со льдом не делится (1.8.B, ICE-112)."""
    quiet = WaterColumn(
        depth_m=0.01, params=OnsetParams(water_warming=False), temp_start_c=1.0
    )
    assert quiet.ice_melt_m(1.0, SECONDS_PER_HOUR) == pytest.approx(0.0)
    # Снег она при этом ест по-прежнему: это другая ветвь той же теплоты (1.8.B).
    assert quiet.melt_kg_m2(1.0, SECONDS_PER_HOUR) > 0.0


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
    подъедает с поверхности. К концу суток вода остывает до нуля, и снежура мёрзнет
    первым морозом: к последнему часу льда снова чуть-чуть (меньше миллиметра), но
    затопление и сутки «льда нет» этим не отменяются.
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
    assert storm.h_ice_m < 0.001  # обнулён и почти не вернулся: снежура только-только домёрзла
    assert storm.points[0].ice_smothered_m == pytest.approx(0.03)
    assert storm.points[0].dh_ice_m == pytest.approx(-0.03)
    assert storm.m_snow_kg_m2 > 100.0  # снегопад остался в воде слоем, а не ушёл со льдом
    assert storm.points[-1].slush is True
    assert storm.snow_melted_in_water_kg_m2 > 0.0  # вода ест снежуру с поверхности
    assert storm.water_temp_c is not None and storm.water_temp_c < 4.0


def test_snowstorm_leaves_thick_ice() -> None:
    """Тот же снегопад толстому льду не страшен: затопление он переживает (1.8.E п.9).

    Лёд толще порога затопления, и вода над ним не стоит: под снежурой он не тонет.
    Под метровым снегом лёд почти не растёт (снег изолирует, п.4), а вода теплее нуля
    ест его снизу (1.8.B, 1.8.D): за сутки отнимает сантиметр с небольшим — лёд на
    месте, но тоньше, чем был. С ``water_warming: false`` вода теплотою не делится, и
    тот же лёд в тех же данных нарастает.
    """
    forcing = _snowy(24, -8.0, 6.0)
    thick = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.12),
        snow=SnowParams(),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),
    )
    assert thick.smothered_hours == 0
    assert thick.h_ice_m > 0.0  # затопление лёд пережил
    assert thick.h_ice_m < 0.12  # но вода под ним съела его снизу (1.8.D)
    assert thick.ice_melted_in_water_m > 0.0
    assert thick.points[0].ice_melted_in_water_m > 0.0  # таяние снизу видно по часам (P7)
    quiet = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.12),
        snow=SnowParams(),
        water=WaterColumn(
            depth_m=2.0, params=OnsetParams(water_warming=False), temp_start_c=4.0
        ),
    )
    assert quiet.ice_melted_in_water_m == 0.0
    assert quiet.h_ice_m > 0.12  # со выключенной ветвью лёд нарастает, как до ICE-112
    # Таяние снизу — поток другой поверхности: он не входит в поток через верхнюю (1.8.C).
    assert thick.points[0].q_w_m2 == pytest.approx(quiet.points[0].q_w_m2)


def test_ice_does_not_grow_while_the_water_is_warm() -> None:
    """Пока ``T_w`` теплее нуля, лёд не встаёт: морозить энергии часа нечего (1.8.B, ICE-112).

    Мороз стоит с первого часа, а лёд в ряду пускается только тогда, когда вода отдала
    всю свою теплоту (у нуля). До этого часа нули — рост по одному морозу, без спроса у
    воды, и был тем дефектом, из-за которого лёд нарастал задолго до ледостава.
    """
    depth_m = 0.2  # мелкая вода: остывает за считаные часы
    forcing = _hours(24, -12.0)
    series = integrate(
        forcing,
        model="energy",
        snow=SnowParams(),
        water=WaterColumn(depth_m=depth_m, temp_start_c=4.0),
    )
    first = next(point for point in series.points if point.h_ice_m > 0.0)
    assert first.index > 0  # сразу лёд не пошёл: вода ещё хранит теплоту
    assert all(point.h_ice_m == pytest.approx(0.0) for point in series.points[: first.index])
    # Час перед ним — тот, в котором вода дошла до нуля: с него мороз и берётся за лёд.
    assert series.points[first.index - 1].water_temp_c == pytest.approx(0.0)
    assert series.ice_melted_in_water_m == pytest.approx(0.0)  # лёд ещё не встал — есть нечего
    # Без столба (``water=None``) вода не ведётся: лёд растёт по морозу с первого часа.
    bare = integrate(forcing, model="energy", snow=SnowParams())
    assert bare.points[0].h_ice_m > 0.0


def test_measurement_returns_the_water_column_to_zero() -> None:
    """Замер вернул лёд на воду — вода под ним у нуля, а не 4 °C (1.8.A, 1.8.B, ICE-112).

    Столб ведёт ряд остывания воды **без** льда: у глубокого водоёма он теплее нуля
    ещё недели после ледостава, и без возврата к нулю вода ела бы измеренный лёд
    снизу (1.8.D). Замер важнее расчёта (1.6), поэтому с его часа столб у нуля — и
    лёд не тает, а идёт своим ходом.
    """
    forcing = _hours(6, -10.0)
    series = integrate(
        forcing,
        model="energy",
        snow=SnowParams(),
        water=WaterColumn(depth_m=8.0, temp_start_c=4.0),  # глубокая вода за шесть часов не остынет
        seeds=(StateSeed(index=1, h_ice_m=0.06),),
    )
    assert series.points[0].h_ice_m == pytest.approx(0.0)  # до замера лёд не встал: вода тепла
    assert series.points[1].water_temp_c == pytest.approx(0.0)
    assert series.points[1].ice_melted_in_water_m == pytest.approx(0.0)
    assert series.ice_melted_in_water_m == pytest.approx(0.0)  # снизу за ряд не съедено ничего
    assert series.points[1].h_ice_m > 0.06  # час замера уже морозит лёд
    assert series.end_state.h_ice_m > series.points[1].h_ice_m


def test_air_above_zero_does_not_warm_the_water_under_the_ice() -> None:
    """Оттепель на воздухе не греет воду под стоящим льдом (1.8.B, ICE-139).

    Лёд стоит между водой и воздухом: до воды воздух не доходит, и поверхность, которой
    она отдаёт теплоту, не теплее нуля. Поэтому столб подо льдом считает по ``min(T_air,
    0)``: оттепель его не греет, а мороз остужает ровно как прежде. По открытой воде
    (``WaterColumn.step``) та же оттепель воду греет — там между ними ничего не стоит.
    """
    under_ice = WaterColumn(depth_m=2.0)
    open_water = WaterColumn(depth_m=2.0)
    assert under_ice.step_under_ice(0.0, 3.0) == pytest.approx(0.0)  # +3 °C, а вода у нуля
    assert open_water.step(0.0, 3.0) > 0.0  # по открытой воде теплота берётся
    # Мороз лёд не задерживает: подо льдом он остужает столб так же, как по воде.
    assert under_ice.step_under_ice(0.5, -10.0) == pytest.approx(open_water.step(0.5, -10.0))
    # Отданная льду теплота вычитается и подо льдом: столб остывает и от неё.
    assert under_ice.step_under_ice(0.4, 2.0, sink_j_m2=1.0e6) < 0.4


def test_thaw_does_not_drown_the_ice_with_heat_the_water_never_got() -> None:
    """Стоящий лёд оттепель не топит: теплоты, которой его съесть, у воды нет (1.8.E п.9).

    Снегопад идёт (5.5 кг/м² за сутки — выше ``storm_fresh_kg_m2``), лёд тоньше
    ``smother_ice_m``, слой лёд утопил — три условия затопления выполнены. Четвёртого
    нет: вода под стоящим льдом у нуля, и взяться теплоте у неё неоткуда (ICE-139) —
    воздух до неё не доходит. Раньше столб грелся воздухом оттепели, и одной своей
    теплоты ему хватало, чтобы съесть лёд целиком: сутки выходили «льда нет, снежура в
    воде» при +0.5 °C у воздуха, чего и в природе не бывает (лёд не толще сантиметров
    не растворяется от оттепели за час). Со льдом на месте слой остаётся на нём:
    снежура на льду, а не в воде.
    """
    forcing = [Forcing(temp_c=0.5, snowfall_kg_m2=5.5 / 24) for _ in range(24)]
    with_ice = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.045),
        snow=SnowParams(),
        water=WaterColumn(depth_m=5.0, temp_start_c=0.0),
    )
    assert with_ice.smothered_hours == 0
    assert with_ice.h_ice_m > 0.0  # лёд на месте
    assert with_ice.points[-1].slush is True  # слой пропитан — снежура
    assert with_ice.water_temp_c == pytest.approx(0.0)  # воды оттепель не коснулась
    # Толстому льду то же самое и до ICE-139 не грозило: он выше порога затопления.
    thicker = integrate(
        forcing,
        model="energy",
        init_state=IceState(h_ice_m=0.12),
        snow=SnowParams(),
        water=WaterColumn(depth_m=5.0, temp_start_c=0.0),
    )
    assert thicker.smothered_hours == 0
    assert thicker.h_ice_m > 0.0


def test_water_warming_switch_opens_the_growth_gate() -> None:
    """``onset.water_warming: false``: лёд слушается одного мороза, вода его не держит (ICE-112).

    Опция выключает обе ветви столба в льде разом — и запрет роста, и таяние снизу,
    — а воде оставляет снег (1.8.B, ICE-103). Со включённой опцией тот же мороз и та
    же вода дают нули: пока ``T_w`` теплее нуля, морозить нечего.
    """
    forcing = _hours(6, -12.0)
    gated = integrate(
        forcing,
        model="energy",
        snow=SnowParams(),
        water=WaterColumn(depth_m=2.0, temp_start_c=4.0),  # вода за шесть часов до нуля не дойдёт
    )
    free = integrate(
        forcing,
        model="energy",
        snow=SnowParams(),
        water=WaterColumn(
            depth_m=2.0,
            params=OnsetParams(water_warming=False),
            temp_start_c=4.0,
        ),
    )
    assert gated.h_ice_m == pytest.approx(0.0)  # ворота закрыты: морозить нечего
    assert free.points[0].h_ice_m > 0.0  # выключено — лёд идёт по морозу, как до ICE-112
    assert free.ice_melted_in_water_m == pytest.approx(0.0)  # и теплотою лёд не ест
    assert free.water_temp_c is not None and free.water_temp_c > 0.0  # вода при этом тёплая


def test_presets_do_not_follow_the_water() -> None:
    """Один мороз и одна тёплая вода: ядро стоит, пресеты растут (1.8.B, ICE-123).

    Водный столб знает только энергетическое ядро: у него рост — поток через
    поверхность, и при ``T_w > 0`` морозить нечего (ворота 1.8.B). Пресеты —
    табличные формулы роста по температуре воздуха (1.8.C): столба в них нет, и
    лёд идёт по одному морозу. Ради этого коридор отчёта и считается (ICE-50):
    с гейтом он показывал бы ноли вместо разброса моделей.
    """
    forcing = _hours(6, -12.0)
    # Двухметровая вода за шесть часов до нуля не дойдёт: гейт ядру её не откроет.
    column = WaterColumn(depth_m=2.0, temp_start_c=4.0)
    gated = integrate(forcing, model="energy", snow=SnowParams(), water=column)
    assert gated.h_ice_m == pytest.approx(0.0)
    assert gated.water_temp_c is not None and gated.water_temp_c > 0.0
    for name in PRESET_MODELS:
        free = integrate(forcing, model=name, snow=SnowParams(), water=column)
        assert free.points[0].h_ice_m > 0.0  # пресет воду не спрашивает: растёт по морозу
        assert free.ice_melted_in_water_m == pytest.approx(0.0)  # и теплотою лёд не ест
        # Столб у пресета живёт: его остужает тот же воздух, и температура та же —
        # разнится только лёд, а не вода (тепла воде лёд пресета не отдаёт).
        assert free.water_temp_c == pytest.approx(gated.water_temp_c)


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
