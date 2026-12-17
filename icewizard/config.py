"""Конфигурация ice-wizard: загрузка, проверка и наследование порогов (FR-01…FR-05, 1.6).

Конфигурация — один YAML-файл в UTF-8 (по умолчанию ``config.yaml``), все величины —
в СИ. Схема описана явно: неизвестный ключ — ошибка (защита от опечаток). Поэтому
загруженный файл либо превращается в типизированный :class:`Config`, либо заканчивается
:class:`ConfigError` с путём до места ошибки (``locations[1].depth_m``); команды
``icewizard validate`` и ``icewizard locations`` возвращают в этом случае код 2 (FR-05).

Наследование «глобальное → локальное» (ICE-34): пороги пригодности задаются в корне
(``safety``, ``snow``) и переопределяются в локации ключами ``thresholds.min_ice_m``,
``thresholds.comfortable_ice_m`` и ``thresholds.snow_max_m``; итог хранится в
:class:`Thresholds` локации, а отсечка снега для неё — :meth:`Config.snow_for`. Сборка модели
по разделам ``general.model``, ``models.<имя>`` и ``melt`` — :meth:`Config.model`
(``with_melt=True`` добавляет ветвь таяния 1.8.D), параметры старта сезона —
:meth:`OnsetConfig.params` для :mod:`icewizard.onset`, параметры снега локации —
:meth:`Config.snow_params` для :mod:`icewizard.snow` (``SnowConfig.params``, 1.8.E), а
параметры ранжирования — :meth:`Config.ranking_params` для :mod:`icewizard.ranking`
(пороги локации — :meth:`Thresholds.ranking`, 1.4.E, ICE-42).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, NoReturn, cast, get_type_hints
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from .melt import MELT_MODELS, MeltParams, wrap_with_melt
from .models import MODEL_PARAMS, MODEL_REGISTRY, IceModel, create_model
from .models.energy import K_SNOW_W_MK_DEFAULT
from .onset import (
    DEFAULT_BULK_COEFFICIENT_W_M2K,
    DEFAULT_MIXED_LAYER_DEPTH_M,
    DEFAULT_WATER_WARMING,
    ONSET_STRATEGIES,
    OnsetParams,
)
from .providers import WeatherProvider, create_provider, declared_provider_types
from .ranking import (
    DEFAULT_COMFORTABLE_ICE_M,
    DEFAULT_MIN_COVERAGE,
    DEFAULT_MIN_ICE_M,
    RankingParams,
    RankingThresholds,
    local_zone,
)
from .report import FILE_FORMATS
from .snow import (
    DEFAULT_COMPACTION_TAU_H,
    DEFAULT_DENSITY_MAX_KG_M3,
    DEFAULT_DENSITY_NEW_KG_M3,
    DEFAULT_MAX_DEPTH_M,
    DEFAULT_OBSERVED_DENSITY_KG_M3,
    DEFAULT_RAIN_SNOW_THRESHOLD_C,
    DEFAULT_SLUSH_DENSITY_KG_M3,
    DEFAULT_SMOTHER_ICE_M,
    DEFAULT_SOAK_CAPILLARY_M,
    DEFAULT_SOAK_SETTLE_DENSITY_KG_M3,
    DEFAULT_STORM_FRESH_KG_M2,
    DEFAULT_STORM_WINDOW_H,
    DEFAULT_WIND_BLOW_DENSITY_KG_M3,
    DEFAULT_WIND_BLOW_RATE_PER_MS,
    DEFAULT_WIND_BLOW_THRESHOLD_MS,
    SnowParams,
)
from .units import RHO_W_KG_M3, SECONDS_PER_HOUR

#: Версия схемы конфигурации (ключ ``version``).
CONFIG_VERSION = 1

#: Разделы верхнего уровня (1.6); неизвестный ключ — ошибка (FR-01).
TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {
        "version",
        "general",
        "models",
        "onset",
        "snow",
        "melt",
        "data",
        "safety",
        "delivery",
        "providers",
        "locations",
    }
)

#: Разделы, без которых файл ничего не описывает: водоёмы (FR-02). Источник данных (FR-03)
#: описывается внутри локации, поэтому отдельный раздел ``providers`` необязателен: он нужен,
#: только когда один источник обслуживает несколько водоёмов (ссылка строкой).
REQUIRED_KEYS: frozenset[str] = frozenset({"locations"})

#: Параметры ``models.energy``, которые пользователь задаёт в разделе ``melt`` (1.8.D).
#: В ``models.energy`` они не принимаются: у альбедо и солнечного члена одно место.
MELT_OWNED_PARAMS: frozenset[str] = frozenset({"solar", "albedo_ice", "albedo_snow"})

#: Синонимы ключей ``models.<имя>``: написание из примера 1.6 → поле датакласса параметров.
#: Коэффициенты Åjne в 1.6 записаны без единиц (``coef_wind``), а поля кода несут единицу
#: в имени (правило 1.4) — принимаются оба написания, внутри хранится каноническое.
MODEL_PARAM_ALIASES: dict[str, dict[str, str]] = {
    "ajne": {
        "coef_temperature": "coef_temperature_mm_per_h_c",
        "coef_wind": "coef_wind_mm_per_h_c_ms",
        "coef_radiation": "coef_radiation_mm_per_h",
    },
}

_LOG_LEVELS: frozenset[str] = frozenset({"debug", "info", "warning", "error", "critical"})
_TZ_FORMAT = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*$")


class ConfigError(ValueError):
    """Конфигурация не соответствует схеме 1.6 — код возврата 2 (FR-05)."""


def _fail(where: str, message: str) -> NoReturn:
    """Сообщить об ошибке конфигурации, указав путь до места (``locations[1].depth_m``)."""
    raise ConfigError(f"{where}: {message}")


def _describe(value: object) -> str:
    """Короткое описание значения для сообщения об ошибке."""
    if value is None:
        return "пусто (null)"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float, str)):
        return repr(value)
    if isinstance(value, Mapping):
        return "словарь"
    if isinstance(value, Sequence):
        return "список"
    return type(value).__name__


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    """Проверить, что значение — раздел YAML (словарь со строковыми ключами)."""
    if not isinstance(value, Mapping):
        _fail(where, f"ожидался раздел (словарь YAML), получено {_describe(value)}")
    for key in value:
        if not isinstance(key, str):
            _fail(where, f"ключ {key!r} не является строкой")
    return cast("Mapping[str, Any]", value)


def _section(root: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    """Взять опциональный раздел; отсутствие — пустой словарь (действуют умолчания)."""
    if key not in root or root[key] is None:
        return {}
    return _mapping(root[key], f"{where}.{key}" if where else key)


def _sequence(value: object, where: str) -> Sequence[Any]:
    """Проверить, что значение — список YAML (не строка и не словарь)."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        _fail(where, f"ожидался список, получено {_describe(value)}")
    return value


