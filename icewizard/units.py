"""Единицы измерения СИ и физические константы ядра ice-wizard.

Ядро проекта работает только в СИ: температура — °C (К — внутри радиационных
формул), длина — м, скорость — м/с, плотность — кг/м³, потоки — Вт/м² и
Вт/(м²·К). Дюймы, °F и mph встречаются лишь на границе ввода/вывода и в проверках
первоисточников (``tools/verify_sources.py``) — в расчёт они не попадают.

Имя каждой константы содержит единицу (``..._w_mk`` и т.п.), чтобы множители при
записи формул не путались.
"""

from __future__ import annotations

from collections.abc import Iterable

# --- Физические константы (СИ) ------------------------------------------------
K_ICE_W_MK: float = 2.24
"""Теплопроводность льда, Вт/(м·К)."""

RHO_ICE_KG_M3: float = 917.0
"""Плотность льда, кг/м³."""

RHO_W_KG_M3: float = 1000.0
"""Плотность воды, кг/м³ (при 0…4 °C)."""

C_P_W_J_KG_K: float = 4186.0
"""Удельная теплоёмкость воды, Дж/(кг·К)."""

L_FUSION_J_KG: float = 334_000.0
"""Удельная теплота плавления льда, Дж/кг."""

RHO_L_J_M3: float = RHO_ICE_KG_M3 * L_FUSION_J_KG
"""Объёмная теплота плавления ``ρ·L`` ≈ 3.063·10⁸ Дж/м³."""

SIGMA_W_M2_K4: float = 5.670374419e-8
"""Постоянная Стефана-Больцмана, Вт/(м²·К⁴)."""

T0_K: float = 273.15
"""Температура 0 °C в кельвинах, К."""

# --- Время --------------------------------------------------------------------
SECONDS_PER_HOUR: float = 3600.0
SECONDS_PER_DAY: float = 86_400.0

# --- Перевод единиц первоисточников (только границы ввода/вывода) -------------
MPH_TO_MS: float = 0.447
"""Множитель из таблицы Åjne (ячейка E = D·0.447), (м/с)/(миля/ч)."""

MM_PER_INCH: float = 25.4
MM_PER_M: float = 1000.0
CM_PER_M: float = 100.0

MM_PER_HOUR_TO_M_PER_S: float = 1e-3 / 3600.0
"""1 мм/ч = 1e-3/3600 м/с — переход «эмпирика в мм/ч» → «скорость роста в СИ»."""

STEFAN_2K_RL: float = 2.0 * K_ICE_W_MK / RHO_L_J_M3
"""Коэффициент ``2k/(ρ·L)`` классической формулы Стефана, м²/(с·К)."""


def fahrenheit_to_celsius(temp_f: float) -> float:
    """Перевести °F в °C."""
    return (float(temp_f) - 32.0) * 5.0 / 9.0


def celsius_to_fahrenheit(temp_c: float) -> float:
    """Перевести °C в °F."""
    return float(temp_c) * 9.0 / 5.0 + 32.0


def mph_to_ms(speed_mph: float) -> float:
    """Перевести мили/ч в м/с (коэффициент первоисточника Åjne)."""
    return float(speed_mph) * MPH_TO_MS


def ms_to_mph(speed_ms: float) -> float:
    """Перевести м/с в мили/ч."""
    return float(speed_ms) / MPH_TO_MS


def mm_to_m(thickness_mm: float) -> float:
    """Миллиметры в метры."""
    return float(thickness_mm) / MM_PER_M


def m_to_mm(thickness_m: float) -> float:
    """Метры в миллиметры."""
    return float(thickness_m) * MM_PER_M


def cm_to_m(thickness_cm: float) -> float:
    """Сантиметры в метры."""
    return float(thickness_cm) / CM_PER_M


def m_to_cm(thickness_m: float) -> float:
    """Метры в сантиметры."""
    return float(thickness_m) * CM_PER_M


def cloud_percent_to_fraction(cloud_percent: float) -> float:
    """Облачность из процентов (0…100) в долю (0…1)."""
    fraction = float(cloud_percent) / 100.0
    if not 0.0 <= fraction <= 1.0:
        raise ValueError(f"облачность должна быть в диапазоне 0…100 %, получено {cloud_percent}")
    return fraction


def cloud_fraction_to_percent(cloud_fraction: float) -> float:
    """Облачность из доли (0…1) в проценты (0…100)."""
    return float(cloud_fraction) * 100.0


def fdd_k_s(temps_c: Iterable[float], step_seconds: float = SECONDS_PER_HOUR) -> float:
    """Сумма градусо-суток мороза (FDD) по ряду температур, К·с.

    Пропуски данных (``None``) предварительно отфильтровываются вызывающим кодом
    (P7): подмена пропуска нулём запрещена. Каждый элемент ряда считается за
    ``step_seconds`` секунд.
    """
    return sum(max(0.0, -float(temp)) for temp in temps_c) * step_seconds


def atdd_k_s(temps_c: Iterable[float], step_seconds: float = SECONDS_PER_HOUR) -> float:
    """Сумма градусо-суток оттепели (ATDD) по ряду температур, К·с."""
    return sum(max(0.0, float(temp)) for temp in temps_c) * step_seconds


def k_s_to_c_day(value_k_s: float) -> float:
    """Перевести градусо-секунды (К·с) в градусо-сутки (°C·сут)."""
    return float(value_k_s) / SECONDS_PER_DAY


def fdd_from_hourly_temps(temps_c: Iterable[float]) -> float:
    """FDD по часовому ряду, °C·сут — эталон ``tools/verify_sources.py`` (раздел 8)."""
    return k_s_to_c_day(fdd_k_s(temps_c, SECONDS_PER_HOUR))
