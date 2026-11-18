#!/usr/bin/env python
"""Проверка формул роста льда по первоисточникам проекта ice-wizard.

Скрипт намеренно не имеет внешних зависимостей (только стандартная библиотека)
и играет роль исполняемого эталона формул проекта (на его числа опираются тесты
ядра): он воспроизводит числа из статьи lakeice.org/ice-growth, официальной
таблицы Ajne (.ods) и статьи Ashton (1989, WATER RESOURCES RESEARCH 25(3):564-566).

Запуск:
    .\\venv\\Scripts\\python.exe tools\\verify_sources.py

Код возврата 0 -- все эталоны совпали, 1 -- есть расхождения.
"""

from __future__ import annotations

import math
import sys

# --- Физические константы льда (используются Стефаном и Эштоном) -------------
K_ICE_W_MK = 2.24  # теплопроводность льда, Вт/(м*К)
RHO_ICE_KG_M3 = 917.0  # плотность льда, кг/м3
L_FUSION_J_KG = 334_000.0  # удельная теплота плавления, Дж/кг
RHO_L_J_M3 = RHO_ICE_KG_M3 * L_FUSION_J_KG  # ~3.06e8 Дж/м3
STEFAN_2K_RL = 2.0 * K_ICE_W_MK / RHO_L_J_M3  # 2k/(rho*L), м2/(с*К)

SIGMA = 5.670374419e-8  # постоянная Стефана-Больцмана, Вт/(м2*К4)
T0_K = 273.15

# --- Единицы -----------------------------------------------------------------
MPH_TO_MS = 0.447  # множитель из таблицы Ajne (ячейка E = D*0.447)
MM_PER_INCH = 25.4
SECONDS_PER_HOUR = 3600.0

# --- Коэффициенты Айне (правила большого пальца, книга Ajne, стр. 70) --------
# Значения взяты из официальной таблицы:
#   H = 0.05*(-C) + 0.02*D*(-C) + 0.7*(100-F)/100
AJNE_TEMP_COEF = 0.05  # мм/ч на каждый градус ниже нуля
AJNE_WIND_COEF = 0.02  # мм/ч на (скорость ветра * градус ниже нуля)
AJNE_SKY_COEF = 0.7  # мм/ч при 100% ясности (0 - при полной облачности)

# --- Сводная энергетическая модель: СИ-интерпретация коэффициентов Айне ------
# Эмпирические коэффициенты Айне выражают СКОРОСТЬ НАМЕРЗАНИЯ (мм/ч); чтобы
# превратить их в поверхностную проводимость h_eff [Вт/(м2*К)] и радиационный
# поток [Вт/м2], нужно умножить на 1e-3/3600 [м/с на 1 мм/ч] и на rho*L
# [Дж/м3] (теплота, нужная на единицу объёма льда). Множитель пересчёта:
#  1 мм/ч = 1e-3/3600 м/с; rho*L = 917*334000 = 3.06278e8 Дж/м3
#  => 1 мм/(ч*К) == 85.0772 Вт/(м2*К). Коэффициенты -- lakeice.org/more-on-ice-growth.
MM_PER_HOUR_TO_M_PER_S = 1e-3 / 3600.0
ENERGY_CONDUCTANCE_BASE_W_M2K = AJNE_TEMP_COEF * MM_PER_HOUR_TO_M_PER_S * RHO_L_J_M3
ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS = (
    AJNE_WIND_COEF / MPH_TO_MS
) * MM_PER_HOUR_TO_M_PER_S * RHO_L_J_M3
ENERGY_RADIATIVE_CLEAR_SKY_W_M2 = AJNE_SKY_COEF * MM_PER_HOUR_TO_M_PER_S * RHO_L_J_M3


def fahrenheit_to_celsius(temp_f: float) -> float:
    return (float(temp_f) - 32.0) * 5.0 / 9.0


def celsius_to_fahrenheit(temp_c: float) -> float:
    return float(temp_c) * 9.0 / 5.0 + 32.0


