"""Внутренняя проверка эталонов: ``icewizard selfcheck``.

Команда воспроизводит 31 число из первоисточников (официальная таблица Åjne,
числовые примеры lakeice.org, Ashton 1989, вывод СИ-констант из коэффициентов Åjne)
на функциях пакета — то же, что делает исполняемая сверка ``tools/verify_sources.py``,
но без ссылок на внутренние документы проекта. Возврат: ``0`` — все эталоны сошлись,
``1`` — есть расхождения.
"""

from __future__ import annotations

import sys
from typing import TextIO

from .models.ajne import (
    AJNE_WIND_COEF_MM_PER_H_C_MPH,
    ENERGY_CONDUCTANCE_BASE_W_M2K,
    ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS,
    ENERGY_RADIATIVE_CLEAR_SKY_W_M2,
    growth_mm,
    radiative_loss_w_m2,
    rate_mm_per_hour,
    surface_conductance_w_m2k,
    terms_mm_per_hour,
    wind_for_conductance_w_m2k,
)
from .models.ashton import h_ia_from_wind
from .models.ashton import thickness_m as ashton_thickness_m
from .models.stefan import thickness_m as stefan_thickness_m
from .units import (
    MM_PER_INCH,
    MPH_TO_MS,
    SIGMA_W_M2_K4,
    T0_K,
    fahrenheit_to_celsius,
    fdd_from_hourly_temps,
)


