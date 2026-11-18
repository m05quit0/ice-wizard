"""Проверки таяния льда (1.8.D, FR-17).

Ядро ``energy`` тает тем же уравнением, что и растёт (решения Q14/Q15), поэтому
отдельной «модели таяния» нет: ``melt.model: conductive`` — та же цепь с обратным
знаком, ``degree_day`` — линейная модель по ATDD для пресетов ``stefan``/``ashton``/
``ajne`` (у них жёсткий гейт ``T_air ≥ 0 → роста нет``), ``none`` — отладка.
Числа 20.2 / 36.2 / 48.9 Вт/м² при +5 °C (ясно / 50 % / 90 %) — из 1.8.D.
"""

from __future__ import annotations

import pytest
from icewizard.melt import (
    ConductiveMelt,
    DegreeDayMelt,
    MeltAwareModel,
    MeltParams,
    UnknownMeltError,
    create_melt,
    wrap_with_melt,
)
from icewizard.models import AjneModel, EnergyModel, StefanModel
from icewizard.models.base import Forcing, IceState
from icewizard.state import integrate
from icewizard.units import SECONDS_PER_HOUR, m_to_mm

HOUR = SECONDS_PER_HOUR
ICE_10CM = IceState(h_ice_m=0.10)


def _hour(temp_c: float | None, wind_ms: float = 4.0, cloud_fraction: float = 0.0) -> Forcing:
    """Час погоды: по умолчанию 4 м/с и ясное небо (те же условия, что в 1.8.D)."""
    return Forcing(temp_c=temp_c, wind_ms=wind_ms, cloud_fraction=cloud_fraction)


def _hours(count: int, temp_c: float, cloud_fraction: float = 0.5) -> list[Forcing]:
    return [_hour(temp_c, cloud_fraction=cloud_fraction) for _ in range(count)]


# --- Ядро: таяние — то же уравнение с обратным знаком (решения Q14/Q15) -------


def test_melt_fluxes_match_section_1_8_d() -> None:
    """+5 °C, 4 м/с, лёд 10 см: 20.2 / 36.2 / 48.9 Вт/м² (1.8.D, решение Q15)."""
    energy = EnergyModel()
    clear = energy.step(ICE_10CM, _hour(5.0, 4.0, 0.0), HOUR)
    half = energy.step(ICE_10CM, _hour(5.0, 4.0, 0.5), HOUR)
    cloudy = energy.step(ICE_10CM, _hour(5.0, 4.0, 0.9), HOUR)
    assert clear.q_w_m2 == pytest.approx(20.24, abs=0.05)
    assert half.q_w_m2 == pytest.approx(36.17, abs=0.05)
    assert cloudy.q_w_m2 == pytest.approx(48.91, abs=0.05)
    assert m_to_mm(-clear.dh_ice_m) == pytest.approx(0.238, abs=0.001)
    assert cloudy.dh_ice_m / clear.dh_ice_m == pytest.approx(2.42, rel=0.01)
    assert not clear.growing


def test_zero_degrees_does_not_melt() -> None:
    """При 0 °C лёд не убывает (A-5): поток направлен вверх, идёт медленный рост."""
    series = integrate(_hours(48, 0.0), model="energy", init_state=ICE_10CM)
    assert series.h_ice_m > ICE_10CM.h_ice_m
    assert all(point.growing for point in series.points)


def test_conductive_melt_of_preset_equals_core_flux() -> None:
    """Ветвь ``conductive`` у пресета совпадает с потоком ядра (решение Q15)."""
    forcing = _hour(5.0, 4.0, 0.5)
    growth = AjneModel().step(ICE_10CM, forcing, HOUR)
    melted = ConductiveMelt().melt_step(ICE_10CM, forcing, HOUR, growth)
    assert melted is not None
    assert melted.q_w_m2 == pytest.approx(EnergyModel().step(ICE_10CM, forcing, HOUR).q_w_m2)
    assert melted.dh_ice_m < 0.0