# --- Метод 3: Айне (шведский, самый простой) ---------------------------------
def ajne_rate_mm_per_hour(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    wind_unit: str = "mph",
) -> float:
    """Скорость намерзания, мм/час (правила большого пальца Айне).

    temp_c        -- температура воздуха, град. C (лёд растёт только при < 0);
    wind          -- скорость ветра (mph или м/с, см. wind_unit);
    cloud_percent -- облачность, 0..100 %;
    wind_unit     -- 'mph' (как в официальной таблице) или 'm/s'.

    ВАЖНО: опубликованный текст статьи говорит про м/с, но все числовые примеры
    статьи и сама таблица используют mph -- все числовые примеры совпадают только
    при подстановке mph (проверяется ниже, раздел 2 отчёта).
    Поэтому коэффициент 0.02 калиброван на mph, а для м/с пересчитывается как
    0.02 / 0.447 = 0.0447.
    """
    if wind_unit == "mph":
        wind_coef = AJNE_WIND_COEF
    elif wind_unit in ("m/s", "ms"):
        wind_coef = AJNE_WIND_COEF / MPH_TO_MS
    else:
        raise ValueError("wind_unit должен быть 'mph' или 'm/s'")

    frost_c = max(0.0, -float(temp_c))  # "градусы ниже нуля"
    temp_term = AJNE_TEMP_COEF * frost_c
    wind_term = wind_coef * float(wind) * frost_c
    sky_term = AJNE_SKY_COEF * (100.0 - float(cloud_percent)) / 100.0
    return temp_term + wind_term + sky_term


def ajne_terms_mm_per_hour(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    wind_unit: str = "mph",
) -> tuple[float, float, float]:
    """Вклад трёх слагаемых (температура, ветер, излучение), мм/ч."""
    if wind_unit == "mph":
        wind_coef = AJNE_WIND_COEF
    else:
        wind_coef = AJNE_WIND_COEF / MPH_TO_MS
    frost_c = max(0.0, -float(temp_c))
    return (
        AJNE_TEMP_COEF * frost_c,
        wind_coef * float(wind) * frost_c,
        AJNE_SKY_COEF * (100.0 - float(cloud_percent)) / 100.0,
    )


def ajne_growth_mm(
    temp_c: float,
    wind: float,
    cloud_percent: float,
    hours: float,
    wind_unit: str = "mph",
) -> float:
    """Прирост льда за интервал (мм) = скорость * длительность."""
    return ajne_rate_mm_per_hour(temp_c, wind, cloud_percent, wind_unit) * float(hours)


# --- Метод 1: Стефан (классический "sqrt of FDD") ----------------------------
def stefan_thickness_m(delta_t_c: float, hours: float, alpha: float = 1.0) -> float:
    """h = alpha * sqrt(2k/(rho*L) * (Tm - Ta) * t)  [м].

    delta_t_c -- (Tm - Ta), т.е. модуль отрицательной температуры воздуха;
    hours     -- длительность, часы; alpha -- поправочный коэффициент 0.5..0.8
    (Ashton пишет: "usually found to be about 0.6").
    """
    return alpha * math.sqrt(STEFAN_2K_RL * float(delta_t_c) * float(hours) * SECONDS_PER_HOUR)


# --- Метод 2: Эштон (1989), уравнения (4)-(6) --------------------------------
def ashton_thickness_m(
    delta_t_c: float,
    hours: float,
    h_ia: float = 20.0,
    h0_m: float = 0.0,
) -> float:
    """h(t) = sqrt((h0 + k/Hia)^2 + 2k/(rho*L)*(Tm - Ta)*t) - k/Hia   [м].

    Учитывает тепловое сопротивление между поверхностью льда и воздухом.
    h_ia -- объёмный коэффициент теплоотдачи, Вт/(м2*К):
    10 -- штиль, 20..25 -- типично (р. Св. Лаврентия, средний запад США),
    до 30 -- открытые ветреные места (Ashton 1989).
    При t -> 0 и h0 = 0 скорость роста КОНЕЧНАЯ (в отличие от Стефана).
    """
    a = K_ICE_W_MK / float(h_ia)  # k/Hia, м
    inner = (float(h0_m) + a) ** 2 + (
        STEFAN_2K_RL * float(delta_t_c) * float(hours) * SECONDS_PER_HOUR
    )
    return math.sqrt(inner) - a


def ashton_h_ia_from_wind(
    wind_ms: float, radiant_windless: float = 4.6, per_ms: float = 2.0
) -> float:
    """Hia = 4.6 + 2.0 * V  [Вт/(м2*К)] -- уточнение Айне (2014).

    4.6 Вт/(м2*К) -- производная закона Стефана-Больцмана при 0 град. C в штиль,
    ~2 Вт/(м2*К) добавляет турбулентный поток на каждый м/с ветра.
    """
    return radiant_windless + per_ms * float(wind_ms)


def fdd_from_hourly_temps(temps_c) -> float:
    """Сумма градусо-суток мороза (FDD) по часовому ряду, град. C*сут."""
    return sum(max(0.0, -float(t)) for t in temps_c) / 24.0


