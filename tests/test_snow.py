"""Проверки модели снега на льду (1.8.E, FR-19…FR-23).

Снег ведётся **массой** слоя: толщина производна (``h = m/ρ``), уплотнение массу
сохраняет, теплоизоляция идёт в цепь модели, а таяние съедает сначала снег.
Эталоны A-4: 1 кг/м² свежего снега при 100 кг/м³ → 0.01 м; 5 см снега при
ρ ≈ 300 дают R ≈ 0.25 м²·К/Вт — столько же, сколько 0.56 м льда (1.8.E п.4).
"""

from __future__ import annotations

import math
from itertools import pairwise
from typing import Any

import pytest
from icewizard.models import PrecipType
from icewizard.models.base import Forcing, IceState
from icewizard.snow import (
    DEFAULT_DENSITY_MAX_KG_M3,
    DEFAULT_DENSITY_NEW_KG_M3,
    DEFAULT_OBSERVED_DENSITY_KG_M3,
    SnowColumn,
    SnowCover,
    SnowParams,
)
from icewizard.state import StateSeed, integrate
from icewizard.units import SECONDS_PER_HOUR

HOUR = SECONDS_PER_HOUR
TAU_S = 120.0 * HOUR
ICE_10CM = IceState(h_ice_m=0.10)


def _hour(
    temp_c: float | None,
    *,
    snowfall: float | None = None,
    precip: float | None = None,
    precip_type: PrecipType | None = None,
    snow_depth: float | None = None,
    wind_ms: float = 4.0,
    cloud_fraction: float = 0.5,
) -> Forcing:
    """Час погоды: по умолчанию 4 м/с и половина неба (те же условия, что в 1.8.D/1.8.E)."""
    return Forcing(
        temp_c=temp_c,
        wind_ms=wind_ms,
        cloud_fraction=cloud_fraction,
        snowfall_kg_m2=snowfall,
        precip_kg_m2=precip,
        precip_type=precip_type,
        snow_depth_m=snow_depth,
    )


def _hours(count: int, temp_c: float, **kwargs: Any) -> list[Forcing]:
    return [_hour(temp_c, **kwargs) for _ in range(count)]


# --- Масса, толщина и уплотнение (FR-19, FR-22, A-4) --------------------------


def test_fresh_snow_thickness_from_mass() -> None:
    """1 кг/м² свежего снега при 100 кг/м³ — это 0.01 м (A-4)."""
    cover = SnowCover()
    assert cover.density_kg_m3(0.0) == pytest.approx(DEFAULT_DENSITY_NEW_KG_M3)
    assert cover.h_snow_m(SnowColumn(m_snow_kg_m2=1.0)) == pytest.approx(0.01)
    assert cover.h_snow_m(SnowColumn()) == pytest.approx(0.0)


def test_compaction_preserves_mass_and_thins_layer() -> None:
    """После выдержки τ плотность и толщина меняются по 1.8.E, масса сохраняется (A-4)."""
    cover = SnowCover()
    aged = SnowColumn(m_snow_kg_m2=1.0, age_s=TAU_S)
    expected_density = DEFAULT_DENSITY_NEW_KG_M3 + (
        DEFAULT_DENSITY_MAX_KG_M3 - DEFAULT_DENSITY_NEW_KG_M3
    ) * (1.0 - math.exp(-1.0))
    assert cover.density_kg_m3(TAU_S) == pytest.approx(expected_density)
    assert cover.h_snow_m(aged) == pytest.approx(1.0 / expected_density)
    assert cover.h_snow_m(aged) < cover.h_snow_m(SnowColumn(m_snow_kg_m2=1.0))
    assert cover.density_kg_m3(TAU_S) < DEFAULT_DENSITY_MAX_KG_M3


def test_compaction_over_hours_keeps_mass() -> None:
    """Слой без осадков и без таяния: масса как была, а толщина падает (FR-22)."""
    series = integrate(
        _hours(48, -10.0, snowfall=0.0),
        model="energy",
        init_state=IceState(h_ice_m=0.10, m_snow_kg_m2=1.0),
        snow=SnowParams(),
    )
    assert series.m_snow_kg_m2 == pytest.approx(1.0)
    assert series.h_snow_m < 0.01
    assert series.h_snow_m == pytest.approx(1.0 / SnowCover().density_kg_m3(48.0 * HOUR))