def test_conductive_melt_does_not_double_count_core() -> None:
    """Ядро тает само: обёртка ``energy+conductive`` не меняет числа (метка в имени)."""
    forcing = _hours(24, 5.0, cloud_fraction=0.5)
    plain = integrate(forcing, model="energy", init_state=ICE_10CM)
    wrapped = integrate(forcing, model="energy", init_state=ICE_10CM, melt=MeltParams())
    assert wrapped.model == "energy+conductive"
    assert wrapped.h_ice_m == pytest.approx(plain.h_ice_m)
    assert wrapped.h_ice_m < ICE_10CM.h_ice_m


# --- Градусо-сутки тепла: модель 1.8.D для пресетов ---------------------------


def test_degree_day_melt_with_preset() -> None:
    """``degree_day`` на пресете: сутки при +5 °C дают 0.025 м (5 мм на 1 °C·сут)."""
    series = integrate(
        _hours(24, 5.0),
        model="stefan",
        init_state=ICE_10CM,
        melt=MeltParams(model="degree_day"),
    )
    assert series.model == "stefan+degree_day"
    assert series.h_ice_m == pytest.approx(0.10 - 0.025, abs=1e-9)
    assert all(not point.growing and point.q_w_m2 > 0.0 for point in series.points)


def test_degree_day_skips_frost_and_zero() -> None:
    """Мороз и ровно 0 °C таяния не дают: градусо-сутки тепла нулевые."""
    melt = DegreeDayMelt()
    for temp_c in (-10.0, 0.0):
        forcing = _hour(temp_c)
        growth = EnergyModel().step(ICE_10CM, forcing, HOUR)
        assert melt.melt_step(ICE_10CM, forcing, HOUR, growth) is None


def test_degree_day_ice_floor() -> None:
    """Лёд обнуляется, а не уходит в минус: приращение усекается до ``−h_ice`` (1.8.D)."""
    series = integrate(
        _hours(24, 30.0),
        model="stefan",
        init_state=ICE_10CM,
        melt=MeltParams(model="degree_day"),
    )
    assert series.h_ice_m == pytest.approx(0.0)
    assert not series.has_ice
    assert all(point.h_ice_m >= 0.0 for point in series.points)


def test_none_melt_keeps_preset_frozen() -> None:
    """``melt.model: none`` — пресет остаётся табличной формулой (метка в имени)."""
    series = integrate(
        _hours(24, 5.0), model="ajne", init_state=ICE_10CM, melt=MeltParams(model="none")
    )
    assert series.model == "ajne+none"
    assert series.h_ice_m == pytest.approx(ICE_10CM.h_ice_m)


# --- Общие свойства модуля ---------------------------------------------------


def test_melt_ignores_gap_hour() -> None:
    """Пропуск часа не тает и не считается за ноль (P7)."""
    forcing = _hour(None)
    growth = EnergyModel().step(ICE_10CM, forcing, HOUR)
    assert growth.gap
    assert ConductiveMelt().melt_step(ICE_10CM, forcing, HOUR, growth) is None
    assert DegreeDayMelt().melt_step(ICE_10CM, forcing, HOUR, growth) is None


def test_create_melt_registry() -> None:
    """Реестр видов таяния: сборка по имени и по параметрам, неизвестный вид — ошибка."""
    assert create_melt().name == "conductive"
    assert create_melt("none").name == "none"
    assert create_melt(MeltParams(model="degree_day")).name == "degree_day"
    with pytest.raises(UnknownMeltError):
        create_melt("solar")


def test_melt_aware_model_name() -> None:
    """Имя обёртки складывается из имени роста и вида таяния (видно в отчёте)."""
    model: MeltAwareModel = wrap_with_melt(StefanModel(), "degree_day")
    assert model.name == "stefan+degree_day"
    assert isinstance(create_melt("conductive"), ConductiveMelt)