# --- Сводная энергетическая модель (рост и таяние в СИ) ----------------------
def energy_surface_conductance_w_m2k(wind_ms: float) -> float:
    """h_eff = 4.2539 + 3.8066*V  [Вт/(м2*К)] -- производная коэффициентов Айне.

    Физический смысл: коэффициент теплоотдачи между поверхностью льда и воздухом,
    эквивалентный эмпирике Айне (слагаемые температуры и ветра) при переходе
    от мм/ч к Вт/(м2*К). Сравнивается с H_ia = 4.6 + 2*V (Ajne, заметка 2014 на
    lakeice.org) и с H_ia = 10..30 (Ashton 1989); см. проверки раздела 9 отчёта.
    """
    return ENERGY_CONDUCTANCE_BASE_W_M2K + ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS * float(wind_ms)


def energy_wind_for_conductance(h_eff: float) -> float:
    """Скорость ветра (м/с), при которой h_eff равна заданной, Вт/(м2*К)."""
    return (float(h_eff) - ENERGY_CONDUCTANCE_BASE_W_M2K) / ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS


def energy_radiative_loss_w_m2(cloud_fraction: float) -> float:
    """q_rad = 59.554*(1 - f)  [Вт/м2]; f -- облачность долей 0..1."""
    return ENERGY_RADIATIVE_CLEAR_SKY_W_M2 * (1.0 - float(cloud_fraction))


# --- Проверка эталонов -------------------------------------------------------
class Report:
    def __init__(self) -> None:
        self.failed = 0
        self.checked = 0

    def _row(self, ok: bool, label: str, detail: str) -> None:
        self.checked += 1
        if not ok:
            self.failed += 1
        mark = "[OK]  " if ok else "[FAIL]"
        print(f"{mark} {label:<58} {detail}")

    def exact(self, label: str, actual: float, expected: float, tol: float = 1e-9) -> None:
        ok = abs(actual - expected) <= tol
        self._row(ok, label, f"получено {actual:.12g}, ожидалось {expected:.12g}")

    def between(self, label: str, actual: float, low: float, high: float) -> None:
        ok = low <= actual <= high
        self._row(ok, label, f"получено {actual:.6g}, ожидался диапазон [{low:.6g}, {high:.6g}]")