class SelfCheckReport:
    """Накопитель строк ``[OK]``/``[FAIL]`` и счётчиков проверок."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.checked = 0
        self.failed = 0

    def _row(self, ok: bool, label: str, detail: str) -> None:
        self.checked += 1
        if not ok:
            self.failed += 1
        mark = "[OK]  " if ok else "[FAIL]"
        print(f"{mark} {label:<58} {detail}", file=self.stream)

    def section(self, title: str) -> None:
        """Печать заголовка раздела проверок."""
        print(f"\n{title}", file=self.stream)

    def exact(self, label: str, actual: float, expected: float, tol: float = 1e-9) -> None:
        """Проверка точного равенства (с допуском ``tol``)."""
        ok = abs(actual - expected) <= tol
        self._row(ok, label, f"получено {actual:.12g}, ожидалось {expected:.12g}")

    def between(self, label: str, actual: float, low: float, high: float) -> None:
        """Проверка попадания в диапазон ``[low, high]``."""
        ok = low <= actual <= high
        self._row(ok, label, f"получено {actual:.6g}, ожидался диапазон [{low:.6g}, {high:.6g}]")


def _section_1_ajne_table(rep: SelfCheckReport) -> None:
    rep.section("== 1. Таблица Åjne, строка 9: 16 °F, 3 mph, ясно, 12 ч ==")
    temp_c = fahrenheit_to_celsius(16)
    rep.exact("температура −8.888… °C", temp_c, (16 - 32) * 5 / 9)
    rep.exact("скорость роста, мм/ч", rate_mm_per_hour(temp_c, 3, 0), 1.67777777777778)
    rep.exact("прирост за 12 ч, мм", growth_mm(temp_c, 3, 0, 12), 20.1333333333333)
    rep.exact(
        "прирост за 12 ч, дюймы",
        growth_mm(temp_c, 3, 0, 12) / MM_PER_INCH,
        0.792650918635171,
        1e-12,
    )
    temp_term, wind_term, sky_term = terms_mm_per_hour(temp_c, 3, 0)
    rate = temp_term + wind_term + sky_term
    rep.exact("вклад температуры, доля", temp_term / rate, 0.264900662251656, 1e-12)
    rep.exact("вклад ветра, доля", wind_term / rate, 0.317880794701987, 1e-12)
    rep.exact("вклад излучения, доля", sky_term / rate, 0.417218543046358, 1e-12)


def _section_2_lakeice_examples(rep: SelfCheckReport) -> None:
    rep.section("== 2. Числовые примеры из статьи-первоисточника (все — про mph) ==")
    rep.between(
        "32 °F, штиль, ясно, 12 ч → «около 1/3 in»",
        growth_mm(fahrenheit_to_celsius(32), 0, 0, 12) / MM_PER_INCH,
        0.31,
        0.35,
    )
    rep.between(
        "7 °F, штиль, облачно, 12 ч → «1/3 in»",
        growth_mm(fahrenheit_to_celsius(7), 0, 100, 12) / MM_PER_INCH,
        0.31,
        0.35,
    )
    rep.between(
        "27 °F, 10 mph, облачно, 12 ч → «1/3 in»",
        growth_mm(fahrenheit_to_celsius(27), 10, 100, 12) / MM_PER_INCH,
        0.31,
        0.35,
    )
    rep.between(
        "15 °F, 15 mph, ясно, 12 ч → «около 1.8 in»",
        growth_mm(fahrenheit_to_celsius(15), 15, 0, 12) / MM_PER_INCH,
        1.70,
        1.90,
    )
    rep.between(
        "ловушка единиц: 27 °F, 10 м/с → 0.65 in, а не 1/3 in",
        growth_mm(fahrenheit_to_celsius(27), 10, 100, 12, "m/s") / MM_PER_INCH,
        0.60,
        0.70,
    )
    rep.exact("эквивалентный коэффициент для м/с", AJNE_WIND_COEF_MM_PER_H_C_MPH / MPH_TO_MS,
              0.0447427293064877, 1e-12)


def _section_3_stefan(rep: SelfCheckReport) -> None:
    rep.section("== 3. Стефан: правило «1 дюйм на 15 FDD» и переоценка тонкого льда ==")
    delta_c = 15.0 / 1.8
    rep.between(
        "alpha=1.0, 15 FDD от нуля → 4.0 in",
        stefan_thickness_m(delta_c, 24, 1.0) / 0.0254,
        3.9,
        4.1,
    )
    rep.between(
        "alpha=0.7, 15 FDD от нуля → 2.8 in",
        stefan_thickness_m(delta_c, 24, 0.7) / 0.0254,
        2.7,
        2.9,
    )
    rep.between(
        "alpha=0.5, 15 FDD от нуля → 2.0 in",
        stefan_thickness_m(delta_c, 24, 0.5) / 0.0254,
        1.9,
        2.1,
    )


def _section_4_ashton_increment(rep: SelfCheckReport) -> None:
    rep.section("== 4. Эштон: «около 1 дюйма на 15 FDD» (лёд 2 in, H_ia = 20) ==")
    h0_m = 2 * 0.0254
    delta_c = 15.0 / 1.8
    rep.between(
        "2.00 in + 15 FDD → 3.17 in (прирост 1.17 in)",
        (ashton_thickness_m(delta_c, 24, 20.0, h0_m) - h0_m) / 0.0254,
        1.0,
        1.3,
    )


def _section_5_ashton_example(rep: SelfCheckReport) -> None:
    rep.section("== 5. Эштон: пример статьи «лёд 2 in, среднее 10 °F двое суток → ~5 in» ==")
    h0_m = 2 * 0.0254
    delta_10f = -fahrenheit_to_celsius(10)
    for h_ia in (10.0, 20.0, 25.0, 30.0):
        thickness_in = ashton_thickness_m(delta_10f, 48, h_ia, h0_m) / 0.0254
        print(f"      H_ia={h_ia:4.1f} → {thickness_in:.2f} in", file=rep.stream)
    rep.between(
        "H_ia=20 → 5.02 in (совпадает с «about 5 in»)",
        ashton_thickness_m(delta_10f, 48, 20.0, h0_m) / 0.0254,
        4.8,
        5.2,
    )


def _section_6_ashton_thin_ice(rep: SelfCheckReport) -> None:
    rep.section("== 6. Эштон: конечная скорость роста тонкого льда (нет сингулярности) ==")
    rep.between(
        "H_ia=20, −10 °C, 1 ч → 2.33 мм/ч (конечно)",
        ashton_thickness_m(10.0, 1.0, 20.0) * 1000.0,
        1.0,
        4.0,
    )


def _section_7_physical_refinement(rep: SelfCheckReport) -> None:
    rep.section("== 7. Физическое уточнение Åjne: H_ia = 4.6 + 2·V ==")
    rep.between(
        "4·σ·T0³ ≈ 4.6 Вт/(м²·К) при 0 °C",
        4 * SIGMA_W_M2_K4 * T0_K**3,
        4.5,
        4.7,
    )
    rep.between(
        "H_ia(6.7 м/с) ≈ 18 Вт/(м²·К) — ср. с 20 у Эштона",
        h_ia_from_wind(6.7),
        15.0,
        22.0,
    )


def _section_8_fdd(rep: SelfCheckReport) -> None:
    rep.section("== 8. FDD по часовому ряду ==")
    rep.exact("сутки с постоянной −10 °C → 10 °C·сут", fdd_from_hourly_temps([-10.0] * 24), 10.0)
    rep.exact(
        "17 °F постоянный → 15 FDD",
        fdd_from_hourly_temps([fahrenheit_to_celsius(17)] * 24) * 1.8,
        15.0,
    )


def _section_9_si_constants(rep: SelfCheckReport) -> None:
    rep.section("== 9. Ядро: коэффициенты Åjne в единицах СИ ==")
    rep.exact(
        "слагаемое температуры → 4.253861111111111 Вт/(м²·К)",
        ENERGY_CONDUCTANCE_BASE_W_M2K,
        4.253861111111111,
        1e-9,
    )
    rep.exact(
        "слагаемое ветра → 3.806587124036789 Вт/(м²·К) на (м/с)",
        ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS,
        3.806587124036789,
        1e-9,
    )
    rep.exact(
        "слагаемое излучения (ясно) → 59.55405555555555 Вт/м²",
        ENERGY_RADIATIVE_CLEAR_SKY_W_M2,
        59.55405555555555,
        1e-9,
    )
    rep.exact("облачность 100 % → радиационные потери 0 Вт/м²", radiative_loss_w_m2(1.0), 0.0)
    rep.between(
        "отклонение h_eff(0) от 4.6 Вт/(м²·К) у Åjne-2014, %",
        abs(surface_conductance_w_m2k(0.0) - 4.6) / 4.6 * 100.0,
        0.0,
        10.0,
    )
    rep.between(
        "h_eff = 10 Вт/(м²·К) (штиль у Эштона) при V ≈ 1.51 м/с",
        wind_for_conductance_w_m2k(10.0),
        1.4,
        1.6,
    )
    rep.between(
        "h_eff = 20 Вт/(м²·К) (типично у Эштона) при V ≈ 4.14 м/с",
        wind_for_conductance_w_m2k(20.0),
        4.0,
        4.3,
    )
    rep.between(
        "h_eff = 30 Вт/(м²·К) (ветер у Эштона) при V ≈ 6.76 м/с",
        wind_for_conductance_w_m2k(30.0),
        6.6,
        6.9,
    )


def run_selfcheck(stream: TextIO | None = None) -> int:
    """Прогнать все эталоны и напечатать отчёт; вернуть код возврата (0/1)."""
    out = stream if stream is not None else sys.stdout
    rep = SelfCheckReport(out)
    _section_1_ajne_table(rep)
    _section_2_lakeice_examples(rep)
    _section_3_stefan(rep)
    _section_4_ashton_increment(rep)
    _section_5_ashton_example(rep)
    _section_6_ashton_thin_ice(rep)
    _section_7_physical_refinement(rep)
    _section_8_fdd(rep)
    _section_9_si_constants(rep)
    print(f"\nИТОГ: проверок {rep.checked}, расхождений {rep.failed}", file=out)
    return 1 if rep.failed else 0


def main() -> int:
    """Точка входа команды ``icewizard selfcheck``."""
    return run_selfcheck()


if __name__ == "__main__":
    raise SystemExit(main())