def test_five_centimetres_of_snow_equal_half_metre_of_ice() -> None:
    """5 см снега при ρ ≈ 300 дают R ≈ 0.25 м²·К/Вт — как 0.56 м льда (1.8.E п.4)."""
    cover = SnowCover()
    density = cover.density_kg_m3(TAU_S)
    column = SnowColumn(m_snow_kg_m2=0.05 * density, age_s=TAU_S)
    assert cover.h_snow_m(column) == pytest.approx(0.05)
    assert cover.r_snow_m2k_w(column) == pytest.approx(0.25, rel=0.05)
    assert cover.r_snow_m2k_w(column) == pytest.approx(0.56 / 2.24, rel=0.05)
    assert cover.r_snow_m2k_w(SnowColumn()) == pytest.approx(0.0)


# --- Наблюдение снега из полевого замера (1.6, Q20) ---------------------------


def test_column_from_depth_keeps_observed_thickness() -> None:
    """Полевой замер даёт толщину: слой её сохраняет, а R — по плотности наблюдения (1.6)."""
    cover = SnowCover()
    column = cover.column_from_depth(0.05)
    assert cover.h_snow_m(column) == pytest.approx(0.05)
    assert cover.density_kg_m3(column.age_s) == pytest.approx(DEFAULT_OBSERVED_DENSITY_KG_M3)
    # 5 см наблюдения дают ориентир 1.8.E п.4: R ≈ 0.25 м²·К/Вт, как 0.56 м льда.
    assert cover.r_snow_m2k_w(column) == pytest.approx(0.25, rel=0.05)
    assert cover.column_from_depth(0.0).is_empty  # «снега на льду нет» — пустой слой
    # Плотнее наблюдённый слой — та же толщина, но больше массы и меньше изоляции.
    dense = SnowCover(SnowParams(observed_density_kg_m3=350.0)).column_from_depth(0.05)
    assert cover.h_snow_m(dense) == pytest.approx(0.05)
    assert dense.m_snow_kg_m2 > column.m_snow_kg_m2
    assert SnowCover().r_snow_m2k_w(dense) < cover.r_snow_m2k_w(column)


def test_age_for_density_inverts_compaction() -> None:
    """Возраст для плотности — обратная задача к закону уплотнения (1.8.E п.2)."""
    cover = SnowCover()
    for age_s in (0.0, 12.0 * HOUR, TAU_S, 1000.0 * HOUR):
        density = cover.density_kg_m3(age_s)
        assert cover.density_kg_m3(cover.age_for_density(density)) == pytest.approx(density)
    assert cover.age_for_density(DEFAULT_DENSITY_NEW_KG_M3 / 2.0) == pytest.approx(0.0)
    with pytest.raises(ValueError, match="недостижима"):
        cover.age_for_density(DEFAULT_DENSITY_MAX_KG_M3)


def _observed_seed(index: int, depth_m: float = 0.05) -> StateSeed:
    """Наблюдённый слой для интегратора: тот же перевод, что делает конвейер (1.6)."""
    return StateSeed(index=index, column=SnowCover().column_from_depth(depth_m))


def test_state_seed_replaces_layer_at_its_hour() -> None:
    """Слой наблюдения встаёт со своего часа и дальше живёт по осадкам (1.6)."""
    series = integrate(
        _hours(48, -10.0, snowfall=0.0),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
        seeds=(_observed_seed(24),),
    )
    assert all(point.m_snow_kg_m2 == pytest.approx(0.0) for point in series.points[:24])
    assert series.points[23].h_snow_m == pytest.approx(0.0)
    assert series.points[24].h_snow_m == pytest.approx(0.05, rel=0.01)
    assert series.m_snow_kg_m2 == pytest.approx(0.05 * DEFAULT_OBSERVED_DENSITY_KG_M3)
    assert series.h_snow_m < 0.05  # слой уплотнился, масса та же (FR-22)


def test_state_seed_changes_growth_from_its_hour() -> None:
    """До наблюдения лёд растёт как без снега, после — медленнее (1.8.E п.4)."""
    hours = _hours(48, -10.0)
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    seeded = integrate(
        hours,
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
        seeds=(_observed_seed(24),),
    )
    assert seeded.points[23].h_ice_m == pytest.approx(bare.points[23].h_ice_m)
    assert seeded.h_ice_m < bare.h_ice_m