def main() -> int:
    rep = Report()

    print("== 1. Таблица Ajne (.ods), строка 9: 16 F, 3 mph, 0% облачности, 12 ч ==")
    t9 = fahrenheit_to_celsius(16)
    rep.exact("температура -8.888... C", t9, (16 - 32) * 5 / 9)
    rep.exact("скорость роста, мм/ч", ajne_rate_mm_per_hour(t9, 3, 0), 1.67777777777778)
    rep.exact("прирост за 12 ч, мм", ajne_growth_mm(t9, 3, 0, 12), 20.1333333333333, 1e-9)
    rep.exact("прирост за 12 ч, дюймы", ajne_growth_mm(t9, 3, 0, 12) / MM_PER_INCH,
              0.792650918635171, 1e-12)
    t_term, w_term, r_term = ajne_terms_mm_per_hour(t9, 3, 0)
    rate = t_term + w_term + r_term
    rep.exact("вклад температуры (K), доля", t_term / rate, 0.264900662251656, 1e-12)
    rep.exact("вклад ветра (L), доля", w_term / rate, 0.317880794701987, 1e-12)
    rep.exact("вклад излучения (M), доля", r_term / rate, 0.417218543046358, 1e-12)

    print("\n== 2. Числовые примеры из статьи lakeice.org (все -- про mph) ==")
    rep.between("32 F, штиль, ясно, 12 ч -> 'about 1/3 in'",
                ajne_growth_mm(fahrenheit_to_celsius(32), 0, 0, 12) / MM_PER_INCH,
                0.31, 0.35)
    rep.between("7 F, штиль, облачно, 12 ч -> '1/3 in'",
                ajne_growth_mm(fahrenheit_to_celsius(7), 0, 100, 12) / MM_PER_INCH,
                0.31, 0.35)
    rep.between("27 F, 10 mph, облачно, 12 ч -> '1/3 in'",
                ajne_growth_mm(fahrenheit_to_celsius(27), 10, 100, 12) / MM_PER_INCH,
                0.31, 0.35)
    rep.between("15 F, 15 mph, ясно, 12 ч -> 'about 1.8 in'",
                ajne_growth_mm(fahrenheit_to_celsius(15), 15, 0, 12) / MM_PER_INCH,
                1.70, 1.90)
    rep.between("ловушка единиц: 27 F, 10 м/с -> 0.65 in, а не 1/3 in",
                ajne_growth_mm(fahrenheit_to_celsius(27), 10, 100, 12, "m/s") / MM_PER_INCH,
                0.60, 0.70)
    rep.exact("эквивалентный коэффициент для м/с", AJNE_WIND_COEF / MPH_TO_MS,
              0.0447427293064877, 1e-12)

    print("\n== 3. Стефан: правило '1 дюйм на 15 FDD' и переоценка тонкого льда ==")
    delta_c = 15.0 / 1.8  # 15 FDD в C*сут
    rep.between(
        "alpha=1.0, 15 FDD от нуля -> 4.0 in",
        stefan_thickness_m(delta_c, 24) / 0.0254,
        3.9,
        4.1,
    )
    rep.between(
        "alpha=0.7, 15 FDD от нуля -> 2.8 in",
        stefan_thickness_m(delta_c, 24, 0.7) / 0.0254,
        2.7,
        2.9,
    )
    rep.between(
        "alpha=0.5, 15 FDD от нуля -> 2.0 in",
        stefan_thickness_m(delta_c, 24, 0.5) / 0.0254,
        1.9,
        2.1,
    )

    print("\n== 4. Эштон: 'около 1 дюйма на 15 FDD' (лёд 2 in, Hia=20) ==")
    h0 = 2 * 0.0254
    rep.between("2.00 in + 15 FDD -> 3.17 in (прирост 1.17 in)",
                (ashton_thickness_m(delta_c, 24, 20.0, h0) - h0) / 0.0254, 1.0, 1.3)

    print("\n== 5. Эштон: пример статьи 'лёд 2 in, среднее 10 F двое суток -> ~5 in' ==")
    delta_10f = -fahrenheit_to_celsius(10)
    for h_ia in (10.0, 20.0, 25.0, 30.0):
        thickness_in = ashton_thickness_m(delta_10f, 48, h_ia, h0) / 0.0254
        print(f"      Hia={h_ia:4.1f} -> {thickness_in:.2f} in")
    rep.between("Hia=20 -> 5.02 in (совпадает с 'about 5 in')",
                ashton_thickness_m(delta_10f, 48, 20.0, h0) / 0.0254, 4.8, 5.2)

    print("\n== 6. Эштон: конечная скорость роста тонкого льда (нет сингулярности) ==")
    rep.between("Hia=20, -10 C, 1 час -> 2.33 мм/ч (конечно)",
                ashton_thickness_m(10.0, 1.0, 20.0) * 1000.0, 1.0, 4.0)

    print("\n== 7. Физическое уточнение Айне: Hia = 4.6 + 2*V ==")
    rep.between("4*sigma*T0^3 ~ 4.6 Вт/(м2*К) при 0 C", 4 * SIGMA * T0_K ** 3, 4.5, 4.7)
    rep.between("Hia(6.7 м/с) ~ 18 Вт/(м2*К) -- ср. с 20 у Ashton",
                ashton_h_ia_from_wind(6.7), 15.0, 22.0)

    print("\n== 8. FDD по часовому ряду ==")
    rep.exact("сутки с постоянной -10 C -> 10 C*сут", fdd_from_hourly_temps([-10.0] * 24), 10.0)
    rep.exact("17 F постоянный -> 15 FDD",
              fdd_from_hourly_temps([fahrenheit_to_celsius(17)] * 24) * 1.8, 15.0)

    print("\n== 9. Сводная энергетическая модель: коэффициенты Айне в единицах СИ ==")
    rep.exact("слагаемое температуры -> 4.253861111111111 Вт/(м2*К)",
              ENERGY_CONDUCTANCE_BASE_W_M2K, 4.253861111111111, 1e-9)
    rep.exact("слагаемое ветра -> 3.806587124036789 Вт/(м2*К) на (м/с)",
              ENERGY_CONDUCTANCE_WIND_W_M2K_PER_MS, 3.806587124036789, 1e-9)
    rep.exact("слагаемое излучения (ясно) -> 59.55405555555555 Вт/м2",
              ENERGY_RADIATIVE_CLEAR_SKY_W_M2, 59.55405555555555, 1e-9)
    rep.exact("облачность 100% -> радиационные потери 0 Вт/м2",
              energy_radiative_loss_w_m2(1.0), 0.0)
    rep.between("отклонение h_eff(0) от 4.6 Вт/(м2*К) у Айне-2014, %",
                abs(energy_surface_conductance_w_m2k(0.0) - 4.6) / 4.6 * 100.0, 0.0, 10.0)
    rep.between("h_eff = 10 Вт/(м2*К) (штиль у Ashton) при V ~ 1.51 м/с",
                energy_wind_for_conductance(10.0), 1.4, 1.6)
    rep.between("h_eff = 20 Вт/(м2*К) (типично у Ashton) при V ~ 4.14 м/с",
                energy_wind_for_conductance(20.0), 4.0, 4.3)
    rep.between("h_eff = 30 Вт/(м2*К) (ветер у Ashton) при V ~ 6.76 м/с",
                energy_wind_for_conductance(30.0), 6.6, 6.9)

    print(f"\nИТОГ: проверок {rep.checked}, расхождений {rep.failed}")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
