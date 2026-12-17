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
    DEFAULT_SLUSH_DENSITY_KG_M3,
    DEFAULT_SMOTHER_ICE_M,
    DEFAULT_SOAK_CAPILLARY_M,
    DEFAULT_SOAK_SETTLE_DENSITY_KG_M3,
    DEFAULT_STORM_FRESH_KG_M2,
    DEFAULT_WIND_BLOW_DENSITY_KG_M3,
    DEFAULT_WIND_BLOW_RATE_PER_MS,
    DEFAULT_WIND_BLOW_THRESHOLD_MS,
    FLOODING_LOAD_KG_M2_PER_M,
    HEDSTROM_POMEROY_A_KG_M3,
    HEDSTROM_POMEROY_B_KG_M3,
    HEDSTROM_POMEROY_C_C,
    SnowColumn,
    SnowCover,
    SnowParams,
)
from icewizard.state import StateSeed, integrate
from icewizard.units import RHO_ICE_KG_M3, RHO_W_KG_M3, SECONDS_PER_HOUR

HOUR = SECONDS_PER_HOUR
TAU_S = 120.0 * HOUR
ICE_10CM = IceState(h_ice_m=0.10)
#: Плотность плотного наблюдённого слоя для проверок затопления: 5 см такого слоя —
#: 15 кг/м², и он топит 10 см льда (тот держит ≈ 8.3 кг/м²). Умолчание
#: ``snow.observed_density_kg_m3`` — свежий снег (100 кг/м³): тот же 5-см слой лёгкий,
#: и лёд его держит, поэтому сценарий затопления задаётся плотностью явно.
SETTLED_DENSITY_KG_M3 = 300.0