def test_state_seed_without_ice_does_not_hold() -> None:
    """Снега без льда не бывает: без льда наблюдённый слой сходит (1.8.E п.5)."""
    series = integrate(
        _hours(6, -10.0),
        model="energy",
        init_state=IceState(),
        snow=SnowParams(),
        seeds=(_observed_seed(0),),
    )
    assert series.points[0].h_snow_m == pytest.approx(0.0)
    assert series.m_snow_kg_m2 == pytest.approx(0.0)


def test_state_seed_without_snow_module_is_an_error() -> None:
    """Без ``snow`` слой не ведётся: зерно с наблюдённым снегом — ошибка, а не молчание (P7)."""
    hours = _hours(6, -10.0)
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    assert bare.m_snow_kg_m2 == pytest.approx(0.0)
    with pytest.raises(ValueError, match="снег не ведётся"):
        integrate(hours, model="energy", init_state=ICE_10CM, seeds=(_observed_seed(0),))


def test_state_seed_keeps_ice_of_the_measurement() -> None:
    """Замер с измеренной толщиной возвращает лёд к ней со своего часа (1.6)."""
    series = integrate(
        _hours(6, -10.0),
        model="energy",
        init_state=IceState(h_ice_m=0.05),
        seeds=(StateSeed(index=2, h_ice_m=0.2),),
    )
    assert series.points[1].h_ice_m < 0.2
    assert series.points[2].h_ice_m == pytest.approx(0.2, rel=0.01)
    assert series.end_state.h_ice_m > 0.2  # дальше лёд идёт своим ходом


def test_snow_slows_growth_almost_to_a_stop() -> None:
    """Снег — самый сильный тормоз роста: с 5 см снега прирост в разы меньше (1.8.E п.4)."""
    mass_kg_m2 = 0.05 * SnowCover().density_kg_m3(TAU_S)
    bare = integrate(_hours(24, -10.0), model="energy", init_state=ICE_10CM)
    snowed = integrate(
        _hours(24, -10.0),
        model="energy",
        init_state=IceState(h_ice_m=0.10, m_snow_kg_m2=mass_kg_m2),
        snow=SnowParams(),
    )
    bare_growth = bare.h_ice_m - ICE_10CM.h_ice_m
    snow_growth = snowed.h_ice_m - ICE_10CM.h_ice_m
    assert bare_growth > 0.0
    assert snow_growth < bare_growth / 3.0
    assert snowed.points[-1].m_snow_kg_m2 == pytest.approx(mass_kg_m2)
    assert snowed.points[-1].r_snow_m2k_w > 0.2


# --- Накопление: откуда берётся масса (FR-20) ---------------------------------


def test_snow_accumulates_from_snowfall() -> None:
    """Прямая масса снега: час по 1 кг/м² даёт слой 6 кг/м² и 6 см (свежий снег)."""
    series = integrate(
        _hours(6, -10.0, snowfall=1.0),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
    )
    assert series.m_snow_kg_m2 == pytest.approx(6.0)
    assert series.points[0].h_snow_m == pytest.approx(0.01)
    assert 0.05 < series.max_h_snow_m < 0.06  # слой успел уплотниться: 6 кг/м² дают меньше 6 см
    assert series.snow_uncertain_hours == 0
    heights = [point.h_snow_m for point in series.points]
    assert all(later > earlier for earlier, later in pairwise(heights))
    assert series.h_snow_m < series.m_snow_kg_m2 / DEFAULT_DENSITY_NEW_KG_M3


@pytest.mark.parametrize(
    ("kwargs", "expected_kg_m2", "uncertain"),
    [
        ({"snowfall": 1.0}, 1.0, False),
        ({"precip": 1.0, "precip_type": PrecipType.SNOW}, 1.0, False),
        ({"precip": 1.0, "precip_type": PrecipType.RAIN}, 0.0, False),
        ({"precip": 1.0, "precip_type": PrecipType.NONE}, 0.0, False),
        ({"precip": 1.0, "precip_type": PrecipType.MIXED}, 1.0, True),
        ({"precip": 1.0}, 1.0, True),
        ({"precip": 1.0, "precip_type": PrecipType.UNKNOWN}, 1.0, True),
    ],
)
def test_snow_mass_from_frost_and_type(
    kwargs: dict[str, Any], expected_kg_m2: float, uncertain: bool
) -> None:
    """Масса снега: прямые данные важнее, тип осадков важнее эвристики (FR-20)."""
    mass, flag = SnowCover().fresh_snow_kg_m2(_hour(-2.0, **kwargs))
    assert mass == pytest.approx(expected_kg_m2)
    assert flag is uncertain