def _check_keys(section: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    """Запретить неизвестные ключи: опечатка должна быть видна, а не проигнорирована."""
    unknown = sorted(set(section) - allowed)
    if unknown:
        names = ", ".join(repr(item) for item in unknown)
        known = ", ".join(sorted(allowed))
        _fail(where, f"неизвестный ключ {names}; допустимы: {known}")


# --- Чтение полей с проверкой -------------------------------------------------


def _check_bounds(
    value: float,
    where: str,
    minimum: float | None,
    exclusive_min: float | None,
    maximum: float | None,
) -> None:
    """Проверить диапазон величины: ``minimum``/``maximum`` включительно (FR-05)."""
    if exclusive_min is not None and value <= exclusive_min:
        _fail(where, f"{value:g} должно быть больше {exclusive_min:g}")
    if minimum is not None and value < minimum:
        _fail(where, f"{value:g} меньше допустимого {minimum:g}")
    if maximum is not None and value > maximum:
        _fail(where, f"{value:g} больше допустимого {maximum:g}")


def _number_field(
    section: Mapping[str, Any],
    key: str,
    where: str,
    default: float = 0.0,
    *,
    required: bool = False,
    minimum: float | None = None,
    exclusive_min: float | None = None,
    maximum: float | None = None,
) -> float:
    """Прочитать число с проверкой типа и диапазона (FR-05)."""
    if key not in section or section[key] is None:
        if required:
            _fail(where, f"обязательное поле {key!r} отсутствует")
        return default
    spot = f"{where}.{key}"
    raw = section[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        _fail(spot, f"ожидалось число, получено {_describe(raw)}")
    value = float(raw)
    _check_bounds(value, spot, minimum, exclusive_min, maximum)
    return value


def _int_field(
    section: Mapping[str, Any],
    key: str,
    where: str,
    default: int = 0,
    *,
    required: bool = False,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Прочитать целое число: дробные значения и строки — ошибка."""
    value = _number_field(
        section,
        key,
        where,
        float(default),
        required=required,
        minimum=None if minimum is None else float(minimum),
        maximum=None if maximum is None else float(maximum),
    )
    if value != int(value):
        _fail(f"{where}.{key}", f"ожидалось целое число, получено {value:g}")
    return int(value)


def _str_field(
    section: Mapping[str, Any],
    key: str,
    where: str,
    default: str = "",
    *,
    required: bool = False,
    allowed: frozenset[str] | None = None,
) -> str:
    """Прочитать непустую строку; ``allowed`` ограничивает набор допустимых значений."""
    if key not in section or section[key] is None:
        if required:
            _fail(where, f"обязательное поле {key!r} отсутствует")
        return default
    spot = f"{where}.{key}"
    raw = section[key]
    if not isinstance(raw, str):
        _fail(spot, f"ожидалась строка, получено {_describe(raw)}")
    text = raw.strip()
    if not text:
        _fail(spot, "пустая строка")
    if allowed is not None and text not in allowed:
        known = ", ".join(sorted(allowed))
        _fail(spot, f"неизвестное значение {text!r}; допустимы: {known}")
    return text


def _optional_str_field(section: Mapping[str, Any], key: str, where: str) -> str | None:
    """Прочитать необязательную строку: пустое значение значит «не задано».

    Отличается от :func:`_str_field` намеренно: там пустая строка — ошибка, потому что
    поле по смыслу обязательно (путь отчёта, формат файла), а здесь пустое значение
    законно и означает «выбрать самому» — шрифт PDF ищется среди системных (ICE-74, Q17).
    """
    if key not in section or section[key] is None:
        return None
    spot = f"{where}.{key}"
    raw = section[key]
    if not isinstance(raw, str):
        _fail(spot, f"ожидалась строка, получено {_describe(raw)}")
    return raw.strip() or None


def _bool_field(section: Mapping[str, Any], key: str, where: str, default: bool = False) -> bool:
    """Прочитать флаг: принимаются только ``true``/``false`` YAML, числа — нет."""
    if key not in section or section[key] is None:
        return default
    raw = section[key]
    if not isinstance(raw, bool):
        _fail(f"{where}.{key}", f"ожидался true или false, получено {_describe(raw)}")
    return raw


def _date_field(
    section: Mapping[str, Any],
    key: str,
    where: str,
    default: date | None = None,
    *,
    required: bool = False,
) -> date:
    """Прочитать дату: YAML ``2024-10-15`` разбирается как дата, строка — как ISO-8601."""
    if key not in section or section[key] is None:
        if required or default is None:
            _fail(where, f"обязательная дата {key!r} отсутствует")
        return default
    spot = f"{where}.{key}"
    raw = section[key]
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw.strip())
        except ValueError:
            _fail(spot, f"ожидалась дата ISO-8601 (ГГГГ-ММ-ДД), получено {raw!r}")
    _fail(spot, f"ожидалась дата ISO-8601 (ГГГГ-ММ-ДД), получено {_describe(raw)}")


def _str_list(section: Mapping[str, Any], key: str, where: str) -> tuple[str, ...]:
    """Прочитать список непустых строк (например, ``hazards`` локации)."""
    if key not in section or section[key] is None:
        return ()
    spot = f"{where}.{key}"
    return tuple(
        _str_field({key: item}, key, spot, required=True) for item in _sequence(section[key], spot)
    )


@lru_cache(maxsize=1)
def tz_database_available() -> bool:
    """Есть ли в окружении база зон IANA (``tzdata``): на Windows её может и не быть."""
    try:
        ZoneInfo("UTC")
    except ZoneInfoNotFoundError:
        return False
    return True


def validate_timezone(name: str, where: str) -> str:
    """Проверить зону IANA: строго при доступной базе, иначе — хотя бы по формату (FR-06)."""
    text = name.strip()
    if not text:
        _fail(where, "пустая временная зона")
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        if tz_database_available():
            _fail(where, f"неизвестная зона IANA {text!r} (пример: Europe/Moscow)")
        if not _TZ_FORMAT.match(text):
            _fail(where, f"строка {text!r} не похожа на зону IANA (пример: Europe/Moscow)")
    return text


# --- Разделы конфигурации (1.6) -----------------------------------------------


@dataclass(frozen=True)
class GeneralConfig:
    """Раздел ``general``: пояс по умолчанию, горизонты, модель, шаг, лог."""

    timezone: str = "UTC"
    forecast_days: int = 7
    history_days: int = 120
    report_history_days: int = 5
    model: str = "energy"
    step_seconds: float = SECONDS_PER_HOUR
    log_level: str = "info"


_GENERAL_KEYS: frozenset[str] = frozenset(
    {
        "timezone",
        "forecast_days",
        "history_days",
        "report_history_days",
        "model",
        "step_seconds",
        "log_level",
    }
)


def _parse_general(root: Mapping[str, Any]) -> GeneralConfig:
    """Разобрать ``general``; отсутствие раздела — все значения по умолчанию (1.6)."""
    where = "general"
    section = _section(root, where, "")
    _check_keys(section, _GENERAL_KEYS, where)
    step_seconds = _number_field(
        section, "step_seconds", where, SECONDS_PER_HOUR, exclusive_min=0.0
    )
    if step_seconds % SECONDS_PER_HOUR != 0.0:
        _fail(
            f"{where}.step_seconds",
            f"шаг должен быть кратен часу ({SECONDS_PER_HOUR:g} с):"
            " ряд провайдеров часовой (FR-06)",
        )
    timezone = validate_timezone(_str_field(section, "timezone", where, "UTC"), f"{where}.timezone")
    return GeneralConfig(
        timezone=timezone,
        forecast_days=_int_field(section, "forecast_days", where, 7, minimum=0),
        history_days=_int_field(section, "history_days", where, 120, minimum=0),
        report_history_days=_int_field(section, "report_history_days", where, 5, minimum=0),
        model=_str_field(section, "model", where, "energy", allowed=frozenset(MODEL_REGISTRY)),
        step_seconds=step_seconds,
        log_level=_str_field(section, "log_level", where, "info", allowed=_LOG_LEVELS),
    )


#: Раздел ``onset`` (1.8.B): стратегии приходят из :mod:`icewizard.onset`.
_ONSET_KEYS: frozenset[str] = frozenset(
    {
        "strategy",
        "season_start",
        "fdd_threshold_k_day",
        "bulk_coefficient_w_m2k",
        "air_temp_threshold_c",
        "water_temp_start_c",
        "mixed_layer_depth_m",
        "water_warming",
    }
)


@dataclass(frozen=True)
class OnsetConfig:
    """Раздел ``onset``: стратегия старта сезона и её пороги (1.8.B)."""

    strategy: str = "water_cooling"
    season_start: date | None = None
    fdd_threshold_k_day: float = 5.0
    bulk_coefficient_w_m2k: float = DEFAULT_BULK_COEFFICIENT_W_M2K
    air_temp_threshold_c: float = 0.0
    water_temp_start_c: float = 4.0
    mixed_layer_depth_m: float = DEFAULT_MIXED_LAYER_DEPTH_M
    """Толщина перемешанного слоя: им вода остывает у нуля (1.8.B, ICE-125)."""
    water_warming: bool = DEFAULT_WATER_WARMING
    """Слушает ли лёд воду: таяние снизу и запрет роста при ``T_w > 0`` (1.8.B, 1.8.D)."""

    def params(self) -> OnsetParams:
        """Параметры поиска начала льдообразования для :mod:`icewizard.onset`."""
        return OnsetParams(
            strategy=self.strategy,
            season_start=self.season_start,
            fdd_threshold_k_day=self.fdd_threshold_k_day,
            bulk_coefficient_w_m2k=self.bulk_coefficient_w_m2k,
            air_temp_threshold_c=self.air_temp_threshold_c,
            water_temp_start_c=self.water_temp_start_c,
            mixed_layer_depth_m=self.mixed_layer_depth_m,
            water_warming=self.water_warming,
        )


def _parse_onset(root: Mapping[str, Any]) -> OnsetConfig | None:
    """Разобрать ``onset``; раздел необязателен, но без ``season_start`` бессмыслен."""
    if root.get("onset") is None:
        return None
    where = "onset"
    section = _section(root, where, "")
    _check_keys(section, _ONSET_KEYS, where)
    return OnsetConfig(
        strategy=_str_field(section, "strategy", where, "water_cooling", allowed=ONSET_STRATEGIES),
        season_start=_date_field(section, "season_start", where, required=True),
        fdd_threshold_k_day=_number_field(section, "fdd_threshold_k_day", where, 5.0, minimum=0.0),
        bulk_coefficient_w_m2k=_number_field(
            section, "bulk_coefficient_w_m2k", where, DEFAULT_BULK_COEFFICIENT_W_M2K,
            exclusive_min=0.0,
        ),
        air_temp_threshold_c=_number_field(
            section, "air_temp_threshold_c", where, 0.0, minimum=-20.0, maximum=10.0
        ),
        water_temp_start_c=_number_field(
            section, "water_temp_start_c", where, 4.0, minimum=0.0, maximum=30.0
        ),
        mixed_layer_depth_m=_number_field(
            section, "mixed_layer_depth_m", where, DEFAULT_MIXED_LAYER_DEPTH_M,
            exclusive_min=0.0, maximum=50.0,
        ),
        water_warming=_bool_field(section, "water_warming", where, DEFAULT_WATER_WARMING),
    )


_SNOW_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "density_new_kg_m3",
        "density_max_kg_m3",
        "density_from_weather",
        "compaction_tau_h",
        "observed_density_kg_m3",
        "slush",
        "slush_density_kg_m3",
        "soak_capillary_m",
        "soak_settle_density_kg_m3",
        "rain_snow_threshold_c",
        "max_depth_m",
        "storm_fresh_kg_m2",
        "storm_window_h",
        "smother_ice_m",
        "wind_blow",
        "wind_blow_threshold_ms",
        "wind_blow_rate_per_ms",
        "wind_blow_density_kg_m3",
    }
)


@dataclass(frozen=True)
class SnowConfig:
    """Раздел ``snow``: плотности, уплотнение, снежура, отсечка (1.8.E).

    Значения по умолчанию берутся из :mod:`icewizard.snow` — у физики снега и у
    схемы конфигурации один источник чисел (как у ``melt`` и ``onset``).
    """

    enabled: bool = True
    density_new_kg_m3: float = DEFAULT_DENSITY_NEW_KG_M3
    density_max_kg_m3: float = DEFAULT_DENSITY_MAX_KG_M3
    compaction_tau_h: float = DEFAULT_COMPACTION_TAU_H

    density_from_weather: bool = False
    """Плотность свежевыпавшего снега считать по температуре часа, а не постоянной (1.8.E п.2).

    ``true`` включает оценку Hedstrom and Pomeroy (1998) —
    ``ρ = 67.92 + 51.52·e^{T/2.59}``: холодный снегопад ложится легче и держит больше
    толщины при той же массе. ``false`` (умолчание) — прежняя ``density_new_kg_m3`` (P7).
    """

    observed_density_kg_m3: float = DEFAULT_OBSERVED_DENSITY_KG_M3
    """Плотность слоя из полевого замера снега, кг/м³ (1.6, ``[!]`` — Q20)."""

    slush: bool = True
    """Вести снежуру — снег, пропитанный водой, и его замерзание в лёд (1.8.E п.9)."""

    slush_density_kg_m3: float = DEFAULT_SLUSH_DENSITY_KG_M3
    """Плотность пропитанного водой слоя, кг/м³ (1.8.E п.9, ``[!]`` — Q20)."""

    soak_capillary_m: float = DEFAULT_SOAK_CAPILLARY_M
    """Насколько вода поднимается выше уровня затопления, м (1.8.E п.9, ``[!]`` — Q9).

    Мокрым становится низ слоя толщиной ``d + soak_capillary_m``
    (:meth:`~icewizard.snow.SnowCover.soak_depth_m`).
    """

    soak_settle_density_kg_m3: float = DEFAULT_SOAK_SETTLE_DENSITY_KG_M3
    """Плотность, до которой садится пропитанный водой низ слоя, кг/м³ (1.8.E п.9).

    ``[!]`` Ключа в конфиге нет — садка равна плотности снежуры (``slush_density_kg_m3``),
    то есть прежнее поведение: пропитывание толщины не меняет. Явно названное число
    должно быть не меньше плотности снежуры и меньше плотности воды.
    """

    rain_snow_threshold_c: float = DEFAULT_RAIN_SNOW_THRESHOLD_C
    max_depth_m: float = DEFAULT_MAX_DEPTH_M
    storm_fresh_kg_m2: float = DEFAULT_STORM_FRESH_KG_M2
    """Порог сильного снегопада: свежий снег за окно, который топит тонкий лёд (1.8.E п.9)."""

    storm_window_h: float = DEFAULT_STORM_WINDOW_H
    """Окно, за которое складывается свежий снег снегопада, ч (1.8.E п.9)."""

    smother_ice_m: float = DEFAULT_SMOTHER_ICE_M
    """Толщина, ниже которой лёд не переживает затопления снегом, м (1.8.E п.9, ``[!]``)."""

    wind_blow: bool = False
    """Сдувание рыхлого сухого снега ветром (1.8.E п.10); по умолчанию выключено.

    Выключенное — прежнее поведение: снег не теряет массу от ветра, сам ветер влияет
    только на коэффициент роста (``h_eff(V)``, 1.8.C).
    """

    wind_blow_threshold_ms: float = DEFAULT_WIND_BLOW_THRESHOLD_MS
    """Порог ветра, ниже которого снег держится, м/с (1.8.E п.10, ``[!]`` — Q9)."""

    wind_blow_rate_per_ms: float = DEFAULT_WIND_BLOW_RATE_PER_MS
    """Доля массы, уносимая за час на каждый м/с сверх порога (1.8.E п.10, ``[!]`` — Q9)."""

    wind_blow_density_kg_m3: float = DEFAULT_WIND_BLOW_DENSITY_KG_M3
    """Плотность, выше которой слой слежался и ветром не уносится, кг/м³ (1.8.E п.10)."""

    def params(self, *, k_snow_w_mk: float = K_SNOW_W_MK_DEFAULT) -> SnowParams:
        """Параметры снега для :mod:`icewizard.snow` (1.8.E).

        ``k_snow_w_mk`` приходит из ``models.energy``: это опорная теплопроводность
        снега при 300 кг/м³, из которой считается ``k(ρ)`` для цепи модели.
        """
        return SnowParams(
            enabled=self.enabled,
            density_new_kg_m3=self.density_new_kg_m3,
            density_max_kg_m3=self.density_max_kg_m3,
            compaction_tau_h=self.compaction_tau_h,
            density_from_weather=self.density_from_weather,
            observed_density_kg_m3=self.observed_density_kg_m3,
            slush=self.slush,
            slush_density_kg_m3=self.slush_density_kg_m3,
            soak_capillary_m=self.soak_capillary_m,
            soak_settle_density_kg_m3=self.soak_settle_density_kg_m3,
            rain_snow_threshold_c=self.rain_snow_threshold_c,
            max_depth_m=self.max_depth_m,
            storm_fresh_kg_m2=self.storm_fresh_kg_m2,
            storm_window_h=self.storm_window_h,
            smother_ice_m=self.smother_ice_m,
            wind_blow=self.wind_blow,
            wind_blow_threshold_ms=self.wind_blow_threshold_ms,
            wind_blow_rate_per_ms=self.wind_blow_rate_per_ms,
            wind_blow_density_kg_m3=self.wind_blow_density_kg_m3,
            k_snow_w_mk=k_snow_w_mk,
        )


def _parse_snow(root: Mapping[str, Any]) -> SnowConfig:
    """Разобрать ``snow``; проверяется и согласованность плотностей (FR-05)."""
    where = "snow"
    section = _section(root, where, "")
    _check_keys(section, _SNOW_KEYS, where)
    density_new = _number_field(
        section, "density_new_kg_m3", where, DEFAULT_DENSITY_NEW_KG_M3, exclusive_min=0.0
    )
    density_max = _number_field(
        section, "density_max_kg_m3", where, DEFAULT_DENSITY_MAX_KG_M3, exclusive_min=0.0
    )
    if density_new > density_max:
        _fail(
            f"{where}.density_new_kg_m3",
            f"свежий снег ({density_new:g} кг/м³) не может быть плотнее предела"
            f" уплотнения ({density_max:g} кг/м³)",
        )
    observed_density = _number_field(
        section,
        "observed_density_kg_m3",
        where,
        DEFAULT_OBSERVED_DENSITY_KG_M3,
        exclusive_min=0.0,
    )
    if not density_new <= observed_density < density_max:
        _fail(
            f"{where}.observed_density_kg_m3",
            f"плотность наблюдённого слоя ({observed_density:g} кг/м³) должна быть"
            f" в диапазоне [{density_new:g}, {density_max:g}) кг/м³: свежий снег"
            f" плотностью {density_new:g} кг/м³ закон уплотнения уже даёт, а предел"
            f" {density_max:g} кг/м³ им не достигается (1.8.E п.2)",
        )
    slush_density = _number_field(
        section,
        "slush_density_kg_m3",
        where,
        DEFAULT_SLUSH_DENSITY_KG_M3,
        exclusive_min=0.0,
    )
    if not density_max <= slush_density < RHO_W_KG_M3:
        _fail(
            f"{where}.slush_density_kg_m3",
            f"плотность снежуры ({slush_density:g} кг/м³) должна быть в диапазоне"
            f" [{density_max:g}, {RHO_W_KG_M3:g}) кг/м³: сухой слой уплотняется до"
            f" {density_max:g} кг/м³ и воду берёт, только пока легче её, а с плотностью"
            f" воды вода в порах уже не «в снегу», а вместо него (1.8.E п.9)",
        )
    if "soak_settle_density_kg_m3" in section:
        soak_settle_density = _number_field(
            section,
            "soak_settle_density_kg_m3",
            where,
            DEFAULT_SOAK_SETTLE_DENSITY_KG_M3,
            exclusive_min=0.0,
        )
    else:
        # Ключа нет — пропитанный низ не садится: садка равна плотности снежуры. Так
        # поднятая плотность снежуры второго числа не требует, и прежнее поведение
        # остаётся прежним (1.8.E п.9).
        soak_settle_density = slush_density
    if not slush_density <= soak_settle_density < RHO_W_KG_M3:
        _fail(
            f"{where}.soak_settle_density_kg_m3",
            f"плотность осевшего пропитанного низа ({soak_settle_density:g} кг/м³) должна быть"
            f" в диапазоне [{slush_density:g}, {RHO_W_KG_M3:g}) кг/м³: ниже плотности снежуры"
            f" низ «садиться» не может, а плотность воды — предел, при котором в порах уже не"
            f" снег со водой, а вода со снегом (1.8.E п.9)",
        )
    wind_blow_density = _number_field(
        section,
        "wind_blow_density_kg_m3",
        where,
        DEFAULT_WIND_BLOW_DENSITY_KG_M3,
        exclusive_min=0.0,
    )
    if wind_blow_density <= density_new:
        _fail(
            f"{where}.wind_blow_density_kg_m3",
            f"плотность, до которой снег сдувается ветром ({wind_blow_density:g} кг/м³),"
            f" должна быть больше плотности свежего снега ({density_new:g} кг/м³):"
            f" иначе рыхлость свежего слоя нулевая и снос не работает (1.8.E п.10)",
        )
    return SnowConfig(
        enabled=_bool_field(section, "enabled", where, True),
        density_new_kg_m3=density_new,
        density_max_kg_m3=density_max,
        density_from_weather=_bool_field(section, "density_from_weather", where, False),
        compaction_tau_h=_number_field(
            section, "compaction_tau_h", where, DEFAULT_COMPACTION_TAU_H, exclusive_min=0.0
        ),
        observed_density_kg_m3=observed_density,
        slush=_bool_field(section, "slush", where, True),
        slush_density_kg_m3=slush_density,
        soak_capillary_m=_number_field(
            section,
            "soak_capillary_m",
            where,
            DEFAULT_SOAK_CAPILLARY_M,
            minimum=0.0,
            maximum=1.0,
        ),
        soak_settle_density_kg_m3=soak_settle_density,
        rain_snow_threshold_c=_number_field(
            section,
            "rain_snow_threshold_c",
            where,
            DEFAULT_RAIN_SNOW_THRESHOLD_C,
            minimum=-10.0,
            maximum=10.0,
        ),
        max_depth_m=_number_field(
            section, "max_depth_m", where, DEFAULT_MAX_DEPTH_M, exclusive_min=0.0
        ),
        storm_fresh_kg_m2=_number_field(
            section, "storm_fresh_kg_m2", where, DEFAULT_STORM_FRESH_KG_M2, exclusive_min=0.0
        ),
        storm_window_h=_number_field(
            section, "storm_window_h", where, DEFAULT_STORM_WINDOW_H, exclusive_min=0.0
        ),
        smother_ice_m=_number_field(
            section, "smother_ice_m", where, DEFAULT_SMOTHER_ICE_M, exclusive_min=0.0
        ),
        wind_blow=_bool_field(section, "wind_blow", where, False),
        wind_blow_threshold_ms=_number_field(
            section,
            "wind_blow_threshold_ms",
            where,
            DEFAULT_WIND_BLOW_THRESHOLD_MS,
            minimum=0.0,
        ),
        wind_blow_rate_per_ms=_number_field(
            section,
            "wind_blow_rate_per_ms",
            where,
            DEFAULT_WIND_BLOW_RATE_PER_MS,
            minimum=0.0,
        ),
        wind_blow_density_kg_m3=wind_blow_density,
    )


#: Раздел ``melt`` (1.8.D): виды таяния приходят из :mod:`icewizard.melt`.
_MELT_KEYS: frozenset[str] = frozenset(
    {
        "model",
        "degree_factor_m_per_c_day",
        "solar",
        "albedo_ice",
        "albedo_snow",
    }
)


@dataclass(frozen=True)
class MeltConfig:
    """Раздел ``melt``: вид таяния, солнечный член и альбедо (1.8.D)."""

    model: str = "conductive"
    degree_factor_m_per_c_day: float = 0.005
    solar: bool = False
    albedo_ice: float = 0.5
    albedo_snow: float = 0.8

    def params(self) -> MeltParams:
        """Параметры таяния для :mod:`icewizard.melt` (1.8.D)."""
        return MeltParams(
            model=self.model,
            degree_factor_m_per_c_day=self.degree_factor_m_per_c_day,
            solar=self.solar,
            albedo_ice=self.albedo_ice,
            albedo_snow=self.albedo_snow,
        )


def _parse_melt(root: Mapping[str, Any]) -> MeltConfig:
    """Разобрать ``melt``; ``solar`` и альбедо — те же величины, что ждёт ядро ``energy``."""
    where = "melt"
    section = _section(root, where, "")
    _check_keys(section, _MELT_KEYS, where)
    return MeltConfig(
        model=_str_field(section, "model", where, "conductive", allowed=MELT_MODELS),
        degree_factor_m_per_c_day=_number_field(
            section, "degree_factor_m_per_c_day", where, 0.005, minimum=0.0
        ),
        solar=_bool_field(section, "solar", where, False),
        albedo_ice=_number_field(section, "albedo_ice", where, 0.5, minimum=0.0, maximum=1.0),
        albedo_snow=_number_field(section, "albedo_snow", where, 0.8, minimum=0.0, maximum=1.0),
    )


_DATA_KEYS: frozenset[str] = frozenset(
    {
        "min_coverage",
        "cache_dir",
        "request_timeout_s",
        "retries",
    }
)


@dataclass(frozen=True)
class DataConfig:
    """Раздел ``data``: покрытие данными, кэш, таймауты и повторы (FR-11)."""

    min_coverage: float = DEFAULT_MIN_COVERAGE
    cache_dir: str = "data/cache"
    request_timeout_s: float = 30.0
    retries: int = 3


def _parse_data(root: Mapping[str, Any]) -> DataConfig:
    """Разобрать ``data``: доля заполненных часов — 0…1 (FR-11)."""
    where = "data"
    section = _section(root, where, "")
    _check_keys(section, _DATA_KEYS, where)
    return DataConfig(
        min_coverage=_number_field(
            section, "min_coverage", where, DEFAULT_MIN_COVERAGE, minimum=0.0, maximum=1.0
        ),
        cache_dir=_str_field(section, "cache_dir", where, "data/cache"),
        request_timeout_s=_number_field(
            section, "request_timeout_s", where, 30.0, exclusive_min=0.0
        ),
        retries=_int_field(section, "retries", where, 3, minimum=0),
    )


_SAFETY_KEYS: frozenset[str] = frozenset({"min_ice_m", "comfortable_ice_m"})


@dataclass(frozen=True)
class SafetyConfig:
    """Раздел ``safety``: пороги толщины льда для предупреждений (FR-39).

    Значения по умолчанию берутся из :mod:`icewizard.ranking`: там они и применяются
    (фильтр FR-25), поэтому источник чисел один.
    """

    min_ice_m: float = DEFAULT_MIN_ICE_M
    comfortable_ice_m: float = DEFAULT_COMFORTABLE_ICE_M


def _parse_safety(root: Mapping[str, Any]) -> SafetyConfig:
    """Разобрать ``safety``: удобная толщина не может быть меньше безопасной (FR-05)."""
    where = "safety"
    section = _section(root, where, "")
    _check_keys(section, _SAFETY_KEYS, where)
    min_ice_m = _number_field(section, "min_ice_m", where, DEFAULT_MIN_ICE_M, exclusive_min=0.0)
    comfortable_ice_m = _number_field(
        section, "comfortable_ice_m", where, DEFAULT_COMFORTABLE_ICE_M, exclusive_min=0.0
    )
    if comfortable_ice_m < min_ice_m:
        _fail(
            f"{where}.comfortable_ice_m",
            f"удобная толщина {comfortable_ice_m:g} м меньше безопасной {min_ice_m:g} м",
        )
    return SafetyConfig(min_ice_m=min_ice_m, comfortable_ice_m=comfortable_ice_m)


@dataclass(frozen=True)
class Thresholds:
    """Пороги локации после наследования «глобальное → локальное» (ICE-34)."""

    min_ice_m: float
    comfortable_ice_m: float
    snow_max_m: float

    def ranking(self) -> RankingThresholds:
        """Пороги в том виде, который принимает ранжирование (ICE-42, FR-23, FR-25)."""
        return RankingThresholds(
            min_ice_m=self.min_ice_m,
            comfortable_ice_m=self.comfortable_ice_m,
            snow_max_m=self.snow_max_m,
        )


#: Ключи порогов, которые локация может переопределить (1.6, ICE-34).
THRESHOLD_KEYS: frozenset[str] = frozenset({"min_ice_m", "comfortable_ice_m", "snow_max_m"})


def _parse_threshold_overrides(section: Mapping[str, Any], where: str) -> dict[str, float]:
    """Прочитать ``thresholds`` локации: только те ключи, что заданы явно (ICE-34)."""
    if section.get("thresholds") is None:
        return {}
    spot = f"{where}.thresholds"
    raw = _mapping(section["thresholds"], spot)
    _check_keys(raw, THRESHOLD_KEYS, spot)
    values: dict[str, float] = {}
    for key in sorted(THRESHOLD_KEYS & set(raw)):
        values[key] = _number_field(raw, key, spot, exclusive_min=0.0)
    return values


def _resolve_thresholds(
    safety: SafetyConfig, snow: SnowConfig, overrides: Mapping[str, float], where: str
) -> Thresholds:
    """Слить пороги «глобальное → локальное» и проверить согласованность (ICE-34, FR-05)."""
    min_ice_m = overrides.get("min_ice_m", safety.min_ice_m)
    comfortable_ice_m = overrides.get("comfortable_ice_m", safety.comfortable_ice_m)
    snow_max_m = overrides.get("snow_max_m", snow.max_depth_m)
    if comfortable_ice_m < min_ice_m:
        _fail(
            f"{where}.thresholds.comfortable_ice_m",
            f"удобная толщина {comfortable_ice_m:g} м меньше безопасной {min_ice_m:g} м",
        )
    return Thresholds(
        min_ice_m=min_ice_m, comfortable_ice_m=comfortable_ice_m, snow_max_m=snow_max_m
    )


#: Форматы файла отчёта (FR-30). Список форматов объявлен в :mod:`icewizard.report`
#: рядом с рендерерами: схема конфигурации проверяет ключ по тому же набору, из
#: которого берётся рендер, — второй список неизбежно разошёлся бы (Q11).
REPORT_FORMATS: frozenset[str] = FILE_FORMATS

_FILE_KEYS: frozenset[str] = frozenset({"path", "format", "font"})
_DELIVERY_KEYS: frozenset[str] = frozenset({"out", "file", "time_zone"})


@dataclass(frozen=True)
class FileDelivery:
    """Вывод в файл: путь с подстановкой ``{date}``, формат и шрифт PDF (FR-30).

    ``{date}`` заменяется штампом момента расчёта, а не последними сутками окна
    (FR-30): пояс штампа — ``DeliveryConfig.time_zone``.

    ``font`` — путь к TrueType-файлу с кириллицей для формата ``pdf`` (ICE-74, Q17):
    у четырнадцати базовых шрифтов PDF её нет, поэтому в файл вкладывается
    подмножество системного шрифта. Пусто (по умолчанию) — шрифт ищется среди
    системных сам (:func:`~icewizard.report.truetype.load_font`): на другой машине
    он найдётся по своему пути, и конфиг переезжает без правок.
    """

    path: str = "reports/ice-wizard-{date}.md"
    format: str = "md"
    font: str | None = None


@dataclass(frozen=True)
class DeliveryConfig:
    """Раздел ``delivery``: способы вывода — консоль и файл (FR-29, FR-30).

    ``time_zone`` — пояс штампа времени в имени файла отчёта: он попадает туда,
    где стоит ``{date}``. По умолчанию UTC: имя файла — вещь машинная, и без
    настройки оно не должно зависеть от того, на какой машине шёл прогон. Это
    не ``general.timezone``: тот задаёт пояс расчёта, отчёта и станции rp5, а
    здесь речь только о названии файла (у каталога отчётов свои привычки).
    """

    out: tuple[str, ...] = ("console",)
    file: FileDelivery = field(default_factory=FileDelivery)
    time_zone: str = "UTC"


def _parse_out(section: Mapping[str, Any], where: str) -> tuple[str, ...]:
    """Прочитать ``delivery.out``: ``console`` или ``file:PATH`` (FR-29)."""
    if section.get("out") is None:
        return ("console",)
    spot = f"{where}.out"
    items: list[str] = []
    for raw in _sequence(section["out"], spot):
        if not isinstance(raw, str) or not raw.strip():
            _fail(spot, f"ожидалась непустая строка, получено {_describe(raw)}")
        item = raw.strip()
        if item != "console" and not item.startswith("file:"):
            _fail(spot, f"неизвестный способ вывода {item!r}: console или file:PATH")
        if item.startswith("file:") and not item[len("file:") :].strip():
            _fail(spot, "после file: нужен путь")
        items.append(item)
    if not items:
        _fail(spot, "список способов вывода пуст")
    return tuple(items)


def _parse_delivery(root: Mapping[str, Any]) -> DeliveryConfig:
    """Разобрать ``delivery``: способы вывода и параметры файла (FR-29, FR-30)."""
    where = "delivery"
    section = _section(root, where, "")
    _check_keys(section, _DELIVERY_KEYS, where)

    file_section = _section(section, "file", where)
    _check_keys(file_section, _FILE_KEYS, f"{where}.file")
    file_delivery = FileDelivery(
        path=_str_field(file_section, "path", f"{where}.file", "reports/ice-wizard-{date}.md"),
        format=_str_field(file_section, "format", f"{where}.file", "md", allowed=REPORT_FORMATS),
        font=_optional_str_field(file_section, "font", f"{where}.file"),
    )

    return DeliveryConfig(
        out=_parse_out(section, where),
        file=file_delivery,
        time_zone=validate_timezone(
            _str_field(section, "time_zone", where, "UTC"), f"{where}.time_zone"
        ),
    )


# --- Провайдеры (FR-03) -------------------------------------------------------

_ENDPOINT_KEYS: frozenset[str] = frozenset({"latitude", "longitude", "code"})
#: Ключи записи источника: одинаковы и у записи раздела ``providers[]``, и у описания,
#: вложенного в локацию (``locations[].provider``) — там ``id`` необязателен.
PROVIDER_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "type",
        "station_code",
        "settlement",
        "archive",
        "forecast",
        "options",
    }
)

#: Имена, которые источник получает из самой записи (раздел ``providers[]`` или описание,
#: вложенное в локацию): занимать их в свободном словаре ``options`` нельзя — иначе неясно,
#: какое значение победило.
#: ``timezone`` здесь нет: ``options.timezone`` осознанно переопределяет общий пояс
#: станции (``general.timezone``).
PROVIDER_PARAM_NAMES: frozenset[str] = frozenset(
    {
        "id",
        "type",
        "station_code",
        "settlement",
        "archive",
        "forecast",
        "archive_latitude",
        "archive_longitude",
        "archive_code",
        "forecast_latitude",
        "forecast_longitude",
        "forecast_code",
        "options",
    }
)


@dataclass(frozen=True)
class ProviderEndpoint:
    """Точка запроса: координаты и/или код точки; архив и прогноз задаются раздельно (FR-03)."""

    latitude: float | None = None
    longitude: float | None = None
    code: str | None = None

    def __str__(self) -> str:
        """Короткое описание точки: ``55.83135/37.62204`` или ``27612``."""
        parts: list[str] = []
        if self.latitude is not None and self.longitude is not None:
            parts.append(f"{self.latitude:.5f}/{self.longitude:.5f}")
        if self.code:
            parts.append(self.code)
        return ", ".join(parts)


def _parse_endpoint(raw: object, where: str) -> ProviderEndpoint:
    """Разобрать точку провайдера: координаты вместе либо код точки."""
    section = _mapping(raw, where)
    if {"lat", "lon"} & set(section):
        _fail(where, "у точки провайдера координаты называются latitude/longitude (не lat/lon)")
    _check_keys(section, _ENDPOINT_KEYS, where)
    latitude = (
        None
        if section.get("latitude") is None
        else _number_field(section, "latitude", where, minimum=-90.0, maximum=90.0)
    )
    longitude = (
        None
        if section.get("longitude") is None
        else _number_field(section, "longitude", where, minimum=-180.0, maximum=180.0)
    )
    if (latitude is None) != (longitude is None):
        _fail(where, "latitude и longitude задаются только вместе")
    code = None if section.get("code") is None else _str_field(section, "code", where)
    if latitude is None and code is None:
        _fail(where, "точка пуста: нужны latitude/longitude или code")
    return ProviderEndpoint(latitude=latitude, longitude=longitude, code=code)


@dataclass(frozen=True)
class ProviderConfig:
    """Источник данных (FR-03): тип из реестра, код станции, точки архива и прогноза."""

    id: str
    type: str
    station_code: str
    archive: ProviderEndpoint
    forecast: ProviderEndpoint
    settlement: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)


def _parse_provider(
    raw: object,
    where: str,
    declared_types: frozenset[str],
    *,
    default_id: str | None = None,
) -> ProviderConfig:
    """Разобрать запись источника; тип проверяется по реестру источников (FR-03).

    Одна и та же запись читается и из раздела ``providers[]``, и из описания, вложенного в
    локацию: у вложенного ``id`` необязателен — без него источник называется по ``id``
    локации (``default_id``), потому что запись уже привязана к одному водоёму.
    """
    section = _mapping(raw, where)
    _check_keys(section, PROVIDER_KEYS, where)
    provider_type = _str_field(section, "type", where, required=True)
    if provider_type not in declared_types:
        known = ", ".join(sorted(declared_types))
        _fail(f"{where}.type", f"неизвестный тип источника {provider_type!r}; известны: {known}")
    for key in ("archive", "forecast"):
        if section.get(key) is None:
            _fail(where, f"обязательная точка {key!r} отсутствует (FR-03)")
    options_raw = section.get("options")
    options = {} if options_raw is None else dict(_mapping(options_raw, f"{where}.options"))
    reserved = sorted(set(options) & PROVIDER_PARAM_NAMES)
    if reserved:
        _fail(
            f"{where}.options.{reserved[0]}",
            "имя занято записью источника (id/type/station_code/settlement/archive/forecast "
            "и координаты точек): свободный параметр переименуйте",
        )
    if section.get("id") is None and default_id is not None:
        provider_id = default_id
    else:
        provider_id = _str_field(section, "id", where, required=True)
    return ProviderConfig(
        id=provider_id,
        type=provider_type,
        station_code=_str_field(section, "station_code", where, required=True),
        archive=_parse_endpoint(section["archive"], f"{where}.archive"),
        forecast=_parse_endpoint(section["forecast"], f"{where}.forecast"),
        settlement=(
            None if section.get("settlement") is None else _str_field(section, "settlement", where)
        ),
        options=options,
    )


def _provider_reference(raw: object, where: str) -> str:
    """Прочитать ссылку локации на запись ``providers[]``: это строка (FR-03, FR-05)."""
    if not isinstance(raw, str):
        _fail(
            where,
            "ожидалась ссылка на providers[].id (строка) или описание источника (словарь), "
            f"получено {_describe(raw)}",
        )
    text = raw.strip()
    if not text:
        _fail(where, "пустая строка вместо ссылки на providers[].id")
    return text


class _ProviderPool:
    """Источники конфига: раздел ``providers[]`` и описания, вложенные в локации (FR-03).

    Основная форма — источник описан в самой локации (``locations[].provider`` — словарь):
    у водоёма источник один, отдельная строка ему не нужна. Раздел ``providers`` остаётся
    для второго случая: одна станция (или один пункт прогноза) обслуживает несколько
    водоёмов, и тогда локации ссылаются на её ``id`` строкой. Обе формы дают один список
    :attr:`Config.providers`, а локация после разбора знает только ``id`` источника
    (:meth:`Config.provider_for`), поэтому дальше по коду разницы между формами нет.
    """

    def __init__(self, declared_types: frozenset[str]) -> None:
        self.declared_types = declared_types
        self._items: list[ProviderConfig] = []
        self._spots: dict[str, str] = {}
        self._references: set[str] = set()

    @property
    def items(self) -> tuple[ProviderConfig, ...]:
        """Разобранные источники: порядок — как в файле (сначала ``providers[]``)."""
        return tuple(self._items)

    def add(
        self, provider: ProviderConfig, where: str, *, reference: bool = False
    ) -> ProviderConfig:
        """Добавить источник; повтор ``id`` — ошибка (FR-05).

        ``reference=True`` помечает записи раздела ``providers``: ссылаться строкой можно
        только на них, поэтому опечатка в ссылке видна сразу, а не «после разбора локации».
        """
        previous = self._spots.get(provider.id)
        if previous is not None:
            _fail(f"{where}.id", f"дубликат id {provider.id!r} (первый — {previous})")
        self._spots[provider.id] = where
        self._items.append(provider)
        if reference:
            self._references.add(provider.id)
        return provider

    def resolve(self, raw: object, where: str, location_id: str) -> str:
        """Разобрать ``locations[].provider``: словарь — описание, строка — ссылка (FR-03).

        Вложенное описание проходит тот же разбор, что и запись раздела ``providers[]``;
        без ``id`` источник называется по ``id`` локации.
        """
        if isinstance(raw, Mapping):
            parsed = _parse_provider(raw, where, self.declared_types, default_id=location_id)
            return self.add(parsed, where).id
        provider_id = _provider_reference(raw, where)
        if provider_id not in self._references:
            if self._references:
                known = ", ".join(sorted(self._references))
                _fail(
                    where,
                    f"провайдер {provider_id!r} не описан в разделе providers; известны: {known}",
                )
            _fail(
                where,
                f"провайдер {provider_id!r} не описан в разделе providers: опишите источник прямо "
                "здесь (словарём) или добавьте раздел providers",
            )
        return provider_id


# --- Локации (FR-02) ----------------------------------------------------------

#: Варианты ``initial_state`` (ровно один из них): авто, замер толщины, температура воды.
INITIAL_STATE_KINDS: frozenset[str] = frozenset({"auto", "ice_thickness", "water_temp"})

_INITIAL_STATE_KEYS: frozenset[str] = frozenset({"date", "ice_thickness_m", "water_temp_c"})
_MEASUREMENT_KEYS: frozenset[str] = frozenset(
    {"date", "hour", "snow_depth_m", "ice_thickness_m", "slush", "slush_depth_m"}
)

LOCATION_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "lat",
        "lon",
        "depth_m",
        "provider",
        "timezone",
        "initial_state",
        "measurements",
        "thresholds",
        "hazards",
        "notes",
    }
)


@dataclass(frozen=True)
class InitialState:
    """Стартовое состояние локации: ``auto``, замер толщины или температура воды (1.6).

    Ноль льда стартовым состоянием быть не может: это не «старт», а пустая вода,
    и её ведёт ``auto``, ищущий ледостав в архиве. Полевой замер — другое дело:
    там ноль означает, что владелец своими глазами увидел открытую воду под снегом
    (:class:`Measurement`).
    """

    kind: str = "auto"
    date: date | None = None
    ice_thickness_m: float | None = None
    water_temp_c: float | None = None

    @property
    def explicit(self) -> bool:
        """Задано ли состояние явно (не ``auto``)."""
        return self.kind != "auto"


@dataclass(frozen=True)
class Measurement:
    """Полевое наблюдение ``{date, hour?, snow_depth_m, ice_thickness_m?, slush?, …}`` (1.6).

    Наблюдение (FR-02, FR-14) — это то, что владелец увидел на льду своими глазами, поэтому
    толщина снега в нём **обязательна** (снег на льду измерить можно всегда), а
    толщина льда — **необязательна**: ``None`` означает «не измерена», а не ноль
    (P7). Замер может сказать и «льда нет» — ``ice_thickness_m: 0``: тогда снег
    лежит не на льду, а в воде (снежура, 1.8.E п.9), и лёд с этого часа считается
    нулевым. Снег задаёт слой снега на момент наблюдения (1.8.A), а измеренный лёд —
    толщину ``h0`` и час старта расчёта.

    ``slush`` — снежура в наблюдении: владелец увидел, что снег пропитан водой
    (1.8.E п.9). Место слоя называет измеренный лёд: лёд есть — снежура на льду, лёд
    измерен нулём — снежура в воде. Смысл тот же, что у снежуры в расчёте, но здесь
    она **наблюдение**, а не следствие критерия затопления: мокрый снег видно глазами
    и тогда, когда лёд по своей массе слоя не утонул бы. Слой заводится пропитанным
    (:meth:`~icewizard.snow.SnowCover.soaked`), и первым морозом его вода уходит в лёд.

    ``slush_depth_m`` — сколько именно мокрого: толщина пропитанного водой **низа**
    слоя (ICE-132). Поле необязательно и по умолчанию нулевое — слой замера сухой.
    Толщина наблюдения (``snow_depth_m``) при этом остаётся толщиной **всего** слоя:
    ``{snow_depth_m: 0.08, slush_depth_m: 0.03}`` читается как «восемь сантиметров снега,
    из них нижние три пропитаны водой», лежащие на льду, — верх над ними остаётся
    сухим снегом (:meth:`~icewizard.snow.SnowCover.soaked_to_depth`). Написанное вместе
    с ``slush: true`` поле решает само: ``slush: true`` без толщины называет мокрым
    слой целиком, а с толщиной — только названную часть (мокрым оно становится тем же,
    так что оба поля вместе верны и не спорят). При ``ice_thickness_m: 0`` слой лежит
    в воде и пропитан целиком — названная толщина низа внутри такого замера сама себе
    противоречит, и это ошибка конфига (P7).

    ``hour`` — час замера по часам локации (``locations[].timezone``, FR-32), 0…23;
    без него замер читается как «в начале суток» — ровно так, как его читали до
    появления поля, поэтому старые записи ``date`` остаются верными (1.10). Час
    важен потому, что ряд расчёта часовой, а полевой замер — минута внутри часа:
    по часу замер встаёт в ряд, и полоса считается заново с него, а не с суток
    целиком (1.6).
    """

    date: date
    snow_depth_m: float
    ice_thickness_m: float | None = None
    """Толщина льда, м; ``None`` — не измерена, ``0`` — «льда нет» (снежура на воде, 1.8.E п.9)."""

    hour: int = 0

    slush: bool = False
    """Снежура: наблюдённый снег пропитан водой (1.8.E п.9). Место слоя задаёт лёд.

    Без :attr:`slush_depth_m` — весь слой: ``slush: true`` говорит о слое в целом.
    """

    slush_depth_m: float = 0.0
    """Толщина пропитанного водой низа слоя, м (ICE-132); ``0`` — слой сухой.

    Больше толщины снега (:attr:`snow_depth_m`) её быть не может: пропитать больше,
    чем есть в слое, нечем (P7). Толщина названа — слой замера снежура и без флага.
    """

    def moment(self, tz_name: str | None = None) -> datetime:
        """Момент замера в UTC: час задан по часам локации, а ряды живут в UTC (FR-32).

        Пояса может не быть в окружении (Windows без ``tzdata``) — тогда замер
        читается как UTC, тем же правилом, что и сутки отчёта: время не
        выдумывается вслепую, а берётся так, как его посчитали (P7, NFR-5).
        """
        zone = local_zone(tz_name)
        return datetime(
            self.date.year, self.date.month, self.date.day, self.hour, tzinfo=zone
        ).astimezone(timezone.utc)


def _parse_initial_state(raw: object, where: str) -> InitialState:
    """Разобрать ``initial_state``: варианты взаимно исключают друг друга (1.6, FR-02)."""
    if raw is None:
        return InitialState()
    if isinstance(raw, str):
        text = _str_field(
            {"initial_state": raw}, "initial_state", where, allowed=INITIAL_STATE_KINDS
        )
        if text != "auto":
            _fail(where, f"строкой можно задать только 'auto', получено {text!r}")
        return InitialState()
    section = _mapping(raw, where)
    _check_keys(section, _INITIAL_STATE_KEYS, where)
    has_ice = section.get("ice_thickness_m") is not None
    has_water = section.get("water_temp_c") is not None
    if has_ice and has_water:
        _fail(where, "ice_thickness_m и water_temp_c взаимно исключают друг друга (1.6)")
    if not has_ice and not has_water:
        _fail(where, "нужен один из вариантов: ice_thickness_m или water_temp_c")
    return InitialState(
        kind="ice_thickness" if has_ice else "water_temp",
        date=_date_field(section, "date", where, required=True),
        ice_thickness_m=(
            None
            if not has_ice
            else _number_field(section, "ice_thickness_m", where, exclusive_min=0.0, maximum=3.0)
        ),
        water_temp_c=(
            None
            if not has_water
            else _number_field(section, "water_temp_c", where, minimum=-5.0, maximum=40.0)
        ),
    )


def _parse_measurements(section: Mapping[str, Any], where: str) -> tuple[Measurement, ...]:
    """Разобрать полевые наблюдения ``{date, hour?, snow_depth_m, ice_thickness_m?, slush?}``.

    Схема 1.6: толщина снега обязательна (в том числе нулевая — «снега на льду нет»),
    толщина льда необязательна: измерить её удаётся не всегда, и отсутствие измерения не
    превращается в ноль (P7). Ноль в ``ice_thickness_m`` — это измерение, а не
    пропуск: «льда нет», и снег такого замера лежит в воде (снежура, 1.8.E п.9).
    Толщины ограничены сверху разумным пределом: замер в сантиметрах вместо метров
    иначе прошёл бы как «снег 50 м». Час замера — 0…23 по часам локации; без него
    замер встаёт в начало своих суток (1.10). ``slush`` (по умолчанию ``false``) —
    наблюдённая снежура: снег такого замера заводится пропитанным водой (1.8.E п.9).

    ``slush_depth_m`` (по умолчанию ``0``) называет толщину **низа** слоя, который
    пропитан водой (ICE-132): по полю видно не только «мокро», но и «сколько» —
    ``{snow_depth_m: 0.08, slush_depth_m: 0.03}``. Больше толщины снега она быть не
    может (пропитать нечего), а вместе с ``ice_thickness_m: 0`` — не может вовсе: слой
    в воде пропитан целиком, и названный низ ему противоречит. И то и другое — ошибка
    конфига, а не «почти правда» (P7).

    Двух замеров на один час у локации быть не может (1.6): ряд расчёта часовой,
    и заводить его дважды в одном часу нечем — какой из замеров верен, конфиг не
    говорит. Это ошибка конфигурации, а не повод молча взять последний (P7).
    """
    if section.get("measurements") is None:
        return ()
    spot = f"{where}.measurements"
    items: list[Measurement] = []
    seen: dict[tuple[date, int], int] = {}
    for index, raw in enumerate(_sequence(section["measurements"], spot)):
        item_where = f"{spot}[{index}]"
        item = _mapping(raw, item_where)
        _check_keys(item, _MEASUREMENT_KEYS, item_where)
        ice_measured = item.get("ice_thickness_m") is not None
        ice_thickness_m = (
            None
            if not ice_measured
            else _number_field(item, "ice_thickness_m", item_where, minimum=0.0, maximum=3.0)
        )
        snow_depth_m = _number_field(
            item, "snow_depth_m", item_where, required=True, minimum=0.0, maximum=1.0
        )
        slush_depth_m = _number_field(
            item, "slush_depth_m", item_where, minimum=0.0, maximum=1.0
        )
        if slush_depth_m > snow_depth_m:
            _fail(
                f"{item_where}.slush_depth_m",
                f"мокрый низ слоя ({slush_depth_m:g} м) глубже самого снега "
                f"({snow_depth_m:g} м): пропитать больше, чем в слое есть, нечем (1.8.E п.9)",
            )
        if slush_depth_m > 0.0 and ice_thickness_m is not None and ice_thickness_m <= 0.0:
            _fail(
                f"{item_where}.slush_depth_m",
                "слой замера лежит в воде (ice_thickness_m: 0) и пропитан целиком: "
                "толщина мокрого низа у такого замера ничего не называет (1.8.E п.9)",
            )
        parsed = Measurement(
            date=_date_field(item, "date", item_where, required=True),
            snow_depth_m=snow_depth_m,
            ice_thickness_m=ice_thickness_m,
            hour=_int_field(item, "hour", item_where, minimum=0, maximum=23),
            slush=_bool_field(item, "slush", item_where, False),
            slush_depth_m=slush_depth_m,
        )
        key = (parsed.date, parsed.hour)
        if key in seen:
            _fail(
                item_where,
                f"замер на {parsed.date.isoformat()} {parsed.hour:02d}:00 уже задан "
                f"(measurements[{seen[key]}]): час у замера один, и два замера в один "
                "час ряд не заводят (1.6)",
            )
        seen[key] = index
        items.append(parsed)
    return tuple(items)


@dataclass(frozen=True)
class LocationConfig:
    """Водоём (FR-02): положение, глубина, провайдер, старт сезона и локальные пороги."""

    id: str
    name: str
    lat: float
    lon: float
    depth_m: float
    provider: str
    timezone: str
    initial_state: InitialState
    thresholds: Thresholds
    measurements: tuple[Measurement, ...] = ()
    hazards: tuple[str, ...] = ()
    notes: str | None = None

    def latest_measurement(self, before: datetime) -> Measurement | None:
        """Последнее полевое наблюдение строго до момента ``before`` (1.6: «от замера»).

        Сравниваются моменты, а не даты: замер, стоящий на начало суток ``before``,
        не перебивает замер вчерашнего вечера, а замер с часом внутри суток —
        перебивает (1.10). Моменты считаются по часам локации
        (``locations[].timezone``, FR-32) — тем же поясом, по которому замер
        встаёт в ряд расчёта, иначе отбор кандидата и его место в ряду разошлись бы.

        Сюда попадает и наблюдение без толщины льда: снег в нём измерен, и слой
        снега задаётся по нему, а лёд берётся из ``initial_state`` или авто-старта
        (1.8.A).
        """
        earlier = [item for item in self.measurements if item.moment(self.timezone) < before]
        return max(earlier, key=lambda item: item.moment(self.timezone), default=None)


def _parse_location(
    raw: object,
    where: str,
    general: GeneralConfig,
    providers: _ProviderPool,
    safety: SafetyConfig,
    snow: SnowConfig,
) -> LocationConfig:
    """Разобрать ``locations[]``: диапазоны, источник данных и пороги (FR-02, FR-03)."""
    section = _mapping(raw, where)
    _check_keys(section, LOCATION_KEYS, where)
    if section.get("provider") is None:
        _fail(f"{where}.provider", "обязательное поле 'provider' отсутствует (FR-03)")
    location_id = _str_field(section, "id", where, required=True)
    provider_id = providers.resolve(section["provider"], f"{where}.provider", location_id)
    return LocationConfig(
        id=location_id,
        name=_str_field(section, "name", where, required=True),
        lat=_number_field(section, "lat", where, required=True, minimum=-90.0, maximum=90.0),
        lon=_number_field(section, "lon", where, required=True, minimum=-180.0, maximum=180.0),
        depth_m=_number_field(section, "depth_m", where, required=True, exclusive_min=0.0),
        provider=provider_id,
        timezone=(
            general.timezone
            if section.get("timezone") is None
            else validate_timezone(_str_field(section, "timezone", where), f"{where}.timezone")
        ),
        initial_state=_parse_initial_state(section.get("initial_state"), f"{where}.initial_state"),
        thresholds=_resolve_thresholds(
            safety, snow, _parse_threshold_overrides(section, where), where
        ),
        measurements=_parse_measurements(section, where),
        hazards=_str_list(section, "hazards", where),
        notes=None if section.get("notes") is None else _str_field(section, "notes", where),
    )


# --- Итоговый конфиг ----------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """Разобранная конфигурация: разделы 1.6 в СИ, пороги локаций уже унаследованы (ICE-34)."""

    general: GeneralConfig
    models: Mapping[str, Mapping[str, Any]]
    onset: OnsetConfig | None
    snow: SnowConfig
    melt: MeltConfig
    data: DataConfig
    safety: SafetyConfig
    delivery: DeliveryConfig
    providers: tuple[ProviderConfig, ...]
    locations: tuple[LocationConfig, ...]
    version: int = CONFIG_VERSION
    source: str = "config.yaml"

    def provider(self, provider_id: str) -> ProviderConfig:
        """Источник по ``id``: свой у ``providers[]``, у вложенного — ``id`` локации."""
        for item in self.providers:
            if item.id == provider_id:
                return item
        _fail("providers", f"провайдер {provider_id!r} не найден")

    def location(self, location_id: str) -> LocationConfig:
        """Локация по ``id``; неизвестная — ошибка конфигурации."""
        for item in self.locations:
            if item.id == location_id:
                return item
        _fail("locations", f"локация {location_id!r} не найдена")

    def provider_for(self, location: LocationConfig) -> ProviderConfig:
        """Источник локации: ``locations[].provider`` (вложенное описание или ссылка)."""
        return self.provider(location.provider)

    def build_provider(self, provider: ProviderConfig) -> WeatherProvider:
        """Создать источник по записи конфига: реестр по ``type`` плюс свободные ``options``.

        Общие поля записи передаются всегда, свободные ``options`` источника — как есть
        (``options.timezone`` переопределяет общий пояс станции). Источник берёт из
        параметров нужные и остальные игнорирует, поэтому новый источник не требует
        правок здесь (NFR-10); неизвестный тип — :class:`~icewizard.providers.UnknownProviderError`.
        """
        params: dict[str, Any] = {
            "id": provider.id,
            "station_code": provider.station_code,
            "settlement": provider.settlement,
            "archive_latitude": provider.archive.latitude,
            "archive_longitude": provider.archive.longitude,
            "archive_code": provider.archive.code,
            "forecast_latitude": provider.forecast.latitude,
            "forecast_longitude": provider.forecast.longitude,
            "forecast_code": provider.forecast.code,
            "timezone": self.general.timezone,
        }
        params.update(provider.options)
        return create_provider(provider.type, **params)

    def snow_for(self, location: LocationConfig) -> SnowConfig:
        """Снег для локации: ``thresholds.snow_max_m`` переопределяет отсечку (ICE-34)."""
        return replace(self.snow, max_depth_m=location.thresholds.snow_max_m)

    def snow_params(self, location: LocationConfig) -> SnowParams:
        """Параметры снега локации для :mod:`icewizard.snow` (1.8.E).

        Берётся раздел ``snow`` с отсечкой локации (:meth:`snow_for`), а опорная
        теплопроводность — из ``models.energy.k_snow_w_mk``: ``k_snow(ρ)``
        участвует в той же цепи, что ``k_ice``, поэтому её значение живёт рядом с
        параметрами ядра (1.8.E п.3).
        """
        k_snow = float(self.models.get("energy", {}).get("k_snow_w_mk", K_SNOW_W_MK_DEFAULT))
        return self.snow_for(location).params(k_snow_w_mk=k_snow)

    def melt_params(self) -> MeltParams:
        """Параметры таяния из раздела ``melt`` (1.8.D)."""
        return self.melt.params()

    def ranking_params(self) -> RankingParams:
        """Параметры ранжирования: порог покрытия ряда ``data.min_coverage`` (FR-25).

        Порогов толщины здесь нет: они задаются по локации
        (:meth:`Thresholds.ranking`, ICE-34), а в этом объекте — только то, что
        одинаково для всего прогона (1.4.E). Настроек пригодности тоже нет
        (ICE-116): жёстких фильтров рейтинга больше не существует, и настраивать
        нечего.
        """
        return RankingParams(min_coverage=self.data.min_coverage)

    def model(self, name: str | None = None, *, with_melt: bool = False) -> IceModel:
        """Собрать модель: ``general.model`` или названную (``models.<имя>``), 1.8.D.

        Без ``name`` берётся модель, выбранная в ``general.model``; с ``name`` —
        любая из реестра тем же порядком сборки. Второй вход нужен «коридору»
        отчёта (ICE-50): пресеты ``stefan``/``ashton``/``ajne`` считаются по тем
        же данным и с теми же параметрами, что ядро.

        Без ``with_melt`` возвращается выбранная модель роста: ядру ``energy``
        ветвь таяния не нужна (обе ветви — одно уравнение), пресеты работают как
        табличные формулы. С ``with_melt`` модель оборачивается в
        :class:`~icewizard.melt.MeltAwareModel`: пресеты получают таяние 1.8.D, а
        ядро не меняется численно. Наличие ``melt.model: none`` видно по имени
        модели (``energy+none``) — повод для предупреждения в отчёте.

        Неизвестное имя даёт :class:`~icewizard.models.UnknownModelError`: пустой
        набор параметров молча подставил бы другую модель (P7).
        """
        chosen = self.general.model if name is None else name
        values = dict(self.models.get(chosen, {}))
        if chosen == "energy":
            values.update(
                solar=self.melt.solar,
                albedo_ice=self.melt.albedo_ice,
                albedo_snow=self.melt.albedo_snow,
            )
        params_cls = MODEL_PARAMS.get(chosen)
        base = create_model(chosen, None if params_cls is None else params_cls(**values))
        if not with_melt:
            return base
        return wrap_with_melt(base, self.melt.params())


# --- Разбор конфигурации ------------------------------------------------------


def _params_fields(name: str) -> frozenset[str]:
    """Имена параметров модели: поля датакласса ``MODEL_PARAMS[name]`` (``EnergyParams``)."""
    return frozenset(field_.name for field_ in fields(MODEL_PARAMS[name]))


def _check_param_value(name: str, key: str, value: object, where: str) -> None:
    """Проверить тип параметра модели по аннотации её датакласса (FR-04)."""
    expected = get_type_hints(MODEL_PARAMS[name])[key]
    spot = f"{where}.{key}"
    if expected is bool:
        if not isinstance(value, bool):
            _fail(spot, f"ожидался true или false, получено {_describe(value)}")
    elif expected in (float, int):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _fail(spot, f"ожидалось число, получено {_describe(value)}")
    elif expected is str:
        if not isinstance(value, str):
            _fail(spot, f"ожидалась строка, получено {_describe(value)}")
    elif value is None:
        _fail(spot, "пусто (null)")


def _parse_models(root: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Разобрать ``models``: имена моделей из реестра, ключи — из полей параметров (FR-04)."""
    where = "models"
    section = _section(root, where, "")
    _check_keys(section, frozenset(MODEL_REGISTRY), where)
    parsed: dict[str, dict[str, Any]] = {}
    for name in sorted(section):
        spot = f"{where}.{name}"
        aliases = MODEL_PARAM_ALIASES.get(name, {})
        values: dict[str, Any] = {}
        for key, value in _mapping(section[name], spot).items():
            field_name = aliases.get(key, key)
            if field_name in values:
                _fail(f"{spot}.{key}", f"параметр уже задан выше как {field_name!r}")
            values[field_name] = value
        allowed = _params_fields(name)
        if name == "energy":
            misplaced = sorted(MELT_OWNED_PARAMS & set(values))
            if misplaced:
                _fail(
                    spot,
                    f"параметры {', '.join(misplaced)} задаются в разделе melt (1.8.D)",
                )
            allowed = allowed - MELT_OWNED_PARAMS
        _check_keys(values, allowed, spot)
        for key, value in values.items():
            _check_param_value(name, key, value, spot)
        parsed[name] = values
    return parsed


def _parse_providers(root: Mapping[str, Any]) -> _ProviderPool:
    """Открыть источники данных: раздел ``providers`` — необязательный список (FR-03).

    Раздел нужен, когда одна станция (или один пункт прогноза) обслуживает несколько
    водоёмов: тогда локации ссылаются на её ``id`` строкой. Пустой раздел — ошибка
    (писать его незачем), отсутствующий — нормален: источник описывается в самой локации.
    """
    where = "providers"
    pool = _ProviderPool(frozenset(declared_provider_types()))
    raw = root.get(where)
    if raw is None:
        return pool
    items = _sequence(raw, where)
    if not items:
        _fail(where, "список источников данных пуст")
    for index, item in enumerate(items):
        spot = f"{where}[{index}]"
        pool.add(_parse_provider(item, spot, pool.declared_types), spot, reference=True)
    return pool


def _parse_locations(
    root: Mapping[str, Any],
    general: GeneralConfig,
    providers: _ProviderPool,
    safety: SafetyConfig,
    snow: SnowConfig,
) -> tuple[LocationConfig, ...]:
    """Разобрать ``locations``: непустой список, уникальные ``id``, источники и пороги.

    Источник локации разбирается либо здесь же (вложенное описание), либо находится в
    разделе ``providers`` по ссылке; после разбора локация знает только ``id`` источника.
    """
    where = "locations"
    items = _sequence(root[where], where)
    if not items:
        _fail(where, "список водоёмов пуст")
    parsed: list[LocationConfig] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(items):
        location = _parse_location(raw, f"{where}[{index}]", general, providers, safety, snow)
        if location.id in seen:
            _fail(
                f"{where}[{index}].id",
                f"дубликат id {location.id!r} (первый — locations[{seen[location.id]}])",
            )
        seen[location.id] = index
        parsed.append(location)
    return tuple(parsed)


def parse_config(data: object, *, source: str = "конфиг") -> Config:
    """Проверить разобранный YAML (словарь) и собрать :class:`Config` (FR-05).

    Отдельная точка входа нужна тестам и вызывающему коду, у которого YAML уже
    разобран: проверка не читает файлы и не знает про диск (P2).
    """
    root = _mapping(data, source)
    _check_keys(root, TOP_LEVEL_KEYS, source)
    missing = sorted(REQUIRED_KEYS - set(root))
    if missing:
        _fail(source, f"обязательные разделы отсутствуют: {', '.join(missing)}")
    version = _int_field(root, "version", source, CONFIG_VERSION, minimum=1)
    if version != CONFIG_VERSION:
        _fail(
            f"{source}.version",
            f"версия схемы {version} не поддержана; ожидается {CONFIG_VERSION}",
        )
    general = _parse_general(root)
    safety = _parse_safety(root)
    snow = _parse_snow(root)
    providers = _parse_providers(root)
    locations = _parse_locations(root, general, providers, safety, snow)
    return Config(
        general=general,
        models=_parse_models(root),
        onset=_parse_onset(root),
        snow=snow,
        melt=_parse_melt(root),
        data=_parse_data(root),
        safety=safety,
        delivery=_parse_delivery(root),
        providers=providers.items,
        locations=locations,
        version=version,
        source=source,
    )


def load_config(path: str | Path = "config.yaml") -> Config:
    """Прочитать конфигурацию из файла (UTF-8 YAML) и проверить её (FR-01, FR-05)."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            f"{file}: не удалось прочитать конфигурацию: {exc.strerror or exc}"
        ) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{file}: ошибка синтаксиса YAML: {exc}") from exc
    if data is None:
        raise ConfigError(f"{file}: файл конфигурации пуст")
    return parse_config(data, source=str(file))


__all__ = [
    "CONFIG_VERSION",
    "MELT_MODELS",
    "ONSET_STRATEGIES",
    "Config",
    "ConfigError",
    "DataConfig",
    "DeliveryConfig",
    "FileDelivery",
    "GeneralConfig",
    "InitialState",
    "LocationConfig",
    "Measurement",
    "MeltConfig",
    "OnsetConfig",
    "ProviderConfig",
    "ProviderEndpoint",
    "SafetyConfig",
    "SnowConfig",
    "Thresholds",
    "load_config",
    "parse_config",
    "tz_database_available",
    "validate_timezone",
]