def _hour(
    temp_c: float | None,
    *,
    snowfall: float | None = None,
    precip: float | None = None,
    precip_type: PrecipType | None = None,
    snow_depth: float | None = None,
    wind_ms: float | None = 4.0,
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


# --- Плотность свежего снега по погоде (snow.density_from_weather, 1.8.E п.2) --


def test_fresh_density_follows_air_temperature() -> None:
    """Плотность свежего снега по температуре часа — Hedstrom & Pomeroy 1998 (1.8.E п.2)."""
    weather = SnowCover(SnowParams(density_from_weather=True))
    assert weather.fresh_density_kg_m3(0.0) == pytest.approx(
        HEDSTROM_POMEROY_A_KG_M3 + HEDSTROM_POMEROY_B_KG_M3  # 0 °C → 119.44 кг/м³
    )
    assert weather.fresh_density_kg_m3(-10.0) == pytest.approx(
        HEDSTROM_POMEROY_A_KG_M3
        + HEDSTROM_POMEROY_B_KG_M3 * math.exp(-10.0 / HEDSTROM_POMEROY_C_C)
    )
    # Чем холоднее час, тем легче ложится снег.
    assert weather.fresh_density_kg_m3(-20.0) < weather.fresh_density_kg_m3(-5.0)
    assert weather.fresh_density_kg_m3(-20.0) < weather.fresh_density_kg_m3(0.0)
    # Тёплый снег подходит к пределу уплотнения: выше предела формула его не даёт.
    assert weather.fresh_density_kg_m3(10.0) == pytest.approx(DEFAULT_DENSITY_MAX_KG_M3)
    # Без ключа — прежняя постоянная; без температуры часа — тоже (P7).
    assert SnowCover().fresh_density_kg_m3(-20.0) == pytest.approx(DEFAULT_DENSITY_NEW_KG_M3)
    assert weather.fresh_density_kg_m3(None) == pytest.approx(DEFAULT_DENSITY_NEW_KG_M3)


def test_layer_keeps_its_own_fresh_density() -> None:
    """Слой уплотняется от плотности своего снегопада: холодный снег толще (1.8.E п.2)."""
    cover = SnowCover(SnowParams(density_from_weather=True))
    light = SnowColumn(m_snow_kg_m2=1.0, density_new_kg_m3=70.0)
    heavy = SnowColumn(m_snow_kg_m2=1.0, density_new_kg_m3=120.0)
    assert cover.h_snow_m(light) == pytest.approx(1.0 / 70.0)
    assert cover.h_snow_m(heavy) == pytest.approx(1.0 / 120.0)
    assert cover.h_snow_m(light) > cover.h_snow_m(heavy)
    # Уплотнение идёт от опорной плотности слоя: тот же возраст — лёгкий слой легче.
    assert cover.density_kg_m3(HOUR, density_new_kg_m3=70.0) < cover.density_kg_m3(
        HOUR, density_new_kg_m3=120.0
    )
    # Слой без памяти ведётся как прежде — по параметрам (P7).
    assert cover.density_kg_m3(0.0) == pytest.approx(DEFAULT_DENSITY_NEW_KG_M3)
    assert cover.h_snow_m(SnowColumn(m_snow_kg_m2=1.0)) == pytest.approx(
        1.0 / DEFAULT_DENSITY_NEW_KG_M3
    )


# --- Наблюдение снега из полевого замера (1.6, Q20) ---------------------------


def test_column_from_depth_keeps_observed_thickness() -> None:
    """Полевой замер даёт толщину: слой её сохраняет, а R — по плотности наблюдения (1.6)."""
    cover = SnowCover()
    column = cover.column_from_depth(0.05)
    assert cover.h_snow_m(column) == pytest.approx(0.05)
    assert cover.density_kg_m3(column.age_s) == pytest.approx(DEFAULT_OBSERVED_DENSITY_KG_M3)
    # 5 см свежего наблюдения дают R ≈ 0.75 м²·К/Вт (k = 0.20 при 100 кг/м³): лёгкий
    # слой изолирует сильнее уплотнённого, у которого те же 5 см дают 0.25 (1.8.E п.4).
    assert cover.r_snow_m2k_w(column) == pytest.approx(0.75, rel=0.05)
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


def _observed_seed(
    index: int,
    depth_m: float = 0.05,
    density_kg_m3: float = DEFAULT_OBSERVED_DENSITY_KG_M3,
) -> StateSeed:
    """Наблюдённый слой для интегратора: тот же перевод, что делает конвейер (1.6)."""
    cover = SnowCover(SnowParams(observed_density_kg_m3=density_kg_m3))
    return StateSeed(index=index, column=cover.column_from_depth(depth_m))


def test_state_seed_replaces_layer_at_its_hour() -> None:
    """Слой наблюдения встаёт со своего часа, а на тонком льду пропитывается снизу (1.6, п.9).

    Вода встаёт над льдом лишь на высоту осадки, поэтому мокрой выходит нижняя часть
    слоя, а верх остаётся сухим снегом: пропитанный низ мороз забирает в лёд вместе с
    его снегом (п.9). Слой здесь плотный (:data:`SETTLED_DENSITY_KG_M3`): лёгкий свежий
    снег лёд бы удержал, и затопления не вышло.
    """
    series = integrate(
        _hours(48, -10.0, snowfall=0.0),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
        seeds=(_observed_seed(24, density_kg_m3=SETTLED_DENSITY_KG_M3),),
    )
    assert all(point.m_snow_kg_m2 == pytest.approx(0.0) for point in series.points[:24])
    assert series.points[23].h_snow_m == pytest.approx(0.0)
    seeded = series.points[24]
    # 5 см плотного наблюдения — это 15 кг/м², а 10 см льда держит над водой лишь
    # (ρ_w − ρ_ice)·h ≈ 8.3 кг/м²: слой топит лёд, и вода встаёт в его порах снизу
    # на высоту осадки d ≈ 6.7 мм. Пропитан низ, а не весь слой, и в тот же час мороз
    # забирает в лёд долю воды пор вместе с её снегом — оттого снега в слое меньше
    # пятнадцати, и он уже не сухой снег, а снежура (1.8.E п.9).
    assert seeded.slush is True
    assert seeded.m_water_kg_m2 > 0.0
    assert seeded.m_snow_kg_m2 == pytest.approx(0.05 * SETTLED_DENSITY_KG_M3, rel=0.08)
    assert seeded.m_snow_kg_m2 < 0.05 * SETTLED_DENSITY_KG_M3
    assert seeded.h_snow_m < 0.05
    # Пропитывание толщины замера не меняет — воду держат поры, а не место снега (п.9):
    # слой тоньше 5 см ровно настолько, насколько меньше в нём осталось снега.
    assert 0.04 < seeded.h_snow_m < 0.05
    assert seeded.h_snow_m == pytest.approx(
        seeded.m_snow_kg_m2 / SETTLED_DENSITY_KG_M3, rel=0.02
    )
    # Мокрым вышел только низ: по воде в порах видно, что пропитана часть толщины
    # (d = m_water/(ρ_slush − ρ_snow), п.9), а в среднем по слою плотность выходит
    # между сухой упаковкой и снежурой — ровно то, что читает отчёт.
    moist_h_m = seeded.m_water_kg_m2 / (
        DEFAULT_SLUSH_DENSITY_KG_M3 - SETTLED_DENSITY_KG_M3
    )
    assert 0.0 < moist_h_m < seeded.h_snow_m
    assert (
        SETTLED_DENSITY_KG_M3
        < (seeded.m_snow_kg_m2 + seeded.m_water_kg_m2) / seeded.h_snow_m
        < DEFAULT_SLUSH_DENSITY_KG_M3
    )
    # Снежура стоит, пока мороз часа не съедает воду пор целиком: на 24-м и 25-м часу
    # часть воды переживает час, а дальше лёд уже держит слой, и вода не встаёт (п.9).
    assert [point.index for point in series.points if point.slush] == [24, 25]
    # Дальше слой домёрз до ноши, которую лёд держит: пропитанный низ мороз забрал в лёд,
    # а сухой верх остался лежать снегом — слой не растаял и не сошёл (п.9).
    last = series.points[47]
    assert last.m_water_kg_m2 == pytest.approx(0.0)
    assert last.slush is False
    assert 0.0 < last.m_snow_kg_m2 < seeded.m_snow_kg_m2
    assert series.h_ice_m > series.points[23].h_ice_m
    assert series.max_h_snow_m == pytest.approx(seeded.h_snow_m)  # толще наблюдения слой не был


def test_fresh_observation_stays_dry_on_thin_ice() -> None:
    """Свежий слой наблюдения лёд держит: 5 см при 100 кг/м³ не топят 10 см (1.6, 1.8.E п.9).

    10 см льда держат над водой ≈ 8.3 кг/м², а 5 см свежего снега — 5 кг/м²: затопления
    нет, и слой остаётся сухим. Прежняя умолчательная плотность (300 кг/м³) давала те же
    5 см как 15 кг/м², топила лёд и уводила сухой снег в снежуру — наблюдение «снежуры
    нет» расходилось с расчётом.
    """
    series = integrate(
        _hours(48, -10.0, snowfall=0.0),
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(),
        seeds=(_observed_seed(24),),
    )
    seeded = series.points[24]
    assert seeded.m_snow_kg_m2 == pytest.approx(0.05 * DEFAULT_OBSERVED_DENSITY_KG_M3)  # 5 кг/м²
    assert seeded.slush is False
    assert seeded.m_water_kg_m2 == pytest.approx(0.0)
    assert seeded.h_snow_m == pytest.approx(0.05, abs=0.002)  # толщина почти как в замере
    # Слой сухой — значит и в лёд из него ничего не уходит: масса та же к концу ряда.
    assert series.points[47].m_snow_kg_m2 == pytest.approx(
        0.05 * DEFAULT_OBSERVED_DENSITY_KG_M3
    )


def test_state_seed_changes_growth_from_its_hour() -> None:
    """До наблюдения лёд растёт как без снега, после — медленнее (сухой снег, 1.8.E п.4).

    Снежура здесь выключена: видно чистое действие теплоизоляции слоя. Со снежурой
    (умолчание) тот же замер на тонком льду часть роста возвращает — вода пор мёрзнет
    первой (п.9, ``test_slush_returns_part_of_the_growth``).
    """
    hours = _hours(48, -10.0)
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    seeded = integrate(
        hours,
        model="energy",
        init_state=ICE_10CM,
        snow=SnowParams(slush=False),
        seeds=(_observed_seed(24),),
    )
    assert seeded.points[23].h_ice_m == pytest.approx(bare.points[23].h_ice_m)
    assert seeded.h_ice_m < bare.h_ice_m
    assert seeded.points[47].m_snow_kg_m2 == pytest.approx(0.05 * DEFAULT_OBSERVED_DENSITY_KG_M3)


def test_state_seed_without_ice_does_not_hold() -> None:
    """Без снежуры снега без льда не бывает: наблюдённый слой над водой сходит (1.8.E п.5)."""
    series = integrate(
        _hours(6, -10.0),
        model="energy",
        init_state=IceState(),
        snow=SnowParams(slush=False),
        seeds=(_observed_seed(0),),
    )
    assert series.points[0].h_snow_m == pytest.approx(0.0)
    assert series.m_snow_kg_m2 == pytest.approx(0.0)


def test_slush_holds_snow_on_open_water() -> None:
    """Снежура: свежий снег над открытой водой не сходит, а мёрзнет в лёд (1.8.E п.9).

    Замер «льда нет» (``ice_thickness_m: 0``) — это не пропуск, а измерение: под
    снегом открытая вода, то есть снежура (п.9). Такой слой не сходит и не копится,
    а отдаёт рост: мёрзнет вода пор вместе с унесённым ею снегом, — и за сутки от
    слоя не остаётся ничего, весь он стал льдом.

    Свежий слой (умолчание, 100 кг/м³) держит много воды пор и воду изолирует
    сильно, поэтому за сутки лёд под ним выходит **тоньше** голого: белого льда
    прибавляется, но морозу до воды изоляция не даёт дойти. У плотного слоя, по
    которому считались ICE-129 и ``ANALYSIS §5.5``, итог обратный —
    :func:`test_dense_slush_adds_growth_on_open_water`.
    """
    hours = _hours(24, -10.0)
    water_only = integrate(hours, model="energy", init_state=IceState())
    series = integrate(
        hours,
        model="energy",
        init_state=IceState(),
        snow=SnowParams(),
        seeds=(_observed_seed(0),),
    )
    first = series.points[0]
    assert first.slush is True
    assert first.m_water_kg_m2 > 0.0
    assert first.m_snow_kg_m2 > 0.0
    assert first.h_ice_m > 0.0  # домёрзшая снежура — уже лёд
    assert series.slush_hours == 17  # свежий слой держит больше воды пор — мёрзнет дольше
    assert series.m_snow_kg_m2 == pytest.approx(0.0)  # слой домёрз весь: не сходит и не копится
    assert series.m_water_kg_m2 == pytest.approx(0.0)
    assert series.points[5].h_ice_m < water_only.points[5].h_ice_m  # снег изолирует воду (п.4)
    assert series.h_ice_m < water_only.h_ice_m  # изоляция свежего слоя перевешивает белый лёд


def test_dense_slush_adds_growth_on_open_water() -> None:
    """Плотный слой на открытой воде белого льда даёт больше, чем отнимает изоляция (ICE-129).

    Тот же опыт, но слой плотный (:data:`SETTLED_DENSITY_KG_M3`): воды пор меньше, и
    белого льда из неё и из снега пропитанной части хватает, чтобы к суткам обогнать
    голую воду. По такому слою и считались ICE-129 и ``ANALYSIS §5.5``; умолчание —
    свежий снег, и у него итог обратный (:func:`test_slush_holds_snow_on_open_water`).
    """
    hours = _hours(24, -10.0)
    water_only = integrate(hours, model="energy", init_state=IceState())
    series = integrate(
        hours,
        model="energy",
        init_state=IceState(),
        snow=SnowParams(),
        seeds=(_observed_seed(0, density_kg_m3=SETTLED_DENSITY_KG_M3),),
    )
    assert series.slush_hours == 8
    assert series.m_snow_kg_m2 == pytest.approx(0.0)
    assert series.h_ice_m > water_only.h_ice_m


def test_state_seed_without_snow_module_is_an_error() -> None:
    """Без ``snow`` слой не ведётся: зерно с наблюдённым снегом — ошибка, а не молчание (P7)."""
    hours = _hours(6, -10.0)
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    assert bare.m_snow_kg_m2 == pytest.approx(0.0)
    with pytest.raises(ValueError, match="снег не ведётся"):
        integrate(hours, model="energy", init_state=ICE_10CM, seeds=(_observed_seed(0),))


def test_state_seed_outside_the_row_is_an_error() -> None:
    """Зерно вне ряда — ошибка, а не потерянный замер (P7, 1.6).

    Ряд, обрезанный вызывающим (окно отчёта, коридор, отрезок сверки), обязан
    пересесть и зёрна: индекс, оставшийся от полного ряда, замер бы не завёл, а
    расчёт молча пошёл бы без него — то же «наблюдение не применено», от которого
    проект защищается везде (1.8.A).
    """
    hours = _hours(6, -10.0)
    with pytest.raises(ValueError, match="вне ряда"):
        integrate(
            hours, model="energy", init_state=ICE_10CM, seeds=(StateSeed(index=6, h_ice_m=0.3),)
        )
    with pytest.raises(ValueError, match="вне ряда"):
        integrate(
            hours, model="energy", init_state=ICE_10CM, seeds=(StateSeed(index=-1, h_ice_m=0.3),)
        )
    # Последний час ряда — уже внутри: заводить его ядро вправе.
    last = integrate(
        hours, model="energy", init_state=ICE_10CM, seeds=(StateSeed(index=5, h_ice_m=0.3),)
    )
    assert last.points[5].h_ice_m > 0.3


# --- Снежура: снег в воде (1.8.E п.9) -----------------------------------------


def test_floods_follows_buoyancy_of_ice() -> None:
    """Снег топит лёд, когда тяжелее вытесняемой им воды: ``(ρ_w − ρ_ice)·h`` (1.8.E п.9)."""
    cover = SnowCover()
    load = FLOODING_LOAD_KG_M2_PER_M
    assert cover.floods(SnowColumn(m_snow_kg_m2=load * 0.10), 0.10) is False
    assert cover.floods(SnowColumn(m_snow_kg_m2=load * 0.10 + 0.1), 0.10) is True
    assert cover.floods(SnowColumn(m_snow_kg_m2=1.0), 0.0) is True  # на воде тонет любой снег
    assert cover.floods(SnowColumn(), 0.0) is False  # пустого слоя нет — топить нечем
    # Выключенная снежура выключает и критерий: снег только изолирует лёд (snow.slush: false).
    assert SnowCover(SnowParams(slush=False)).floods(SnowColumn(m_snow_kg_m2=100.0), 0.0) is False


def test_soaked_layer_holds_water_up_to_slush_density() -> None:
    """Пропитанный слой берёт воду до плотности снежуры: она заняла поры (1.8.E п.9)."""
    cover = SnowCover()
    fresh = SnowColumn(m_snow_kg_m2=1.0)  # свежий слой: ρ = 100, воды втрое больше массы
    wet = cover.soaked(fresh)
    assert wet.is_wet is True
    assert wet.m_water_kg_m2 == pytest.approx(3.5)
    assert cover.soaked(wet) == wet  # вода не копится: больше пор нет
    # Вода толщины не прибавляет — она занята порами, а не местом снега: объём слоя
    # задаёт плотность сухой упаковки (п.9), поэтому h как был, а плотность всей массы
    # стала плотностью снежуры — и проводит тепло слой лучше (изолирует хуже, п.4).
    assert cover.h_snow_m(wet) == pytest.approx(cover.h_snow_m(fresh))
    assert (wet.m_snow_kg_m2 + wet.m_water_kg_m2) / cover.h_snow_m(wet) == pytest.approx(
        DEFAULT_SLUSH_DENSITY_KG_M3
    )
    assert cover.k_snow_w_mk(wet) > cover.k_snow_w_mk(fresh)
    assert cover.r_snow_m2k_w(wet) < cover.r_snow_m2k_w(fresh)
    # Вода без снега не приходит: она только из пропитывания.
    assert cover.soaked(SnowColumn()).is_empty


def test_flood_soaks_only_the_lower_part_of_the_layer() -> None:
    """Затопление мочит низ слоя, а верх остаётся сухим снегом: вода стоит на ``d`` (1.8.E п.9).

    Вода встаёт над льдом на высоту осадки ``d = (m_snow − ноша)/ρ_w``
    (:meth:`SnowCover.flood_depth_m`) и выше не поднимается: её держит только тот
    объём, который занял снег. Поэтому пропитана **нижняя** часть слоя, а не весь
    слой, — в кубометре пропитанной части ``ρ_snow`` снега и ``ρ_slush − ρ_snow``
    воды, так что воды в порах ровно ``(ρ_slush − ρ_snow)·d``, и по ней толщина
    мокрого низа читается обратно: ``d = m_water/(ρ_slush − ρ_snow)``
    (:meth:`SnowCover.soaked_h_m`). Снег пропитанной части тот и уходит в лёд
    (:meth:`SnowCover.soaked_snow_kg_m2`, :meth:`SnowCover.freeze`), а сухой верх над
    ней мороз не трогает. Целиком слой пропитывается только тогда, когда воды хватает
    на все поры, — на открытой воде (``h_ice_m`` = 0) её хватает всегда.
    """
    cover = SnowCover()
    age_s = cover.age_for_density(SETTLED_DENSITY_KG_M3)
    column = SnowColumn(m_snow_kg_m2=0.05 * SETTLED_DENSITY_KG_M3, age_s=age_s)
    h_ice_m = 0.10  # 10 см держат над водой (ρ_w − ρ_ice)·h ≈ 8.3 кг/м²: пятнадцать — перебор
    assert cover.floods(column, h_ice_m) is True
    load_kg_m2 = FLOODING_LOAD_KG_M2_PER_M * h_ice_m
    depth_m = (column.m_snow_kg_m2 - load_kg_m2) / RHO_W_KG_M3
    assert cover.flood_depth_m(column, h_ice_m) == pytest.approx(depth_m)
    # Вода заняла поры нижней части: по ней и считается пропитанная толщина.
    pore_kg_m3 = DEFAULT_SLUSH_DENSITY_KG_M3 - SETTLED_DENSITY_KG_M3
    wet = cover.soaked(column, h_ice_m)
    assert wet.m_water_kg_m2 == pytest.approx(pore_kg_m3 * depth_m)
    assert wet.m_water_kg_m2 < cover.saturation_water_kg_m2(wet)  # весь слой воды не взял
    assert cover.soaked_h_m(wet) == pytest.approx(depth_m)
    assert 0.0 < cover.soaked_h_m(wet) < cover.h_snow_m(wet)  # мокрый низ, сухой верх
    # Снег пропитанной части: воды пор на погонный метр больше снега во столько же раз,
    # во сколько упаковка плотнее: 300/150 — в два раза.
    assert cover.soaked_snow_kg_m2(wet) == pytest.approx(wet.m_water_kg_m2 * 2.0)
    assert cover.soaked_snow_kg_m2(wet) < wet.m_snow_kg_m2
    # Мороз забирает воду пор вместе с её снегом — сухой верх остаётся: половина воды
    # ушла, ушла и половина снега пропитанной части (п.9).
    half_kg_m2 = wet.m_water_kg_m2 / 2.0
    step = cover.freeze(wet, half_kg_m2 / RHO_ICE_KG_M3)
    assert step.column.m_water_kg_m2 == pytest.approx(wet.m_water_kg_m2 - half_kg_m2)
    assert step.column.m_snow_kg_m2 == pytest.approx(
        wet.m_snow_kg_m2 - cover.soaked_snow_kg_m2(wet) / 2.0
    )
    assert step.column.m_snow_kg_m2 > 0.9 * wet.m_snow_kg_m2
    # На открытой воде воды хватает на все поры: мокрым становится слой целиком —
    # вода стоит и снизу, и сверху, выше слоя подниматься ей некуда (п.9).
    in_water = cover.soaked(column, 0.0)
    assert in_water.m_water_kg_m2 == pytest.approx(cover.saturation_water_kg_m2(column))
    assert cover.soaked_h_m(in_water) == pytest.approx(cover.h_snow_m(in_water))


def test_capillary_wets_the_bottom_deeper_than_the_flood_level() -> None:
    """Капилляр тянет воду выше её уровня: мокр низ толщиной ``d + h_cap`` (1.8.E п.9).

    Вода встаёт над льдом на высоту осадки ``d``, но порами дело не кончается: выше
    уровня снег подсасывает её ещё на ``soak_capillary_m`` — тем сильнее, чем мельче
    поры (``h ≈ 2σ/(ρ_w·g·r)``, для снега это сантиметры). Пропитан поэтому не низ
    толщиной ``d``, а низ толщиной ``min(h_dry, d + h_cap)``
    (:meth:`SnowCover.soak_depth_m`): воды в порах ровно ``(ρ_slush − ρ_snow)·(d + h_cap)``,
    и с ней в лёд уходит снег всей этой части (п.9). Ноль — прежнее поведение: вода
    занимает поры только до своего уровня.
    """
    cover = SnowCover()
    age_s = cover.age_for_density(SETTLED_DENSITY_KG_M3)
    column = SnowColumn(m_snow_kg_m2=0.05 * SETTLED_DENSITY_KG_M3, age_s=age_s)
    h_ice_m = 0.10
    depth_m = cover.flood_depth_m(column, h_ice_m)
    pore_kg_m3 = DEFAULT_SLUSH_DENSITY_KG_M3 - SETTLED_DENSITY_KG_M3
    assert SnowParams().soak_capillary_m == DEFAULT_SOAK_CAPILLARY_M == 0.0  # прежнее
    dry = cover.soaked(column, h_ice_m)
    cap_m = 0.02
    capillary = SnowCover(SnowParams(soak_capillary_m=cap_m))
    soaked = capillary.soaked(column, h_ice_m)
    # Уровень воды тот же: его задают масса снега и лёд, а не поры.
    assert capillary.flood_depth_m(soaked, h_ice_m) == pytest.approx(depth_m)
    assert dry.m_water_kg_m2 == pytest.approx(pore_kg_m3 * depth_m)
    assert capillary.soak_depth_m(soaked, h_ice_m) == pytest.approx(depth_m + cap_m)
    assert soaked.m_water_kg_m2 == pytest.approx(pore_kg_m3 * (depth_m + cap_m))
    assert soaked.m_water_kg_m2 > dry.m_water_kg_m2  # воды пришло больше
    # Мокрого низа стало больше, и снега в нём — потому и в лёд уходит больше (п.9).
    assert capillary.soaked_h_m(soaked) == pytest.approx(depth_m + cap_m)  # садка = снежуре
    assert capillary.soaked_h_m(soaked) > cover.soaked_h_m(dry)
    assert capillary.soaked_snow_kg_m2(soaked) > cover.soaked_snow_kg_m2(dry)
    assert capillary.soaked_h_m(soaked) < capillary.h_snow_m(soaked)  # сухой верх остался
    # Выше кромки слоя капилляр не тянет: больше слоя не намокнуть — только целиком.
    deep = SnowCover(SnowParams(soak_capillary_m=1.0))
    whole = deep.soaked(column, h_ice_m)
    assert deep.soak_depth_m(whole, h_ice_m) == pytest.approx(deep.h_snow_m(column))
    assert whole.m_water_kg_m2 == pytest.approx(cover.saturation_water_kg_m2(column))
    assert deep.soaked_h_m(whole) == pytest.approx(deep.h_snow_m(whole))


def test_soaked_bottom_settles_and_the_layer_loses_thickness() -> None:
    """Пропитанный низ садится: воды столько же, а слой короче (1.8.E п.9).

    Намокший снег уминается водой: чем плотнее садится низ (``soak_settle_density_kg_m3``),
    тем меньше места занимают те же снег и вода — ``t = (снег + вода низа)/ρ_set``
    (:meth:`SnowCover.soaked_h_m`) вместо ``t_wet`` до осадки. Толщину слой теряет, а
    массу — нет: книга массы та же, ``h = (h_dry − t_wet) + t``. Садка, равная плотности
    снежуры, — прежнее поведение: низ занимает тот же объём, и пропитывание толщины не
    меняет.
    """
    settled_kg_m3 = 600.0
    assert DEFAULT_SOAK_SETTLE_DENSITY_KG_M3 == DEFAULT_SLUSH_DENSITY_KG_M3  # прежнее число
    fresh = SnowCover()
    settled = SnowCover(SnowParams(soak_settle_density_kg_m3=settled_kg_m3))
    column = SnowColumn(m_snow_kg_m2=15.0, age_s=0.0)  # свежий снег 100 кг/м³ → 15 см
    h_ice_m = 0.04
    dry = fresh.soaked(column, h_ice_m)
    wet = settled.soaked(column, h_ice_m)
    assert wet.m_water_kg_m2 == pytest.approx(dry.m_water_kg_m2)  # воды столько же
    assert wet.m_snow_kg_m2 == pytest.approx(dry.m_snow_kg_m2)  # и снега
    assert fresh.soaked_snow_kg_m2(dry) == pytest.approx(settled.soaked_snow_kg_m2(wet))
    assert settled.h_snow_m(wet) < fresh.h_snow_m(dry)  # а слой короче
    # Сел ровно мокрый низ: сухой верх над ним записан прежней упаковкой, фронт тот же.
    dry_wet_h = fresh.soaked_h_m(dry)
    wet_h = settled.soaked_h_m(wet)
    assert dry_wet_h == pytest.approx(fresh.soak_depth_m(dry, h_ice_m))
    assert settled.soak_depth_m(wet, h_ice_m) == pytest.approx(dry_wet_h)
    assert wet_h == pytest.approx(dry_wet_h * DEFAULT_SLUSH_DENSITY_KG_M3 / settled_kg_m3)
    assert fresh.h_snow_m(dry) - settled.h_snow_m(wet) == pytest.approx(dry_wet_h - wet_h)
    # Тепло идёт и через севший низ: путь короче, а кубометр его проводит лучше — R падает.
    assert settled.r_snow_m2k_w(wet) < fresh.r_snow_m2k_w(dry)
    # В лёд уходит вода пор вместе со своим снегом: воды столько же — и льда столько же.
    half_kg_m2 = wet.m_water_kg_m2 / 2.0
    assert settled.freeze(wet, half_kg_m2 / RHO_ICE_KG_M3).dh_ice_m == pytest.approx(
        fresh.freeze(dry, half_kg_m2 / RHO_ICE_KG_M3).dh_ice_m
    )


def test_column_from_water_measurement_comes_soaked() -> None:
    """Замер «льда нет» (``ice_thickness_m: 0``) заводит снежуру, а не снег на льду (1.6, п.9)."""
    cover = SnowCover()
    on_ice = cover.column_from_depth(0.03)
    on_water = cover.column_from_depth(0.03, on_water=True)
    assert on_ice.is_wet is False
    assert on_water.is_wet is True
    assert on_water.m_snow_kg_m2 == pytest.approx(on_ice.m_snow_kg_m2)  # снега столько же
    # Вода заняла поры: толщина замера осталась, а плотность у слоя уже плотность
    # снежуры — кубометр весит 450 кг, снег вместе с водой в порах (п.9).
    assert cover.h_snow_m(on_water) == pytest.approx(cover.h_snow_m(on_ice))
    assert cover.h_snow_m(on_water) == pytest.approx(0.03)
    assert (on_water.m_snow_kg_m2 + on_water.m_water_kg_m2) / cover.h_snow_m(
        on_water
    ) == pytest.approx(DEFAULT_SLUSH_DENSITY_KG_M3)
    assert on_water.m_water_kg_m2 > on_ice.m_water_kg_m2
    assert cover.r_snow_m2k_w(on_water) < cover.r_snow_m2k_w(on_ice)  # вода проводит лучше снега
    assert cover.column_from_depth(0.0, on_water=True).is_empty  # «льда нет и снега нет»


def test_column_from_slush_measurement_comes_soaked() -> None:
    """Поле ``slush`` заводит наблюдённый слой пропитанным водой — снежурой (1.6, п.9).

    Лёд под слоем есть (замер его не обнулял), но владелец увидел мокрый снег:
    наблюдение важнее критерия затопления (:meth:`SnowCover.floods`), поэтому слой
    заводится снежурой, а не сухим снегом. Толщина замера при этом остаётся: воду
    держат поры, а не место снега (п.9).
    """
    cover = SnowCover()
    dry = cover.column_from_depth(0.03)
    wet = cover.column_from_depth(0.03, slush=True)
    assert dry.is_wet is False
    assert wet.is_wet is True
    assert wet.m_snow_kg_m2 == pytest.approx(dry.m_snow_kg_m2)  # снега столько же
    assert cover.h_snow_m(wet) == pytest.approx(0.03)
    assert (wet.m_snow_kg_m2 + wet.m_water_kg_m2) / cover.h_snow_m(wet) == pytest.approx(
        DEFAULT_SLUSH_DENSITY_KG_M3
    )
    assert cover.r_snow_m2k_w(wet) < cover.r_snow_m2k_w(dry)  # вода в порах проводит лучше
    # Пропитывать нечего: нулевой слой снежурой не становится (п.9).
    assert cover.column_from_depth(0.0, slush=True).is_empty


def test_column_from_slush_depth_measurement_soaks_only_the_named_bottom() -> None:
    """``slush_depth_m`` мочит названный низ слоя, а верх оставляет сухим (1.6, ICE-132).

    Толщина наблюдения — толщина **всего** слоя, а не мокрой его части:
    ``{snow_depth_m: 0.08, slush_depth_m: 0.03}`` читается «восемь сантиметров снега,
    из них нижние три мокрые». Поэтому снега и толщины у такого замера столько же,
    сколько у сухого той же толщины, а воды — ровно на пропитанные сантиметры:
    ``(ρ_slush − ρ_snow)·d`` (:meth:`SnowCover.soaked_to_depth`), и обратно она
    читается толщиной мокрого низа (:meth:`SnowCover.soaked_h_m`). От пропитанного
    целиком (:meth:`SnowCover.soaked`) такой слой отличается именно ею, и это видно
    отчёту: изоляция (``R``) у него между сухим и мокрым целиком — тепло идёт через
    обе зоны (FR-21).
    """
    cover = SnowCover()
    pore_kg_m3 = DEFAULT_SLUSH_DENSITY_KG_M3 - DEFAULT_OBSERVED_DENSITY_KG_M3
    dry = cover.column_from_depth(0.08)
    partial = cover.column_from_depth(0.08, slush_depth_m=0.03)
    whole = cover.column_from_depth(0.08, slush=True)
    assert dry.is_wet is False
    assert partial.is_wet is True
    assert partial.m_snow_kg_m2 == pytest.approx(dry.m_snow_kg_m2)  # снега столько же
    assert cover.h_snow_m(partial) == pytest.approx(0.08)  # толщина — всего слоя
    assert partial.m_water_kg_m2 == pytest.approx(pore_kg_m3 * 0.03)
    assert cover.soaked_h_m(partial) == pytest.approx(0.03)  # мокрый низ — названный
    assert cover.soaked_h_m(whole) == pytest.approx(0.08)  # без толщины мокр весь слой
    assert cover.r_snow_m2k_w(whole) < cover.r_snow_m2k_w(partial) < cover.r_snow_m2k_w(dry)
    # Пропитывание одностороннее: вода уже в порах, и вторая такая же толщина её не множит.
    assert cover.soaked_to_depth(partial, 0.03) == partial
    # Глубже слоя вода не поднимается: пор больше, чем в слое есть, не бывает (п.9).
    assert cover.soaked_to_depth(partial, 0.5) == whole
    # Оба поля вместе не спорят: толщина называет низ, флаг говорит то же про слой.
    assert cover.column_from_depth(0.08, slush=True, slush_depth_m=0.03) == partial
    # Слой в воде пропитан целиком даже с названной толщиной низа: вода стоит и снизу,
    # и сверху (п.9). Конфиг такую пару отбивает, а слой всё равно читается однозначно.
    in_water = cover.column_from_depth(0.08, on_water=True, slush_depth_m=0.03)
    assert in_water == cover.column_from_depth(0.08, on_water=True)
    # Пропитывать нечего: нулевой слой мокрым не становится (п.9).
    assert cover.column_from_depth(0.0, slush_depth_m=0.03).is_empty


def test_accumulate_soaks_snow_that_floods_the_ice() -> None:
    """Час снегопада над тонким льдом пропитывает слой; без сведений о льде — нет (1.8.E п.9)."""
    cover = SnowCover()
    forcing = _hour(-10.0, snowfall=20.0)  # 20 кг/м² задавят 10 см льда (держит ≈ 8 кг/м²)
    assert cover.accumulate(SnowColumn(), forcing, HOUR, h_ice_m=0.10).column.is_wet is True
    assert cover.accumulate(SnowColumn(), forcing, HOUR, h_ice_m=0.50).column.is_wet is False
    # Толщина льда вызывающему не известна: слой ведётся сухим, а не выдуманной снежурой (P7).
    assert cover.accumulate(SnowColumn(), forcing, HOUR).column.is_wet is False


def test_warm_water_eats_the_snow_that_falls_into_it() -> None:
    """Снег в тёплой воде тает: не ложится слоем, а сходит (1.8.B, 1.8.E п.9).

    Сколько съесть, модель снега не решает сама — это говорит водный столб
    (:meth:`icewizard.onset.WaterColumn.melt_kg_m2`): вода с поверхности ест и свежий
    снегопад, и вчерашний слой. Масса часа видна вызывающему целиком (``fresh_kg_m2``),
    даже когда вода её растопила: по ней считается снегопад, который топит тонкий лёд (п.9).
    """
    cover = SnowCover()
    hour = _hour(1.0, snowfall=1.0)
    # Вода съела часть часа: в слое остаток, и он в воде — снежура (п.9).
    step = cover.accumulate(SnowColumn(), hour, HOUR, h_ice_m=0.0, water_melt_kg_m2=0.4)
    assert step.column.is_wet is True
    assert step.column.m_snow_kg_m2 == pytest.approx(0.6)
    assert step.melted_in_water_kg_m2 == pytest.approx(0.4)
    assert step.fresh_kg_m2 == pytest.approx(1.0)  # выпало всё, съедено — не всё
    # Запаса хватает на весь снегопад и на вчерашний слой: снега не остаётся вовсе.
    full = cover.accumulate(
        SnowColumn(m_snow_kg_m2=0.5), hour, HOUR, h_ice_m=0.0, water_melt_kg_m2=5.0
    )
    assert full.column.is_empty
    assert full.melted_in_water_kg_m2 == pytest.approx(1.5)
    # На льду вода не тратится: снег лежит на нём, и таяние ведёт энергия часа (п.5).
    on_ice = cover.accumulate(SnowColumn(), hour, HOUR, h_ice_m=0.10, water_melt_kg_m2=5.0)
    assert on_ice.column.m_snow_kg_m2 == pytest.approx(1.0)
    assert on_ice.melted_in_water_kg_m2 == pytest.approx(0.0)


def test_smothers_ice_needs_a_storm_and_warm_water() -> None:
    """Снегопад топит лёд четырьмя условиями сразу: затопление, тонкий лёд, порог, тёплая вода.

    Убери любое — и лёд остаётся: лёгкий снег только пропитывается (вода пор мёрзнет
    белым льдом, п.9), толстый лёд затопление переживает, а на морозе вода над утонувшим
    льдом мёрзнет сама. Воды не знаем (``water_temp_c`` = ``None``, столб 1.8.B не
    ведётся) — лёд не снимаем: судить не по чему (P7).
    """
    cover = SnowCover()
    column = SnowColumn(m_snow_kg_m2=10.0, age_s=TAU_S)  # 10 кг/м² задавят 3 см (держат 2.5)
    flooded = {"fresh_window_kg_m2": DEFAULT_STORM_FRESH_KG_M2, "water_temp_c": 1.0}
    assert cover.smothers_ice(column, 0.03, **flooded) is True
    assert cover.smothers_ice(column, 0.03, fresh_window_kg_m2=4.9, water_temp_c=1.0) is False
    assert cover.smothers_ice(column, 0.03, fresh_window_kg_m2=5.0, water_temp_c=0.0) is False
    assert cover.smothers_ice(column, 0.03, fresh_window_kg_m2=5.0) is False
    assert cover.smothers_ice(column, DEFAULT_SMOTHER_ICE_M, **flooded) is False
    assert cover.smothers_ice(column, 0.049, **flooded) is True  # тоньше порога — топит
    assert cover.smothers_ice(column, 0.0, **flooded) is False  # на воде льда нет: топить нечего
    assert cover.smothers_ice(SnowColumn(), 0.03, **flooded) is False  # и снега нет — тем более
    # Снежура выключена — выключено и затопление со снегопадом (``snow.slush: false``).
    assert SnowCover(SnowParams(slush=False)).smothers_ice(column, 0.03, **flooded) is False


def test_freeze_gives_slush_and_its_snow_to_the_ice() -> None:
    """Домёрзшая снежура уходит в лёд: вода пор, унесённый ею снег и остаток энергии (1.8.E п.9).

    Пока слой мокрый, рост снизу стоит: энергия часа уходит в поры, и в толщину
    идёт та же энергия — тем же счётом, что у голого льда, — плюс масса домёрзшего
    снега (ANALYSIS §5.5). Вода пор, став льдом, толщину прибавляет: белый лёд
    ведётся той же плотностью ``ρ_ice`` (п.9). Когда поровой воды не хватает на
    всю энергию, остаток идёт в лёд снизу, как обычно.
    """
    cover = SnowCover()
    wet = cover.soaked(SnowColumn(m_snow_kg_m2=1.0))
    dh_ice_m = 0.001
    budget_kg_m2 = dh_ice_m * RHO_ICE_KG_M3
    step = cover.freeze(wet, dh_ice_m)
    share = budget_kg_m2 / wet.m_water_kg_m2
    assert step.frozen_kg_m2 == pytest.approx(budget_kg_m2 + wet.m_snow_kg_m2 * share)
    assert step.dh_ice_m == pytest.approx(
        (budget_kg_m2 + wet.m_snow_kg_m2 * share) / RHO_ICE_KG_M3
    )
    # Вода пор стала льдом, а не пропала: без неё в толщину шло бы только ``snow_kg/ρ``.
    assert step.dh_ice_m > wet.m_snow_kg_m2 * share / RHO_ICE_KG_M3
    assert step.column.m_water_kg_m2 == pytest.approx(wet.m_water_kg_m2 - budget_kg_m2)
    assert step.column.m_snow_kg_m2 == pytest.approx(wet.m_snow_kg_m2 * (1.0 - share))
    # Энергии больше, чем воды в порах, — остаток идёт на лёд снизу, слой сходит целиком.
    deep_budget_kg_m2 = 0.01 * RHO_ICE_KG_M3
    deep = cover.freeze(wet, 0.01)
    assert deep.column.is_empty
    assert deep.frozen_kg_m2 == pytest.approx(wet.m_snow_kg_m2 + wet.m_water_kg_m2)
    assert deep.dh_ice_m == pytest.approx(
        (deep_budget_kg_m2 + wet.m_snow_kg_m2) / RHO_ICE_KG_M3
    )
    # Сухой слой мороз не трогает: снег идёт в лёд только через снежуру (п.9).
    dry = SnowColumn(m_snow_kg_m2=1.0)
    assert cover.freeze(dry, 0.01).column == dry
    assert cover.freeze(dry, 0.01).frozen_kg_m2 == pytest.approx(0.0)


def test_melt_takes_slush_water_with_it() -> None:
    """Таяние уносит и воду пор: талая вода стекает, а не остаётся прудом (1.8.E п.5, п.9)."""
    cover = SnowCover()
    wet = cover.soaked(SnowColumn(m_snow_kg_m2=4.0, age_s=TAU_S))
    step = cover.melt(wet, -0.001)
    share = 1.0 - step.melted_kg_m2 / wet.m_snow_kg_m2
    assert step.melted_kg_m2 == pytest.approx(0.001 * RHO_ICE_KG_M3)
    assert step.column.m_water_kg_m2 == pytest.approx(wet.m_water_kg_m2 * share)
    assert step.column.is_wet is True
    assert step.dh_ice_m == pytest.approx(0.0)  # снега хватило: лёд в этот час не тронут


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
    """Снег — самый сильный тормоз роста: с 5 см сухого снега прирост в разы меньше (1.8.E п.4).

    Снежура выключена: у сухого слоя нет воды пор, которая мёрзнет первой, поэтому
    виден чистый эффект теплоизоляции — тот же ориентир, что в 1.8.E п.4 (5 см снега
    при ρ ≈ 300 дают R ≈ 0.25 м²·К/Вт, как 0.56 м льда).
    """
    mass_kg_m2 = 0.05 * SnowCover().density_kg_m3(TAU_S)
    bare = integrate(_hours(24, -10.0), model="energy", init_state=ICE_10CM)
    snowed = integrate(
        _hours(24, -10.0),
        model="energy",
        init_state=IceState(h_ice_m=0.10, m_snow_kg_m2=mass_kg_m2),
        snow=SnowParams(slush=False),
    )
    bare_growth = bare.h_ice_m - ICE_10CM.h_ice_m
    snow_growth = snowed.h_ice_m - ICE_10CM.h_ice_m
    assert bare_growth > 0.0
    assert snow_growth < bare_growth / 3.0
    assert snowed.points[-1].m_snow_kg_m2 == pytest.approx(mass_kg_m2)
    assert snowed.points[-1].r_snow_m2k_w > 0.2


def test_slush_takes_the_hour_energy_into_its_pores() -> None:
    """Снежура: энергия часа уходит в поры и становится белым льдом (1.8.E п.9).

    Тот же слой из ``test_snow_slows_growth_almost_to_a_stop``, но пропитанный водой:
    вода пор мёрзнет первой и забирает энергию часа себе, поэтому рост снизу стоит
    (ANALYSIS §5.5). Голой воде снежура всё равно уступает — слой изолирует (п.4), —
    но у сухого слоя того же времени лёд тоньше, и не только из-за теплопроводности:
    у мокрого слоя энергия часа становится толщиной тем же счётом, что у голого льда,
    а у сухого она уходит в рост снизу против той же изоляции. Поровая вода потому
    не «отнимает» рост: она переносит его в свой белый лёд.
    """
    mass_kg_m2 = 0.05 * SnowCover().density_kg_m3(TAU_S)
    hours = _hours(24, -10.0)
    init = IceState(h_ice_m=0.10, m_snow_kg_m2=mass_kg_m2)
    bare = integrate(hours, model="energy", init_state=ICE_10CM)
    wet = integrate(hours, model="energy", init_state=init, snow=SnowParams())
    dry = integrate(hours, model="energy", init_state=init, snow=SnowParams(slush=False))
    assert wet.h_ice_m < bare.h_ice_m
    assert dry.h_ice_m < bare.h_ice_m
    assert wet.h_ice_m > dry.h_ice_m
    assert wet.slush_hours == 24
    assert wet.m_water_kg_m2 > 0.0
    assert 0.0 < wet.m_snow_kg_m2 < mass_kg_m2
    assert all(point.slush for point in wet.points)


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


def test_cold_snowfall_lays_a_looser_layer() -> None:
    """Тот же снегопад: холодный час даёт более лёгкий и толстый слой (density_from_weather)."""
    weather = SnowParams(density_from_weather=True)
    cold = integrate(
        _hours(6, -20.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=weather
    )
    mild = integrate(
        _hours(6, -1.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=weather
    )
    assert cold.m_snow_kg_m2 == pytest.approx(6.0)
    assert mild.m_snow_kg_m2 == pytest.approx(6.0)
    # −20 °C ложится при ≈68 кг/м³, −1 °C — при ≈103 кг/м³: холодный слой держит больше толщины.
    assert cold.h_snow_m > mild.h_snow_m
    assert cold.h_snow_m / mild.h_snow_m > 1.3
    # Без ключа оба снегопада дают один и тот же слой — прежние числа (P7).
    plain = SnowParams()
    cold_plain = integrate(
        _hours(6, -20.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=plain
    )
    mild_plain = integrate(
        _hours(6, -1.0, snowfall=1.0), model="energy", init_state=ICE_10CM, snow=plain
    )
    assert cold_plain.h_snow_m == pytest.approx(mild_plain.h_snow_m)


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


def test_snow_on_open_water_waits_for_the_frost() -> None:
    """Снег до ледостава: на воду он ложится снежурой и ждёт мороза (1.8.E п.5, п.9).

    Без снежуры (``snow.slush: false``) снега над открытой водой нет вовсе: он ложится
    только на лёд (п.5). Со снежурой слой остаётся в воде — он не «сходит вместе со
    льдом», которого под ним нет, — и первый мороз домораживает его в лёд (п.9).
    """
    hours = _hours(3, 2.0, snowfall=1.0) + _hours(12, -15.0, snowfall=1.0)
    series = integrate(hours, model="energy", snow=SnowParams())
    bare = integrate(hours, model="energy", snow=SnowParams(slush=False))
    assert bare.points[2].h_ice_m == pytest.approx(0.0)
    assert bare.points[2].m_snow_kg_m2 == pytest.approx(0.0)
    assert bare.points[2].h_snow_m == pytest.approx(0.0)
    assert series.points[2].h_ice_m == pytest.approx(0.0)  # льда под слоем нет
    assert series.points[2].m_snow_kg_m2 > 0.0  # а снежура в воде стоит
    assert series.points[2].m_water_kg_m2 > 0.0
    assert series.h_ice_m > 0.0  # мороз домораживает её в лёд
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


def test_melt_absorbed_by_snow_leaves_no_ice() -> None:
    """Снег съел всю энергию часа — прирост льда ровно ноль, без «льда» из шума (1.8.E п.5).

    Наивная сумма ``dh_ice + съеденная_масса/ρ`` оставляет пылинку в 1e-21 м: в состоянии
    она ничем не отличима от настоящего льда, и в следующих часах читается по ``h_ice > 0``
    — как будто снег лежит на льду, а не в воде (1.8.B), и тогда вода его не ест. Ноль
    здесь — часть контракта: прирост ровно ``0.0``, а не ±шум.
    """
    cover = SnowCover(SnowParams())
    dh_ice_m = -6.054156879626643e-05  # час, на котором наивная сумма даёт 6.776e-21 м
    demand_kg_m2 = -dh_ice_m * RHO_ICE_KG_M3
    assert dh_ice_m + min(demand_kg_m2, 1.0) / RHO_ICE_KG_M3 != 0.0  # «пылинка» есть
    step = cover.melt(SnowColumn(m_snow_kg_m2=1.0), dh_ice_m)
    assert step.dh_ice_m == 0.0
    assert step.column.m_snow_kg_m2 == pytest.approx(1.0 - demand_kg_m2)
    # Тонкому слою той же энергии не хватает: остаток идёт в лёд (снег тает первым, п.5).
    thin = cover.melt(SnowColumn(m_snow_kg_m2=0.01), dh_ice_m)
    assert thin.dh_ice_m == pytest.approx(dh_ice_m + 0.01 / RHO_ICE_KG_M3)
    assert thin.dh_ice_m < 0.0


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
    """Сезон: на тонком льду снег топит лёд и мёрзнет в лёд, потом копится, а оттепель съедает его.

    Первые часы мороза лёд ещё тоньше, чем нужно, чтобы удержать снег: слой топит
    его, вода встаёт в порах снизу, и мороз часа забирает её в лёд вместе с её снегом
    (п.9) — первый час от 0.3 кг/м² снега не оставляет ничего. Пропитанным при этом
    выходит только низ слоя, а верх остаётся сухим: пока слой тяжелее ноши, в снежуру
    записываются все такие часы, а не один час затопления, — вода над льдом держится,
    и низ пропитывается заново. Таких часов двадцать три: с 12-го по 34-й — до конца
    снегопада (он кончается на 24-м часу) и ещё десять часов, пока мороз ест
    пропитанный низ и слой не сравняется с ношей (п.9, ANALYSIS §5.5). Дальше лёд
    толще, энергии часа меньше, и слой начинает копиться (п.4): за сутки он набирает
    4.2 кг/м² из 7.2 выпавших — остальное ушло белым льдом. В оттепель он тает первым:
    в эти часы лёд не меняется вовсе (п.5).
    """
    frost = _hours(24, -15.0, snowfall=0.3)
    thaw = _hours(48, 8.0, cloud_fraction=1.0)
    series = integrate(frost + thaw, model="energy", snow=SnowParams())
    assert series.points[23].h_ice_m > 0.0
    assert series.points[0].m_snow_kg_m2 == pytest.approx(0.0)  # первый час весь ушёл в лёд
    # Снежура стоит, пока слой тяжелее ноши льда: часы 12…34, а не один час затопления.
    assert series.slush_hours == 23
    assert [point.index for point in series.points if point.slush] == list(range(12, 35))
    # Слой копится, но остаётся тонким: за сутки выпало 7.2 кг/м², а в слое 4.2 —
    # пропитанный низ мороз унёс в лёд вместе с его снегом (п.9).
    assert 0.0 < series.max_h_snow_m < 0.05
    assert series.points[23].m_snow_kg_m2 == pytest.approx(4.2, abs=0.1)
    assert series.points[23].m_snow_kg_m2 < 0.3 * 24
    assert series.snow_uncertain_hours == 0
    # Оттепель: пока есть снег, вся энергия часа уходит в него и лёд стоит (п.5).
    snow_fed = [point for point in series.points[24:] if point.m_snow_kg_m2 > 0.0]
    assert all(point.dh_ice_m == 0.0 for point in snow_fed)
    assert all(point.h_ice_m == series.points[23].h_ice_m for point in snow_fed)
    # Слой мороз докопил до 2.1 кг/м², и оттепель съедает его за считанные часы: часовая
    # энергия при +8 °C — это меньше килограмма снега, а не весь слой сразу. Сколько
    # именно часов — зависит от плотности слоя (чем старше слой, тем он тоньше и тем
    # меньше изолирует), поэтому здесь важно, что часов немного и слой уходит целиком.
    assert 1 <= len(snow_fed) <= 12
    assert series.points[24 + len(snow_fed)].m_snow_kg_m2 == pytest.approx(0.0)
    assert series.h_snow_m == pytest.approx(0.0)
    assert series.m_snow_kg_m2 == pytest.approx(0.0)
    assert series.h_ice_m < series.points[23].h_ice_m


# --- Сдувание снега ветром (1.8.E п.10, ICE-133) -----------------------------


def test_wind_blow_takes_loose_fresh_snow() -> None:
    """Свежий рыхлый снег уносится ветром: доля за час, остаток массы и высота сноса (1.8.E п.10).

    При 10 м/с и пороге 6 м/с доля равна ``rate·(V − порог)·loose``: скорость уноса
    0.1 (1/(м/с·ч)) даёт 0.4 за час, а рыхлость свежего слоя (100 из 250 кг/м³) — 0.6,
    то есть час уносит 0.24 массы, и 1 кг/м² становится 0.76. Унесённая масса видна
    итогом шага (``blown_kg_m2``), а её высота — по плотности слоя того же часа:
    слой не старел, поэтому 0.24 кг/м² стоят 0.24 см.
    """
    cover = SnowCover(SnowParams(wind_blow=True))
    loose = 1.0 - DEFAULT_DENSITY_NEW_KG_M3 / DEFAULT_WIND_BLOW_DENSITY_KG_M3
    share = DEFAULT_WIND_BLOW_RATE_PER_MS * (10.0 - DEFAULT_WIND_BLOW_THRESHOLD_MS) * loose
    fresh = SnowColumn(m_snow_kg_m2=1.0)
    assert cover.blown_share(fresh, 10.0, HOUR) == pytest.approx(share)
    blown = cover.wind_blow(fresh, _hour(-10.0, wind_ms=10.0), HOUR)
    assert blown.column.m_snow_kg_m2 == pytest.approx(1.0 - share)
    assert blown.column.age_s == fresh.age_s  # сносим массу, но слой не старим
    assert blown.blown_kg_m2 == pytest.approx(share)
    assert cover.blown_h_m(blown.column, blown.blown_kg_m2) == pytest.approx(
        share / DEFAULT_DENSITY_NEW_KG_M3
    )
    # Чем ближе ветер к порогу, тем меньше унос: доля растёт со скоростью (п.10).
    assert cover.blown_share(fresh, 7.0, HOUR) < share


def test_wind_blow_below_threshold_keeps_snow() -> None:
    """Ниже порога ветер снег не трогает: доля нулевая, слой цел (1.8.E п.10)."""
    cover = SnowCover(SnowParams(wind_blow=True))
    fresh = SnowColumn(m_snow_kg_m2=1.0)
    assert cover.blown_share(fresh, DEFAULT_WIND_BLOW_THRESHOLD_MS, HOUR) == 0.0
    blown = cover.wind_blow(fresh, _hour(-10.0, wind_ms=4.0), HOUR)
    assert blown.column is fresh
    assert blown.blown_kg_m2 == 0.0


def test_wind_blow_leaves_settled_snow() -> None:
    """Слежавшийся снег ветер не уносит: рыхлость падает до нуля к ρ_blow (п.10).

    Возраст ``τ·ln2`` доводит плотность ровно до ``wind_blow_density_kg_m3`` (половина
    пути от свежей к предельной), и рыхлость ``1 − ρ/ρ_blow`` обращается в ноль.
    """
    cover = SnowCover(SnowParams(wind_blow=True))
    settled = SnowColumn(m_snow_kg_m2=1.0, age_s=math.log(2.0) * TAU_S)
    assert cover.density_kg_m3(settled.age_s) == pytest.approx(DEFAULT_WIND_BLOW_DENSITY_KG_M3)
    assert cover.blown_share(settled, 20.0, HOUR) == 0.0
    blown = cover.wind_blow(settled, _hour(-10.0, wind_ms=20.0), HOUR)
    assert blown.column is settled
    assert blown.blown_kg_m2 == 0.0


def test_wind_blow_ignores_wet_snow() -> None:
    """Снежуру ветер не сносит: мокрый низ слоя «якорит» его (1.8.E п.10)."""
    cover = SnowCover(SnowParams(wind_blow=True, observed_density_kg_m3=SETTLED_DENSITY_KG_M3))
    wet = cover.soaked(cover.column_from_depth(0.03), 0.10)
    assert wet.is_wet is True
    assert cover.blown_share(wet, 20.0, HOUR) == 0.0
    blown = cover.wind_blow(wet, _hour(-10.0, wind_ms=20.0), HOUR)
    assert blown.column is wet
    assert blown.blown_kg_m2 == 0.0


def test_wind_blow_disabled_is_noop() -> None:
    """``snow.wind_blow: false`` — прежнее поведение: слой не теряет массу (P7)."""
    cover = SnowCover()  # по умолчанию выключено
    fresh = SnowColumn(m_snow_kg_m2=1.0)
    assert cover.blown_share(fresh, 20.0, HOUR) == 0.0
    blown = cover.wind_blow(fresh, _hour(-10.0, wind_ms=20.0), HOUR)
    assert blown.column is fresh
    assert blown.blown_kg_m2 == 0.0


def test_wind_blow_missing_wind_reads_as_calm() -> None:
    """Пропуск ветра (``None``) читается штилём: сноса нет, слой остаётся (P7)."""
    cover = SnowCover(SnowParams(wind_blow=True))
    fresh = SnowColumn(m_snow_kg_m2=1.0)
    blown = cover.wind_blow(fresh, _hour(-10.0, wind_ms=None), HOUR)
    assert blown.column is fresh
    assert blown.blown_kg_m2 == 0.0


def test_wind_blow_height_of_an_empty_mass_is_zero() -> None:
    """Высоты у нулевой массы нет: часу без сноса нечего показывать (P7)."""
    cover = SnowCover(SnowParams(wind_blow=True))
    fresh = SnowColumn(m_snow_kg_m2=1.0)
    assert cover.blown_h_m(fresh, 0.0) == 0.0


def test_wind_blow_thins_snow_in_a_series() -> None:
    """В ряду снос стоит до чтения изоляции: снег тоньше, а лёд под ним толще (п.10).

    Оба ряда идут на одном ветре (10 м/с), поэтому ``h_eff(V)`` у них один; разница —
    только в сносе. Ветреный ряд теряет снег (п.10), значит меньше изолирует и растёт
    бодрее штилевого (п.4).
    """
    hours = _hours(12, -10.0, snowfall=0.5, wind_ms=10.0)
    blown = integrate(
        hours, model="energy", init_state=ICE_10CM, snow=SnowParams(wind_blow=True)
    )
    kept = integrate(
        hours, model="energy", init_state=ICE_10CM, snow=SnowParams(wind_blow=False)
    )
    assert blown.m_snow_kg_m2 < kept.m_snow_kg_m2
    assert blown.h_snow_m < kept.h_snow_m
    assert blown.h_ice_m > kept.h_ice_m