def test_warm_precip_without_type_is_rain() -> None:
    """Тёплые осадки без типа — дождь: снега нет (FR-20)."""
    mass, flag = SnowCover().fresh_snow_kg_m2(_hour(2.0, precip=1.0))
    assert mass == pytest.approx(0.0)
    assert flag is False


def test_missing_temperature_does_not_guess_snow() -> None:
    """Час без температуры массу не домысливает — это пропуск, а не ноль (P7)."""
    mass, flag = SnowCover().fresh_snow_kg_m2(_hour(None, precip=1.0))
    assert mass == pytest.approx(0.0)
    assert flag is False


def test_uncertain_hours_are_counted() -> None:
    """Часы, где вид осадков решала температура, видны в сводке ряда (FR-20)."""
    hours = _hours(3, -3.0, precip=1.0, precip_type=PrecipType.MIXED)
    series = integrate(hours, model="energy", init_state=ICE_10CM, snow=SnowParams())
    assert series.snow_uncertain_hours == 3
    assert series.m_snow_kg_m2 == pytest.approx(3.0)


def test_snow_does_not_accumulate_on_open_water() -> None:
    """Снег до ледостава: над открытой водой он не копится, а ложится только на лёд (1.8.E п.5)."""
    hours = _hours(3, 2.0, snowfall=1.0) + _hours(12, -15.0, snowfall=1.0)
    series = integrate(hours, model="energy", snow=SnowParams())
    assert series.points[2].h_ice_m == pytest.approx(0.0)
    assert series.points[2].m_snow_kg_m2 == pytest.approx(0.0)
    assert series.points[2].h_snow_m == pytest.approx(0.0)
    assert series.h_ice_m > 0.0
    assert series.m_snow_kg_m2 > 0.0


def test_initial_snow_mass_is_seeded_as_fresh() -> None:
    """``init_state.m_snow_kg_m2`` задаёт снег на начало ряда; возраст считается нулевым."""
    series = integrate(
        _hours(1, -10.0),
        model="energy",
        init_state=IceState(h_ice_m=0.10, m_snow_kg_m2=1.0),
        snow=SnowParams(),
    )
    assert series.m_snow_kg_m2 == pytest.approx(1.0)
    assert series.h_snow_m == pytest.approx(1.0 / SnowCover().density_kg_m3(HOUR))


# --- Таяние: сначала снег, потом лёд (1.8.E п.5, 1.8.D) -----------------------


def test_snow_melts_before_ice() -> None:
    """Тёплый час съедает снег, а лёд не трогает; потом тает и лёд (1.8.E п.5)."""
    hours = _hours(24, 15.0, cloud_fraction=1.0)
    snowed = integrate(
        hours,
        model="energy",
        init_state=IceState(h_ice_m=0.10, m_snow_kg_m2=3.0),
        snow=SnowParams(),
    )
    first = snowed.points[0]
    assert first.h_ice_m == pytest.approx(0.10, abs=1e-9)
    assert first.m_snow_kg_m2 < 3.0
    assert first.h_snow_m > 0.0
    assert snowed.h_snow_m == pytest.approx(0.0)
    assert snowed.h_ice_m < 0.10
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    assert snowed.h_ice_m > bare.h_ice_m  # часть энергии ушла в снег


def test_full_melt_out_takes_snow_with_it() -> None:
    """Оттепель с полным стаиванием: ``no_ice`` и снега на льду тоже нет (ICE-40)."""
    series = integrate(
        _hours(48, 15.0, cloud_fraction=1.0),
        model="energy",
        init_state=IceState(h_ice_m=0.05, m_snow_kg_m2=5.0),
        snow=SnowParams(),
    )
    assert series.h_ice_m == pytest.approx(0.0)
    assert series.m_snow_kg_m2 == pytest.approx(0.0)
    assert series.h_snow_m == pytest.approx(0.0)
    assert not series.has_ice
    assert all(point.m_snow_kg_m2 == pytest.approx(0.0) for point in series.points[20:])


