"""Эталонные значения первоисточников (ICE-22): таблица Åjne, примеры lakeice.org,
Стефан и Эштон. Те же числа воспроизводит ``icewizard selfcheck``.
"""

from __future__ import annotations

import pytest
from icewizard.models.ajne import (
    AJNE_WIND_COEF_MM_PER_H_C_MPH,
    growth_mm,
    rate_mm_per_hour,
    terms_mm_per_hour,
)
from icewizard.models.ashton import h_ia_from_wind
from icewizard.models.ashton import thickness_m as ashton_thickness_m
from icewizard.models.stefan import thickness_m as stefan_thickness_m
from icewizard.units import MM_PER_INCH, MPH_TO_MS, fahrenheit_to_celsius, fdd_from_hourly_temps

FDD_15F_C_DAY = 15.0 / 1.8
IN_PER_M = 1.0 / 0.0254


def test_ajne_table_row_temperature() -> None:
    """Строка 9 таблицы Åjne: 16 °F = −8.888… °C."""
    assert fahrenheit_to_celsius(16) == pytest.approx(-8.88888888888889, abs=1e-12)


def test_ajne_table_row_rate() -> None:
    """Скорость роста: 16 °F, 3 mph, ясно → 1.67777777777778 мм/ч."""
    assert rate_mm_per_hour(fahrenheit_to_celsius(16), 3, 0) == pytest.approx(
        1.67777777777778, abs=1e-12
    )


def test_ajne_table_row_growth_mm() -> None:
    """Прирост за 12 ч → 20.1333333333333 мм."""
    assert growth_mm(fahrenheit_to_celsius(16), 3, 0, 12) == pytest.approx(
        20.1333333333333, abs=1e-9
    )


def test_ajne_table_row_growth_inches() -> None:
    """Прирост за 12 ч → 0.792650918635171 дюйма."""
    growth_in = growth_mm(fahrenheit_to_celsius(16), 3, 0, 12) / MM_PER_INCH
    assert growth_in == pytest.approx(0.792650918635171, abs=1e-12)


def test_ajne_term_shares() -> None:
    """Доли слагаемых температуры, ветра и излучения из таблицы Åjne."""
    temp_term, wind_term, sky_term = terms_mm_per_hour(fahrenheit_to_celsius(16), 3, 0)
    rate = temp_term + wind_term + sky_term
    assert temp_term / rate == pytest.approx(0.264900662251656, abs=1e-12)
    assert wind_term / rate == pytest.approx(0.317880794701987, abs=1e-12)
    assert sky_term / rate == pytest.approx(0.417218543046358, abs=1e-12)


def test_ajne_wind_coefficient_for_ms() -> None:
    """0.02 mph-коэффициент, пересчитанный на м/с, равен 0.0447427293064877."""
    assert AJNE_WIND_COEF_MM_PER_H_C_MPH / MPH_TO_MS == pytest.approx(
        0.0447427293064877, abs=1e-12
    )


def test_ajne_mp_h_trap_for_ms_input() -> None:
    """Ловушка единиц: 27 °F, 10 м/с, облачно, 12 ч → 0.65 in, а не 1/3 in."""
    grew_in = growth_mm(fahrenheit_to_celsius(27), 10, 100, 12, "m/s") / MM_PER_INCH
    assert grew_in == pytest.approx(0.647, abs=0.01)


def test_stefan_15fdd_alpha_one() -> None:
    """Стефан, α = 1.0: 15 FDD → около 4.0 in («1 дюйм на 15 FDD» — верхняя оценка)."""
    assert stefan_thickness_m(FDD_15F_C_DAY, 24, 1.0) * IN_PER_M == pytest.approx(4.0, abs=0.05)


def test_stefan_15fdd_alpha_default() -> None:
    """Стефан, α = 0.6 (Ashton 1989) → около 2.4 in."""
    assert stefan_thickness_m(FDD_15F_C_DAY, 24, 0.6) * IN_PER_M == pytest.approx(2.42, abs=0.05)


def test_ashton_increment_15fdd() -> None:
    """Эштон: лёд 2.00 in + 15 FDD при H_ia = 20 → прирост 1.17 in."""
    h0_m = 2 * 0.0254
    increment_in = (ashton_thickness_m(FDD_15F_C_DAY, 24, 20.0, h0_m) - h0_m) * IN_PER_M
    assert increment_in == pytest.approx(1.17, abs=0.02)


def test_ashton_article_example() -> None:
    """Пример статьи: лёд 2 in, среднее 10 °F двое суток, H_ia = 20 → около 5 in."""
    h0_m = 2 * 0.0254
    delta_10f = -fahrenheit_to_celsius(10)
    assert ashton_thickness_m(delta_10f, 48, 20.0, h0_m) * IN_PER_M == pytest.approx(
        5.02, abs=0.03
    )


def test_ashton_thin_ice_has_finite_rate() -> None:
    """Эштон: у тонкого льда конечная скорость роста (−10 °C, 1 ч → ≈2.33 мм)."""
    assert ashton_thickness_m(10.0, 1.0, 20.0) * 1000.0 == pytest.approx(2.33, abs=0.02)


def test_ashton_wind_dependent_h_ia() -> None:
    """H_ia = 4.6 + 2·V: при 6.7 м/с → 18 Вт/(м²·К)."""
    assert h_ia_from_wind(6.7) == pytest.approx(18.0, abs=1e-12)


def test_fdd_from_hourly_series() -> None:
    """FDD: сутки с постоянной −10 °C → 10 °C·сут."""
    assert fdd_from_hourly_temps([-10.0] * 24) == pytest.approx(10.0, abs=1e-12)


def test_ajne_examples_stay_in_reported_range() -> None:
    """Числовые примеры lakeice.org (все — про mph) дают заявленные значения."""
    calm_clear_in = growth_mm(fahrenheit_to_celsius(32), 0, 0, 12) / MM_PER_INCH
    cold_overcast_in = growth_mm(fahrenheit_to_celsius(7), 0, 100, 12) / MM_PER_INCH
    windy_in = growth_mm(fahrenheit_to_celsius(15), 15, 0, 12) / MM_PER_INCH
    assert calm_clear_in == pytest.approx(0.331, abs=0.02)
    assert cold_overcast_in == pytest.approx(0.331, abs=0.02)
    assert windy_in == pytest.approx(1.892, abs=0.03)
