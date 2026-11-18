"""Проверки единиц измерения и переводов (ядро работает только в СИ)."""

from __future__ import annotations

import pytest
from icewizard.units import (
    MM_PER_HOUR_TO_M_PER_S,
    atdd_k_s,
    celsius_to_fahrenheit,
    cloud_fraction_to_percent,
    cloud_percent_to_fraction,
    fahrenheit_to_celsius,
    fdd_from_hourly_temps,
    fdd_k_s,
    k_s_to_c_day,
    m_to_cm,
    m_to_mm,
    mm_to_m,
    mph_to_ms,
    ms_to_mph,
)


def test_fahrenheit_celsius() -> None:
    """Точка замерзания и перевод из таблицы Åjne (16 °F)."""
    assert fahrenheit_to_celsius(32.0) == pytest.approx(0.0)
    assert celsius_to_fahrenheit(0.0) == pytest.approx(32.0)
    assert fahrenheit_to_celsius(16.0) == pytest.approx((16 - 32) * 5 / 9)


def test_speed_roundtrip() -> None:
    """Коэффициент MPH_TO_MS первоисточника воспроизводится в обе стороны."""
    assert mph_to_ms(10.0) == pytest.approx(4.47, rel=1e-12)
    assert ms_to_mph(4.47) == pytest.approx(10.0, rel=1e-12)


def test_length_roundtrip() -> None:
    """мм → м → мм и см → м → см."""
    assert m_to_mm(mm_to_m(85.0)) == pytest.approx(85.0)
    assert m_to_cm(0.05) == pytest.approx(5.0)


def test_cloud_fraction_range() -> None:
    """Облачность: доля ↔ проценты, выход за диапазон — ошибка."""
    assert cloud_percent_to_fraction(50.0) == pytest.approx(0.5)
    assert cloud_fraction_to_percent(0.25) == pytest.approx(25.0)
    with pytest.raises(ValueError):
        cloud_percent_to_fraction(120.0)


def test_mm_per_hour_conversion_factor() -> None:
    """1 мм/ч = 1e-3/3600 м/с — множитель перехода «эмпирика → СИ»."""
    assert MM_PER_HOUR_TO_M_PER_S == pytest.approx(1e-3 / 3600.0, rel=1e-15)


def test_degree_days() -> None:
    """FDD/ATDD: сутки с постоянной −10 °C дают 10 °C·сут."""
    assert fdd_from_hourly_temps([-10.0] * 24) == pytest.approx(10.0)
    assert k_s_to_c_day(fdd_k_s([-10.0] * 24)) == pytest.approx(10.0)
    assert k_s_to_c_day(atdd_k_s([5.0] * 24)) == pytest.approx(5.0)
    assert fdd_k_s([5.0] * 24) == pytest.approx(0.0)