def test_snow_blocked_cutoff() -> None:
    """Отсечка по глубине: 6 см снега — ``snow_blocked``, 4 см — нет (A-4, FR-23)."""
    cover = SnowCover()
    assert cover.blocked(SnowColumn(m_snow_kg_m2=6.0)) is True
    assert cover.blocked(SnowColumn(m_snow_kg_m2=4.0)) is False
    thick = integrate(
        _hours(6, -10.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=SnowParams()
    )
    assert thick.snow_blocked(0.05)
    assert thick.max_h_snow_m > 0.05
    thin = integrate(
        _hours(4, -10.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=SnowParams()
    )
    assert not thin.snow_blocked(0.05)


def test_snow_mismatch_flag() -> None:
    """Расхождение с наблюдением более чем вдвое — флаг ``snow_mismatch`` (1.8.E п.6)."""
    cover = SnowCover()
    six_cm = SnowColumn(m_snow_kg_m2=6.0)
    assert cover.observed_mismatch(six_cm, None) is False  # наблюдения нет — не расхождение (P7)
    assert cover.observed_mismatch(six_cm, 0.0) is True
    assert cover.observed_mismatch(six_cm, 0.02) is True
    assert cover.observed_mismatch(six_cm, 0.04) is False
    assert cover.observed_mismatch(SnowColumn(m_snow_kg_m2=0.1), 0.0) is False  # оба слоя ~нулевые
    series = integrate(
        _hours(6, -10.0, snowfall=1.0, snow_depth=0.01),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
    )
    assert series.points[0].snow_mismatch is False
    assert series.points[-1].snow_mismatch is True
    assert series.snow_mismatch_hours > 0
    matched = integrate(
        _hours(6, -10.0, snowfall=1.0, snow_depth=0.06),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
    )
    assert matched.points[-1].snow_mismatch is False  # к концу шести часов модель дала 6 см
    assert matched.snow_mismatch_hours > 0  # а первые часы слой был вдвое тоньше наблюдения


# --- Пропуски, отключённый снег и совместимость -------------------------------


def test_gap_hour_does_not_add_snow() -> None:
    """Пропуск часа не приносит снега и не старит слой (P7)."""
    hours = [_hour(-10.0, snowfall=1.0), _hour(None, snowfall=1.0), _hour(-10.0, snowfall=1.0)]
    series = integrate(hours, model="energy", init_state=ICE_10CM, snow=SnowParams())
    assert series.gap_count == 1
    assert series.points[1].m_snow_kg_m2 == pytest.approx(series.points[0].m_snow_kg_m2)
    assert series.points[1].h_snow_m == pytest.approx(series.points[0].h_snow_m)
    assert series.points[1].snow_uncertain is False
    assert series.m_snow_kg_m2 == pytest.approx(2.0)


def test_disabled_snow_behaves_like_no_snow() -> None:
    """``snow.enabled: false`` — снег не ведётся вовсе, ряд совпадает с прогоном без него."""
    hours = _hours(6, -10.0, snowfall=1.0)
    disabled = integrate(
        hours, model="energy", init_state=ICE_10CM, snow=SnowParams(enabled=False)
    )
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    assert disabled.m_snow_kg_m2 == pytest.approx(0.0)
    assert disabled.h_snow_m == pytest.approx(0.0)
    assert disabled.points == bare.points


def test_resistance_from_initial_state_still_works() -> None:
    """Без модуля снега сопротивление из начального состояния учитывается, как раньше (FR-21)."""
    hours = _hours(24, -10.0)
    with_resistance = integrate(
        hours, model="energy", init_state=IceState(h_ice_m=0.10, r_snow_m2k_w=0.25)
    )
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    assert with_resistance.h_ice_m < bare.h_ice_m
    assert with_resistance.m_snow_kg_m2 == pytest.approx(0.0)
    assert with_resistance.points[-1].r_snow_m2k_w == pytest.approx(0.25)


# --- Сценарий сезона (ICE-40) -------------------------------------------------


def test_season_with_snow_then_thaw() -> None:
    """Сезонный сценарий: снег ложится на лёд, а оттепель съедает его раньше льда (1.8.E)."""
    frost = _hours(24, -15.0, snowfall=0.3)
    thaw = _hours(48, 8.0, cloud_fraction=1.0)
    series = integrate(frost + thaw, model="energy", snow=SnowParams())
    assert series.points[23].h_ice_m > 0.0
    assert series.points[0].m_snow_kg_m2 == pytest.approx(0.0)  # в первый час льда ещё нет
    assert all(point.m_snow_kg_m2 > 0.0 for point in series.points[1:24])
    assert series.snow_uncertain_hours == 0
    assert series.h_snow_m == pytest.approx(0.0)
    assert series.m_snow_kg_m2 == pytest.approx(0.0)
    assert series.h_ice_m < series.points[23].h_ice_m


