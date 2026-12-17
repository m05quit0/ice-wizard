"""Проверки конфигурации: валидный файл, битые конфиги по классу ошибки, наследование порогов.

Схема — 1.6: источник погоды описывается внутри локации (``locations[].provider``), общий
источник для нескольких водоёмов выносится в необязательный раздел ``providers`` и берётся
строкой по ``id``; проверяются обязательные разделы и поля, диапазоны (широта, глубина,
покрытие), дубликаты ``id``, взаимная исключительность вариантов ``initial_state``,
неизвестный ключ = ошибка (FR-01…FR-05).
Наследование «глобальное → локальное» (ICE-34): пороги ``safety``/``snow`` переопределяются
ключом ``thresholds`` локации. Команды ``validate``/``locations`` возвращают код 2 на ошибке.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from icewizard.cli import EXIT_CONFIG_ERROR, EXIT_OK, main
from icewizard.config import Config, ConfigError, load_config, parse_config, tz_database_available
from icewizard.melt import MeltAwareModel
from icewizard.models import PRESET_MODELS, EnergyModel, StefanModel, UnknownModelError
from icewizard.snow import (
    DEFAULT_SLUSH_DENSITY_KG_M3,
    DEFAULT_SMOTHER_ICE_M,
    DEFAULT_SOAK_CAPILLARY_M,
    DEFAULT_SOAK_SETTLE_DENSITY_KG_M3,
    DEFAULT_STORM_FRESH_KG_M2,
    DEFAULT_STORM_WINDOW_H,
    DEFAULT_WIND_BLOW_DENSITY_KG_M3,
    DEFAULT_WIND_BLOW_RATE_PER_MS,
    DEFAULT_WIND_BLOW_THRESHOLD_MS,
)
from icewizard.units import RHO_W_KG_M3

EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.yaml"


def _example() -> dict[str, Any]:
    """Пример конфига как словарь: из него собираются варианты «с одной поломкой»."""
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _parse(data: dict[str, Any]) -> Config:
    """Разобрать конфиг из словаря (путь до ошибок помечается как ``тест``)."""
    return parse_config(data, source="тест")


def _rejects(data: dict[str, Any], expected: str) -> None:
    """Ожидать :class:`ConfigError`, в тексте которой встречается ``expected``."""
    with pytest.raises(ConfigError) as error:
        _parse(data)
    assert expected in str(error.value)


# --- Валидный конфиг ----------------------------------------------------------


def test_example_config_parses() -> None:
    """Пример конфига (1.6) разбирается без ошибок и даёт ожидаемые значения."""
    config = _parse(_example())
    assert config.version == 1
    assert config.general.model == "energy"
    assert config.general.timezone == "Europe/Moscow"
    assert config.general.forecast_days == 7
    assert config.general.report_history_days == 5
    assert config.onset is not None
    assert config.onset.strategy == "water_cooling"
    assert config.melt.model == "conductive"
    assert config.data.min_coverage == pytest.approx(0.9)
    assert config.delivery.out == ("console",)
    # Штамп {date} в имени файла идёт по UTC (общий пояс расчёта — Москва, FR-30).
    assert config.delivery.time_zone == "UTC"
    # Источник описан внутри локации и без своего ``id`` называется по ней (FR-03).
    assert [item.id for item in config.providers] == ["senezh"]
    assert config.locations[0].provider == "senezh"


def test_example_file_loads_from_disk() -> None:
    """Чтение файла: путь попадает в ``source``, вложенные разделы разобраны."""
    config = load_config(EXAMPLE)
    assert config.source.endswith("config.example.yaml")
    location = config.location("senezh")
    # Вложенный источник без своего ``id`` называется по ``id`` локации (FR-03).
    assert location.provider == "senezh"
    provider = config.provider_for(location)
    assert provider is config.provider("senezh")
    assert provider.type == "rp5"
    assert provider.station_code == "27612"
    assert provider.archive.latitude == pytest.approx(55.83135)
    assert provider.forecast.longitude == pytest.approx(37.61778)
    assert provider.settlement == "Москва (ВДНХ)"
    assert location.name == "Озеро Сенеж"
    assert location.depth_m == pytest.approx(6.5)
    assert location.initial_state.kind == "ice_thickness"
    assert location.initial_state.date is not None
    assert location.initial_state.date.isoformat() == "2024-12-01"
    assert location.initial_state.ice_thickness_m == pytest.approx(0.08)
    assert location.hazards == ("родники у северного берега", "течение у истока")


# --- Неизвестные ключи и обязательные поля ------------------------------------


def test_unknown_top_level_key_is_error() -> None:
    """Опечатка в разделе верхнего уровня — ошибка (FR-01)."""
    data = _example()
    data["deliv ery"] = {}
    _rejects(data, "неизвестный ключ")


def test_unknown_location_key_is_error() -> None:
    """Неизвестный ключ внутри локации указывает путь ``locations[0].цвет`` (FR-01)."""
    data = _example()
    data["locations"][0]["цвет"] = "зелёный"
    with pytest.raises(ConfigError) as error:
        _parse(data)
    assert "locations[0]" in str(error.value)
    assert "цвет" in str(error.value)


def test_unknown_provider_endpoint_key_hints_coordinates() -> None:
    """В точке провайдера координаты называются latitude/longitude, а не lat/lon (FR-03)."""
    data = _example()
    data["locations"][0]["provider"]["archive"] = {"lat": 55.83, "lon": 37.62}
    _rejects(data, "latitude/longitude")


def test_missing_required_sections() -> None:
    """Без ``locations`` конфиг не описывает ничего (FR-02); раздел ``providers`` необязателен."""
    data = _example()
    del data["locations"]
    _rejects(data, "обязательные разделы отсутствуют")


def test_missing_location_field() -> None:
    """Отсутствие обязательного поля локации — ошибка с именем поля (FR-02)."""
    data = _example()
    del data["locations"][0]["name"]
    _rejects(data, "'name'")


def test_empty_locations_list_is_error() -> None:
    """Пустой список водоёмов — ошибка (FR-02)."""
    data = _example()
    data["locations"] = []
    _rejects(data, "список водоёмов пуст")


def test_unsupported_schema_version() -> None:
    """Другая версия схемы не поддержана (1.6)."""
    data = _example()
    data["version"] = 2
    _rejects(data, "версия схемы 2 не поддержана")


# --- Ссылки и дубликаты -------------------------------------------------------


def test_duplicate_provider_id() -> None:
    """Повтор ``id`` источника — ошибка, даже когда одна запись в разделе, а вторая вложена."""
    data = _example()
    data["locations"][0]["provider"]["id"] = "vdnh_shared"
    data["providers"] = [dict(data["locations"][0]["provider"])]
    _rejects(data, "дубликат id")


def test_duplicate_location_id() -> None:
    """Дубликат ``locations[].id`` — ошибка (FR-05).

    Источник вынесен в раздел, поэтому проверка не спотыкается раньше о повтор ``id``
    самого источника: две локации ссылаются на одну запись.
    """
    data = _example()
    data["providers"] = [dict(data["locations"][0].pop("provider"), id="vdnh_shared")]
    data["locations"][0]["provider"] = "vdnh_shared"
    data["locations"].append(dict(data["locations"][0]))
    _rejects(data, "дубликат id")


def test_unknown_provider_reference() -> None:
    """Ссылка ``locations[].provider`` строкой на неописанный источник — ошибка (FR-05)."""
    data = _example()
    data["locations"][0]["provider"] = "не_описан"
    _rejects(data, "не описан в разделе providers")


def test_unknown_provider_type() -> None:
    """Тип источника вне объявленных схемой — ошибка (1.6)."""
    data = _example()
    data["locations"][0]["provider"]["type"] = "rp5x"
    _rejects(data, "неизвестный тип источника")


# --- Источник внутри локации (FR-03) ------------------------------------------


def test_example_keeps_provider_inside_location() -> None:
    """Пример конфига не заводит раздел ``providers``: источник — часть водоёма (FR-03)."""
    assert "providers" not in _example()
    config = _parse(_example())
    assert [item.id for item in config.providers] == ["senezh"]
    assert config.locations[0].provider == "senezh"


def test_nested_provider_may_declare_own_id() -> None:
    """Вложенный источник может задать своё ``id`` — локация ссылается на него по нему (FR-03)."""
    data = _example()
    data["locations"][0]["provider"]["id"] = "station_27612"
    config = _parse(data)
    assert config.location("senezh").provider == "station_27612"
    assert config.provider("station_27612").station_code == "27612"


def test_missing_provider_in_location_is_error() -> None:
    """Без ``locations[].provider`` неясно, откуда брать погоду (FR-02, FR-03)."""
    data = _example()
    del data["locations"][0]["provider"]
    _rejects(data, "обязательное поле 'provider' отсутствует")


def test_shared_provider_serves_two_locations() -> None:
    """Общий источник двух водоёмов берётся строкой и строится один раз (FR-03)."""
    data = _example()
    data["providers"] = [dict(data["locations"][0].pop("provider"), id="vdnh_shared")]
    data["locations"][0]["provider"] = "vdnh_shared"
    data["locations"].append(dict(data["locations"][0], id="second", name="Второе озеро"))
    config = _parse(data)
    assert [item.id for item in config.providers] == ["vdnh_shared"]
    assert [location.provider for location in config.locations] == ["vdnh_shared", "vdnh_shared"]
    assert config.provider_for(config.location("second")) is config.provider("vdnh_shared")


# --- Диапазоны и типы (FR-05) -------------------------------------------------


def test_coordinate_and_depth_ranges() -> None:
    """Широта −90…90, глубина больше нуля (FR-05)."""
    data = _example()
    data["locations"][0]["depth_m"] = 0.0
    _rejects(data, "должно быть больше 0")
    data = _example()
    data["locations"][0]["lat"] = 91.0
    _rejects(data, "больше допустимого 90")


def test_min_coverage_range() -> None:
    """Покрытие данными — доля 0…1 (FR-11)."""
    data = _example()
    data["data"]["min_coverage"] = 1.5
    _rejects(data, "больше допустимого 1")


def test_report_history_days_default_and_range() -> None:
    """Горизонт архива в отчёте — сутки, 0 и больше; умолчание — 5 (ICE-77, §1.6).

    Ключ отвечает за показ, а не за запрос: глубину архива задаёт ``history_days``,
    поэтому нулевой горизонт — допустимое значение («не показывать прошлое»).
    """
    data = _example()
    assert _parse(data).general.report_history_days == 5
    del data["general"]["report_history_days"]
    assert _parse(data).general.report_history_days == 5  # умолчание = пример
    data["general"]["report_history_days"] = 0
    assert _parse(data).general.report_history_days == 0
    data["general"]["report_history_days"] = -1
    _rejects(data, "меньше допустимого 0")


def test_step_seconds_must_be_whole_hours() -> None:
    """Ряд провайдеров часовой, поэтому шаг интегрирования кратен часу (FR-06)."""
    data = _example()
    data["general"]["step_seconds"] = 1800
    _rejects(data, "кратен часу")


def test_ranking_section_is_gone() -> None:
    """Раздела ``ranking`` в схеме нет: жёстких фильтров нет и настраивать нечего (ICE-116)."""
    data = _example()
    data["ranking"] = {"exclude_thawing": True}
    _rejects(data, "ranking")


def test_ranking_params_for_run() -> None:
    """Ранжирование получает порог покрытия ``data`` — и ничего больше (FR-25, ICE-116)."""
    config = _parse(_example())
    params = config.ranking_params()
    assert params.min_coverage == config.data.min_coverage


def test_thresholds_are_passed_to_ranking() -> None:
    """Пороги локации после наследования уходят в ранжирование как есть (ICE-34, ICE-42)."""
    config = _parse(_example())
    location = config.locations[0]
    thresholds = location.thresholds.ranking()
    assert thresholds.min_ice_m == location.thresholds.min_ice_m
    assert thresholds.comfortable_ice_m == location.thresholds.comfortable_ice_m
    assert thresholds.snow_max_m == location.thresholds.snow_max_m


def test_melt_albedo_range() -> None:
    """Альбедо — доля 0…1 (1.8.D)."""
    data = _example()
    data["melt"]["albedo_snow"] = 1.5
    _rejects(data, "больше допустимого 1")


def test_snow_densities_are_consistent() -> None:
    """Свежий снег не может быть плотнее предела уплотнения (1.8.E, FR-05)."""
    data = _example()
    data["snow"]["density_new_kg_m3"] = 500.0
    _rejects(data, "плотнее предела")


def test_boolean_and_number_types() -> None:
    """Флаги — только true/false, длины — не строки (защита от опечаток)."""
    data = _example()
    data["snow"]["enabled"] = "yes"
    _rejects(data, "ожидался true или false")
    data = _example()
    data["locations"][0]["depth_m"] = "6.5"
    _rejects(data, "ожидалось число")


@pytest.mark.skipif(
    tz_database_available(), reason="есть база зон IANA: работает строгая проверка (см. ниже)"
)
def test_timezone_format() -> None:
    """Без базы зон зона проверяется хотя бы по формату (FR-06)."""
    data = _example()
    data["general"]["timezone"] = "не зона"
    _rejects(data, "не похожа на зону IANA")


@pytest.mark.skipif(not tz_database_available(), reason="нет базы зон IANA (tzdata)")
def test_unknown_timezone_is_error_with_database() -> None:
    """При доступной базе зон неизвестная зона — ошибка."""
    data = _example()
    data["general"]["timezone"] = "Nowhere/Nowhere"
    _rejects(data, "неизвестная зона IANA")


def test_location_inherits_general_timezone() -> None:
    """Без ``timezone`` локация берёт пояс из ``general`` (1.6)."""
    data = _example()
    del data["locations"][0]["timezone"]
    assert _parse(data).locations[0].timezone == "Europe/Moscow"


# --- initial_state (1.6, FR-02) ----------------------------------------------


def test_initial_state_variants_are_exclusive() -> None:
    """``ice_thickness_m`` и ``water_temp_c`` вместе — ошибка (1.6)."""
    data = _example()
    data["locations"][0]["initial_state"] = {
        "date": "2024-12-01",
        "ice_thickness_m": 0.08,
        "water_temp_c": 1.5,
    }
    _rejects(data, "взаимно исключают")


def test_initial_state_needs_one_variant() -> None:
    """Без значения (только ``date``) состояние не задано (1.6)."""
    data = _example()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01"}
    _rejects(data, "нужен один из вариантов")


def test_initial_state_auto_and_water_temp() -> None:
    """``auto`` — строка; старт «от температуры воды» — с датой и температурой (1.6)."""
    data = _example()
    data["locations"][0]["initial_state"] = "auto"
    assert _parse(data).locations[0].initial_state.kind == "auto"
    assert _parse(data).locations[0].initial_state.explicit is False
    data["locations"][0]["initial_state"] = {"date": "2024-11-20", "water_temp_c": 0.8}
    state = _parse(data).locations[0].initial_state
    assert state.kind == "water_temp"
    assert state.water_temp_c == pytest.approx(0.8)
    assert state.ice_thickness_m is None


def test_initial_state_unknown_key() -> None:
    """Опечатка внутри ``initial_state`` видна (неизвестный ключ = ошибка)."""
    data = _example()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_m": 0.08}
    _rejects(data, "неизвестный ключ")


def test_measurements_and_latest_lookup() -> None:
    """Из полевых наблюдений берётся последнее строго до момента старта (1.6, 1.10)."""
    from datetime import datetime, timezone

    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 22, "snow_depth_m": 0.03, "ice_thickness_m": 0.11},
        {"date": "2024-12-05", "snow_depth_m": 0.0, "ice_thickness_m": 0.09},
        {"date": "2025-01-05", "snow_depth_m": 0.07},  # толщина льда не измерена
    ]
    location = _parse(data).locations[0]
    # Час замера записан по часам локации (Europe/Moscow, UTC+3), поэтому поздний
    # замер 20.12 22:00 MSK — это 20.12 19:00 UTC, и утренний старт тех же суток
    # его не видит, а минутой позже — видит (1.10: сравнение по моментам).
    morning = location.latest_measurement(datetime(2024, 12, 20, 19, 0, tzinfo=timezone.utc))
    assert morning is not None and morning.date.isoformat() == "2024-12-05"
    night = location.latest_measurement(datetime(2024, 12, 20, 19, 1, tzinfo=timezone.utc))
    assert night is not None and night.date.isoformat() == "2024-12-20"
    # Замеры за стартом в кандидаты не идут, а до всех замеров кандидата нет.
    later = location.latest_measurement(datetime(2025, 1, 1, tzinfo=timezone.utc))
    assert later is not None and later.date.isoformat() == "2024-12-20"
    assert later.ice_thickness_m == pytest.approx(0.11)
    assert location.latest_measurement(datetime(2024, 12, 1, tzinfo=timezone.utc)) is None
    # Ноль снега — тоже наблюдение («снега на льду нет»), а отсутствие толщины
    # льда — «не измерена», а не ноль (1.6, P7). Без часа замер встаёт в начало
    # своих суток (1.10), и в UTC это вечер предыдущих.
    second = location.measurements[1]
    assert second.snow_depth_m == pytest.approx(0.0)
    assert second.hour == 0
    assert second.moment(location.timezone) == datetime(2024, 12, 4, 21, 0, tzinfo=timezone.utc)
    assert location.measurements[2].ice_thickness_m is None
    assert location.measurements[2].snow_depth_m == pytest.approx(0.07)


def test_measurement_hour_is_validated_and_unique() -> None:
    """Час замера — 0…23 по часам локации, и двух замеров на один час быть не может (1.6)."""
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 24, "snow_depth_m": 0.05}
    ]
    _rejects(data, "hour")
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.05},
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.06},
    ]
    _rejects(data, "уже задан")


def test_measurement_requires_snow_depth() -> None:
    """Наблюдение без толщины снега — ошибка, толщина льда необязательна (1.6, FR-14)."""
    data = _example()
    data["locations"][0]["measurements"] = [{"date": "2024-12-20", "ice_thickness_m": 0.11}]
    _rejects(data, "'snow_depth_m'")
    # Снег 50 м — это потерянный знак после запятой, а не наблюдение (1.6).
    data = _example()
    data["locations"][0]["measurements"] = [{"date": "2024-12-20", "snow_depth_m": 50.0}]
    _rejects(data, "больше допустимого 1")


def test_measurement_ice_zero_means_no_ice() -> None:
    """``ice_thickness_m: 0`` — измерение «льда нет» (снежура), а не пропуск (1.6, 1.8.E п.9).

    Ноль льда — это то, что владелец увидел своими глазами: под снегом открытая
    вода, то есть снежура (1.8.E п.9). «Не измерена» — другое: отсутствие поля,
    которое в состояние не превращается в ноль (P7). Отрицательный лёд — потерянный
    на бумаге знак, а не лёд на воде: это ошибка конфига.
    """
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.05, "ice_thickness_m": 0.0}
    ]
    measurement = _parse(data).locations[0].measurements[0]
    assert measurement.ice_thickness_m == pytest.approx(0.0)
    assert measurement.snow_depth_m == pytest.approx(0.05)
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.05, "ice_thickness_m": -0.01}
    ]
    _rejects(data, "меньше допустимого 0")


def test_measurement_slush_marks_the_layer_wet() -> None:
    """``slush`` в наблюдении — снежура: снег пропитан водой (1.6, 1.8.E п.9).

    Поле необязательно и по умолчанию ложно: слой такого замера сухой, как и до
    появления поля. Лёд при этом называет место слоя: есть лёд — снежура на льду,
    измерен нулём — снежура в воде. Число вместо флага — потерянный смысл, а не
    «почти правда»: ошибка конфига (P7).
    """
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.04, "ice_thickness_m": 0.11},
        {"date": "2024-12-21", "snow_depth_m": 0.05, "slush": True},
    ]
    measurements = _parse(data).locations[0].measurements
    assert measurements[0].slush is False
    assert measurements[1].slush is True

    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.05, "slush": 1},
    ]
    _rejects(data, "slush")


def test_measurement_names_the_soaked_bottom_of_the_layer() -> None:
    """``slush_depth_m`` — сколько именно мокрого: толщина низа слоя (1.6, ICE-132).

    Толщина снега в замере — толщина **всего** слоя, поэтому мокрые сантиметры
    называются отдельным полем: ``{snow_depth_m: 0.08, slush_depth_m: 0.03}`` читается
    «восемь сантиметров снега, из них нижние три мокрые». Поле необязательно и по
    умолчанию нулевое — слой замера сухой. Конфиг при этом не переписывает написанное
    владельцем: ``slush`` остаётся тем флагом, который владелец поставил (или не
    поставил), а мокрый низ читают из толщины те, кто заводит слой, —
    :meth:`~icewizard.snow.SnowCover.column_from_depth` и запись замера отчёта.
    Пропитать больше, чем в слое есть, нечем, а слой в воде пропитан целиком: названный
    низ внутри такого замера противоречит себе. И то и другое — ошибка конфига, а не
    «почти правда» (P7).
    """
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.08, "ice_thickness_m": 0.11, "slush_depth_m": 0.03}
    ]
    measurement = _parse(data).locations[0].measurements[0]
    assert measurement.snow_depth_m == pytest.approx(0.08)  # толщина — всего слоя
    assert measurement.slush_depth_m == pytest.approx(0.03)
    assert measurement.slush is False  # флаг за владельца не выдумывается

    data = _example()
    data["locations"][0]["measurements"] = [{"date": "2024-12-20", "snow_depth_m": 0.08}]
    assert _parse(data).locations[0].measurements[0].slush_depth_m == pytest.approx(0.0)

    # Мокрый низ глубже слоя — ошибка конфига: пропитать больше, чем в слое есть, нечем.
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.08, "slush_depth_m": 0.09}
    ]
    _rejects(data, "глубже самого снега")

    # Слой в воде (``ice_thickness_m: 0``) пропитан целиком: названный низ ему противоречит.
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.08, "ice_thickness_m": 0.0, "slush_depth_m": 0.03}
    ]
    _rejects(data, "пропитан целиком")

    # Отрицательная толщина — потерянный знак на бумаге, а не наблюдение (P7).
    data = _example()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.08, "slush_depth_m": -0.01}
    ]
    _rejects(data, "slush_depth_m")


def test_slush_settings_are_validated() -> None:
    """Снежура ведётся по умолчанию, её плотность — между уплотнением и водой (1.8.E п.9)."""
    config = _parse(_example())
    assert config.snow.slush is True
    assert config.snow.slush_density_kg_m3 == pytest.approx(DEFAULT_SLUSH_DENSITY_KG_M3)
    data = _example()
    data["snow"]["slush"] = False
    off = _parse(data)
    assert off.snow.slush is False
    assert off.snow_params(off.locations[0]).slush is False
    data = _example()
    data["snow"]["slush_density_kg_m3"] = 500.0
    # Плотность снежуры и садка осевшего низа — пара: ниже плотности снежуры низ садиться
    # не может, поэтому за поднятой плотностью снежуры идёт и садка (иначе — ошибка).
    _rejects(data, "soak_settle_density_kg_m3")
    data["snow"]["soak_settle_density_kg_m3"] = 520.0
    assert _parse(data).snow_params(config.locations[0]).slush_density_kg_m3 == pytest.approx(500.0)
    # Сухой слой уплотняется до density_max и воду берёт, только пока легче её: ниже
    # этой плотности снежура была бы суше сухого снега, а с плотностью воды она — вода.
    data = _example()
    data["snow"]["slush_density_kg_m3"] = 380.0
    _rejects(data, "slush_density_kg_m3")
    data = _example()
    data["snow"]["slush_density_kg_m3"] = RHO_W_KG_M3
    _rejects(data, "slush_density_kg_m3")
    data = _example()
    data["snow"]["slush"] = "да"
    _rejects(data, "ожидался true или false")


def test_soak_settings_are_validated() -> None:
    """Степень смачиваемости: капиллярный подъём и садка мокрого низа (1.8.E п.9, ICE-140).

    ``soak_capillary_m`` — насколько выше уровня воды снег тянет её порами, а
    ``soak_settle_density_kg_m3`` — до какой плотности садится пропитанный низ: вместе
    они задают, докуда слой намокнет и насколько короче станет. По умолчанию прежнее
    поведение: капилляра нет, а садка равна плотности снежуры, поэтому пропитывание
    толщины не меняет. Садка идёт парой с ``slush_density_kg_m3``: её ключа нет —
    садка берётся по плотности снежуры, а названная сама ниже неё или на плотности
    воды — ошибка (FR-05).
    """
    config = _parse(_example())
    assert config.snow.soak_capillary_m == pytest.approx(DEFAULT_SOAK_CAPILLARY_M)
    assert config.snow.soak_settle_density_kg_m3 == pytest.approx(DEFAULT_SOAK_SETTLE_DENSITY_KG_M3)
    params = config.snow_params(config.locations[0])
    assert params.soak_capillary_m == pytest.approx(DEFAULT_SOAK_CAPILLARY_M)
    assert params.soak_settle_density_kg_m3 == pytest.approx(DEFAULT_SOAK_SETTLE_DENSITY_KG_M3)
    # Настроенные числа доезжают до модели снега.
    data = _example()
    data["snow"]["soak_capillary_m"] = 0.03
    data["snow"]["soak_settle_density_kg_m3"] = 600.0
    tuned = _parse(data)
    assert tuned.snow_params(tuned.locations[0]).soak_capillary_m == pytest.approx(0.03)
    assert tuned.snow_params(tuned.locations[0]).soak_settle_density_kg_m3 == pytest.approx(600.0)
    # Ключа садки нет — она не отстаёт от снежуры: поднятая плотность снежуры второго
    # числа не требует, и слой остаётся прежним.
    data = _example()
    del data["snow"]["soak_settle_density_kg_m3"]
    data["snow"]["slush_density_kg_m3"] = 520.0
    followed = _parse(data)
    assert followed.snow_params(followed.locations[0]).soak_settle_density_kg_m3 == pytest.approx(
        520.0
    )
    # Капилляр — толщина: минус и больше метра не настройка, а опечатка (P7).
    for capillary in (-0.01, 1.5):
        data = _example()
        data["snow"]["soak_capillary_m"] = capillary
        _rejects(data, "soak_capillary_m")
    data = _example()
    data["snow"]["soak_capillary_m"] = "много"
    _rejects(data, "ожидалось число")
    # Садка ниже плотности снежуры или на плотности воды — уже не снег со водой, а вода
    # со снегом: низ «садиться» ниже снежуры не может, а на воде снега не остаётся.
    for density in (400.0, RHO_W_KG_M3):
        data = _example()
        data["snow"]["soak_settle_density_kg_m3"] = density
        _rejects(data, "soak_settle_density_kg_m3")


def test_storm_smothering_settings_are_validated() -> None:
    """Снегопад, который топит тонкий лёд: порог, окно и толщина льда (1.8.E п.9, ICE-103)."""
    config = _parse(_example())
    assert config.snow.storm_fresh_kg_m2 == pytest.approx(DEFAULT_STORM_FRESH_KG_M2)
    assert config.snow.storm_window_h == pytest.approx(DEFAULT_STORM_WINDOW_H)
    assert config.snow.smother_ice_m == pytest.approx(DEFAULT_SMOTHER_ICE_M)
    # Параметры доезжают до модели снега: по ним считается снегопад (SnowParams, 1.8.E).
    params = config.snow_params(config.locations[0])
    assert params.storm_fresh_kg_m2 == pytest.approx(DEFAULT_STORM_FRESH_KG_M2)
    assert params.storm_window_h == pytest.approx(DEFAULT_STORM_WINDOW_H)
    assert params.smother_ice_m == pytest.approx(DEFAULT_SMOTHER_ICE_M)
    data = _example()
    data["snow"]["storm_fresh_kg_m2"] = 8.0
    data["snow"]["storm_window_h"] = 12.0
    data["snow"]["smother_ice_m"] = 0.08
    tuned = _parse(data)
    assert tuned.snow_params(tuned.locations[0]).storm_fresh_kg_m2 == pytest.approx(8.0)
    assert tuned.snow_params(tuned.locations[0]).storm_window_h == pytest.approx(12.0)
    assert tuned.snow_params(tuned.locations[0]).smother_ice_m == pytest.approx(0.08)
    # Ноль и минус — не настройка, а её отсутствие: окна нет, порога нет, толщины нет.
    for key in ("storm_fresh_kg_m2", "storm_window_h", "smother_ice_m"):
        data = _example()
        data["snow"][key] = 0.0
        _rejects(data, key)
        data = _example()
        data["snow"][key] = -1.0
        _rejects(data, key)


def test_wind_blow_settings_are_validated() -> None:
    """Сдувание снега ветром: порог, скорость уноса и плотность (1.8.E п.10, ICE-133)."""
    config = _parse(_example())
    assert config.snow.wind_blow is False  # по умолчанию выключено: прежние числа (P7)
    assert config.snow.wind_blow_threshold_ms == pytest.approx(DEFAULT_WIND_BLOW_THRESHOLD_MS)
    assert config.snow.wind_blow_rate_per_ms == pytest.approx(DEFAULT_WIND_BLOW_RATE_PER_MS)
    assert config.snow.wind_blow_density_kg_m3 == pytest.approx(DEFAULT_WIND_BLOW_DENSITY_KG_M3)
    # Параметры доезжают до модели снега: по ним считается снос (SnowParams, 1.8.E п.10).
    params = config.snow_params(config.locations[0])
    assert params.wind_blow is False
    assert params.wind_blow_threshold_ms == pytest.approx(DEFAULT_WIND_BLOW_THRESHOLD_MS)
    data = _example()
    data["snow"]["wind_blow"] = True
    data["snow"]["wind_blow_threshold_ms"] = 7.0
    data["snow"]["wind_blow_rate_per_ms"] = 0.2
    data["snow"]["wind_blow_density_kg_m3"] = 300.0
    tuned = _parse(data)
    tuned_params = tuned.snow_params(tuned.locations[0])
    assert tuned_params.wind_blow is True
    assert tuned_params.wind_blow_threshold_ms == pytest.approx(7.0)
    assert tuned_params.wind_blow_rate_per_ms == pytest.approx(0.2)
    assert tuned_params.wind_blow_density_kg_m3 == pytest.approx(300.0)
    # Порог и скорость уноса не бывают минусом.
    for key in ("wind_blow_threshold_ms", "wind_blow_rate_per_ms"):
        bad = _example()
        bad["snow"][key] = -1.0
        _rejects(bad, key)
    # Плотность сноса — строго больше плотности свежего снега: иначе рыхлость нулевая.
    shallow = _example()
    shallow["snow"]["wind_blow_density_kg_m3"] = 100.0  # = density_new
    _rejects(shallow, "wind_blow_density_kg_m3")
    # Флаг — только true/false, как у остальных булевых ключей.
    wrong = _example()
    wrong["snow"]["wind_blow"] = "да"
    _rejects(wrong, "ожидался true или false")


def test_observed_snow_density_is_validated() -> None:
    """Плотность наблюдённого слоя снега: умолчание — свежий снег, 100 кг/м³ (1.6, 1.8.E)."""
    config = _parse(_example())
    assert config.snow.observed_density_kg_m3 == pytest.approx(100.0)
    assert config.snow_params(config.locations[0]).observed_density_kg_m3 == pytest.approx(100.0)
    data = _example()
    data["snow"]["observed_density_kg_m3"] = 250.0
    assert _parse(data).snow.observed_density_kg_m3 == pytest.approx(250.0)
    # Предел уплотнения законом не достигается, а свежевыпавший слой уже даёт
    # плотность density_new: вне этого диапазона перевод замера не определён (1.8.E п.2).
    data = _example()
    data["snow"]["observed_density_kg_m3"] = 400.0
    _rejects(data, "observed_density_kg_m3")
    data = _example()
    data["snow"]["observed_density_kg_m3"] = 50.0
    _rejects(data, "observed_density_kg_m3")


def test_density_from_weather_is_validated() -> None:
    """Плотность свежего снега по погоде: ключ-флаг, доходит до параметров снега (1.8.E п.2)."""
    config = _parse(_example())
    assert config.snow.density_from_weather is False  # умолчание — прежние числа (P7)
    assert config.snow_params(config.locations[0]).density_from_weather is False
    data = _example()
    data["snow"]["density_from_weather"] = True
    tuned = _parse(data)
    assert tuned.snow.density_from_weather is True
    assert tuned.snow_params(tuned.locations[0]).density_from_weather is True
    wrong = _example()
    wrong["snow"]["density_from_weather"] = "да"
    _rejects(wrong, "ожидался true или false")


# --- Наследование порогов «глобальное → локальное» (ICE-34) --------------------


def test_thresholds_inherit_global_values() -> None:
    """Без ``thresholds`` локация берёт пороги из ``safety`` и ``snow`` (1.6)."""
    data = _example()
    del data["locations"][0]["thresholds"]
    config = _parse(data)
    location = config.locations[0]
    assert location.thresholds.min_ice_m == pytest.approx(config.safety.min_ice_m)
    assert location.thresholds.comfortable_ice_m == pytest.approx(config.safety.comfortable_ice_m)
    assert location.thresholds.snow_max_m == pytest.approx(config.snow.max_depth_m)


def test_thresholds_local_overrides_global() -> None:
    """Локальные пороги переопределяют глобальные, но не меняют их (ICE-34)."""
    data = _example()
    data["locations"][0]["thresholds"] = {
        "min_ice_m": 0.09,
        "comfortable_ice_m": 0.12,
        "snow_max_m": 0.03,
    }
    config = _parse(data)
    location = config.locations[0]
    assert location.thresholds.min_ice_m == pytest.approx(0.09)
    assert location.thresholds.comfortable_ice_m == pytest.approx(0.12)
    assert location.thresholds.snow_max_m == pytest.approx(0.03)
    assert config.safety.min_ice_m == pytest.approx(0.07)
    assert config.snow.max_depth_m == pytest.approx(0.05)
    assert config.snow_for(location).max_depth_m == pytest.approx(0.03)


def test_thresholds_partial_override_keeps_global_rest() -> None:
    """Переопределяется только заданный ключ, остальные остаются глобальными (ICE-34)."""
    data = _example()
    data["locations"][0]["thresholds"] = {"snow_max_m": 0.02}
    thresholds = _parse(data).locations[0].thresholds
    assert thresholds.snow_max_m == pytest.approx(0.02)
    assert thresholds.min_ice_m == pytest.approx(0.07)
    assert thresholds.comfortable_ice_m == pytest.approx(0.10)


def test_thresholds_consistency_after_inheritance() -> None:
    """Согласованность проверяется после наследования, с путём до локации (FR-05)."""
    data = _example()
    data["locations"][0]["thresholds"] = {"min_ice_m": 0.15, "comfortable_ice_m": 0.12}
    with pytest.raises(ConfigError) as error:
        _parse(data)
    assert "locations[0].thresholds.comfortable_ice_m" in str(error.value)
    assert "меньше безопасной" in str(error.value)


def test_global_safety_consistency() -> None:
    """Глобальные пороги ``safety`` тоже согласованы (FR-05)."""
    data = _example()
    data["safety"] = {"min_ice_m": 0.12, "comfortable_ice_m": 0.08}
    _rejects(data, "safety.comfortable_ice_m")


def test_unknown_threshold_key() -> None:
    """В ``thresholds`` допустимы только три ключа (1.6)."""
    data = _example()
    data["locations"][0]["thresholds"] = {"min_ice_depth": 0.07}
    _rejects(data, "неизвестный ключ")


# --- Раздел models (FR-04) ----------------------------------------------------


def test_unknown_model_name_and_param() -> None:
    """Имя модели — из реестра, ключи — из полей её параметров (FR-04)."""
    data = _example()
    data["models"]["zzz"] = {}
    _rejects(data, "неизвестный ключ")
    data = _example()
    data["models"]["energy"]["k_ice"] = 2.24
    _rejects(data, "models.energy")


def test_melt_owns_solar_and_albedo() -> None:
    """``solar`` и альбедо задаются в ``melt``, иначе ошибка с подсказкой (1.8.D)."""
    data = _example()
    data["models"]["energy"]["solar"] = True
    _rejects(data, "задаются в разделе melt")


def test_model_param_type_check() -> None:
    """Тип параметра модели сверяется с аннотацией датакласса (FR-04)."""
    data = _example()
    data["models"]["energy"]["max_thin_ice_m"] = "тонкий"
    _rejects(data, "ожидалось число")


def test_ajne_coefficient_alias_names() -> None:
    """Коэффициенты Åjne принимаются и в написании 1.6, внутри — с единицами (1.4)."""
    data = _example()
    values = _parse(data).models["ajne"]
    assert values["coef_wind_mm_per_h_c_ms"] == pytest.approx(0.04474272930648768)
    assert "coef_wind" not in values


# --- Старт сезона и таяние: новые ключи и сборка модели (ICE-37, ICE-39) ------


def test_onset_params_defaults_and_overrides() -> None:
    """``onset``: пороги стратегий разбираются и превращаются в ``OnsetParams`` (1.8.B)."""
    config = _parse(_example())
    assert config.onset is not None
    assert config.onset.air_temp_threshold_c == pytest.approx(0.0)
    assert config.onset.water_temp_start_c == pytest.approx(4.0)
    data = _example()
    data["onset"]["strategy"] = "fdd_threshold"
    data["onset"]["air_temp_threshold_c"] = -1.0
    data["onset"]["water_temp_start_c"] = 6.5
    overridden = _parse(data)
    assert overridden.onset is not None
    params = overridden.onset.params()
    assert params.strategy == "fdd_threshold"
    assert params.season_start == date(2024, 10, 15)
    assert params.air_temp_threshold_c == pytest.approx(-1.0)
    assert params.water_temp_start_c == pytest.approx(6.5)
    assert params.fdd_threshold_k_day == pytest.approx(5.0)


def test_onset_water_temp_range() -> None:
    """Температура воды вне 0…30 °C — ошибка с путём до ключа (FR-04)."""
    data = _example()
    data["onset"]["water_temp_start_c"] = 40.0
    _rejects(data, "onset.water_temp_start_c")


def test_melt_params_from_config() -> None:
    """``melt_params()`` отдаёт параметры раздела ``melt`` для модуля таяния (1.8.D)."""
    data = _example()
    data["melt"]["model"] = "degree_day"
    data["melt"]["degree_factor_m_per_c_day"] = 0.007
    params = _parse(data).melt_params()
    assert params.model == "degree_day"
    assert params.degree_factor_m_per_c_day == pytest.approx(0.007)
    assert params.solar is False


def test_model_with_melt_wraps_preset() -> None:
    """``model(with_melt=True)``: пресет получает ветвь таяния, метка — в имени модели."""
    data = _example()
    data["general"]["model"] = "stefan"
    data["melt"]["model"] = "degree_day"
    data["melt"]["degree_factor_m_per_c_day"] = 0.007
    config = _parse(data)
    assert isinstance(config.model(), StefanModel)
    wrapped = config.model(with_melt=True)
    assert isinstance(wrapped, MeltAwareModel)
    assert wrapped.name == "stefan+degree_day"
    assert wrapped.melt.params.degree_factor_m_per_c_day == pytest.approx(0.007)


def test_snow_params_from_config() -> None:
    """``snow_params()`` отдаёт параметры раздела ``snow`` для модуля снега (1.8.E)."""
    data = _example()
    data["snow"]["density_new_kg_m3"] = 120.0
    data["snow"]["observed_density_kg_m3"] = 250.0
    data["snow"]["max_depth_m"] = 0.04
    config = _parse(data)
    params = config.snow_params(config.locations[0])
    assert params.enabled is True
    assert params.density_new_kg_m3 == pytest.approx(120.0)
    assert params.observed_density_kg_m3 == pytest.approx(250.0)
    assert params.density_max_kg_m3 == pytest.approx(400.0)
    assert params.compaction_tau_h == pytest.approx(120.0)
    assert params.rain_snow_threshold_c == pytest.approx(0.5)
    assert config.snow.params().max_depth_m == pytest.approx(0.04)
    assert params.max_depth_m == pytest.approx(0.05)  # у локации своя отсечка (ICE-34)
    assert params.slush is True
    assert params.slush_density_kg_m3 == pytest.approx(DEFAULT_SLUSH_DENSITY_KG_M3)


def test_snow_params_take_max_depth_from_location() -> None:
    """Отсечка снега у локации своя: ``thresholds.snow_max_m`` доходит до модуля (ICE-34)."""
    data = _example()
    data["locations"][0]["thresholds"] = {"snow_max_m": 0.03}
    config = _parse(data)
    assert config.snow.max_depth_m == pytest.approx(0.05)
    assert config.snow_params(config.locations[0]).max_depth_m == pytest.approx(0.03)


def test_snow_conductivity_comes_from_energy_section() -> None:
    """``k_snow_w_mk`` живёт в ``models.energy`` и доходит до модуля снега (1.8.E п.3)."""
    default = _parse(_example())
    assert default.snow_params(default.locations[0]).k_snow_w_mk == pytest.approx(0.20)
    data = _example()
    data["models"]["energy"]["k_snow_w_mk"] = 0.3
    config = _parse(data)
    assert config.snow_params(config.locations[0]).k_snow_w_mk == pytest.approx(0.3)


def test_snow_enabled_flag_reaches_params() -> None:
    """``snow.enabled: false`` приходит в параметры: снег не ведётся вовсе (1.8.E)."""
    data = _example()
    data["snow"]["enabled"] = False
    config = _parse(data)
    assert config.snow_params(config.locations[0]).enabled is False


def test_model_with_melt_keeps_core_numbers() -> None:
    """Обёртка ядра не меняет расчёт: ``energy+conductive`` — то же ядро (решения Q14/Q15)."""
    wrapped = _parse(_example()).model(with_melt=True)
    assert isinstance(wrapped, MeltAwareModel)
    assert wrapped.name == "energy+conductive"
    assert isinstance(wrapped.base, EnergyModel)


def test_config_model_uses_models_and_melt() -> None:
    """Модель собирается из ``general.model``, ``models.<имя>`` и ``melt`` (1.8.C/1.8.D)."""
    data = _example()
    data["models"]["energy"] = {"max_thin_ice_m": 0.02}
    data["melt"]["solar"] = True
    data["melt"]["albedo_ice"] = 0.4
    model = _parse(data).model()
    assert isinstance(model, EnergyModel)
    assert model.params.max_thin_ice_m == pytest.approx(0.02)
    assert model.params.solar is True
    assert model.params.albedo_ice == pytest.approx(0.4)


def test_preset_model_from_config() -> None:
    """Пресет выбирается строкой ``general.model`` и получает свои параметры (1.8.C)."""
    data = _example()
    data["general"]["model"] = "stefan"
    data["models"]["stefan"] = {"alpha": 0.7}
    model = _parse(data).model()
    assert isinstance(model, StefanModel)
    assert model.params.alpha == pytest.approx(0.7)


def test_named_model_builds_preset_alongside_core() -> None:
    """``model(name=...)`` собирает любую модель реестра — вход «коридора» (ICE-50)."""
    data = _example()
    data["models"]["stefan"] = {"alpha": 0.7}
    data["melt"]["model"] = "degree_day"
    config = _parse(data)
    assert isinstance(config.model(), EnergyModel)  # ядро остаётся из ``general.model``
    stefan = config.model("stefan")
    assert isinstance(stefan, StefanModel)
    assert stefan.params.alpha == pytest.approx(0.7)
    # Порядок состава коридора один и тот же — его задаёт PRESET_MODELS, а не порядок конфига.
    assert [config.model(name).name for name in PRESET_MODELS] == ["stefan", "ashton", "ajne"]
    wrapped = config.model("ajne", with_melt=True)
    assert isinstance(wrapped, MeltAwareModel)
    assert wrapped.name == "ajne+degree_day"


def test_unknown_model_name_is_rejected() -> None:
    """Незнакомое имя — ошибка: пустые параметры молча подставили бы другую модель (P7)."""
    with pytest.raises(UnknownModelError, match="неизвестная модель"):
        _parse(_example()).model("nope")


# --- Раздел delivery (FR-29, FR-30) --------------------------------------------


def test_delivery_file_format_and_out() -> None:
    """Формат файла — md/csv/json/pdf, способ вывода — из объявленного набора (FR-30)."""
    data = _example()
    data["delivery"]["file"]["format"] = "html"
    _rejects(data, "неизвестное значение")
    data = _example()
    data["delivery"]["out"] = ["telegram"]
    _rejects(data, "неизвестный способ вывода")


def test_delivery_accepts_pdf_and_font_path() -> None:
    """``pdf`` разрешён, а ``font`` — путь к шрифту с кириллицей (ICE-74, Q17)."""
    data = _example()
    data["delivery"]["file"]["format"] = "pdf"
    data["delivery"]["file"]["font"] = "C:/Windows/Fonts/arial.ttf"
    config = _parse(data)
    assert config.delivery.file.format == "pdf"
    assert config.delivery.file.font == "C:/Windows/Fonts/arial.ttf"


def test_delivery_empty_font_means_system_search() -> None:
    """Пустой ``font`` — не путь к файлу, а «искать шрифт самому» (ICE-74, Q17).

    Так конфиг переезжает на другую машину без правок: в примере ключ объявлен пустой
    строкой, а в :class:`FileDelivery` пустое значение хранится как ``None``.
    """
    data = _example()
    assert data["delivery"]["file"]["font"] == ""
    assert _parse(data).delivery.file.font is None


def test_delivery_file_unknown_key_is_error() -> None:
    """Опечатка в ``delivery.file`` видна сразу: неизвестный ключ — ошибка (FR-01)."""
    data = _example()
    data["delivery"]["file"]["shrift"] = "arial.ttf"
    _rejects(data, "неизвестный ключ")


def test_delivery_font_must_be_a_string() -> None:
    """``font`` — строка, а не список и не число: путь к файлу один (FR-01)."""
    data = _example()
    data["delivery"]["file"]["font"] = ["arial.ttf"]
    _rejects(data, "delivery.file.font")


def test_delivery_time_zone_defaults_to_utc() -> None:
    """``delivery.time_zone`` без ключа — UTC, а не пояс расчёта ``general.timezone`` (FR-30).

    Это разные вещи: ``general.timezone`` задаёт пояс расчёта, отчёта и станции
    rp5, а здесь только штамп ``{date}`` в имени файла — без настройки он
    машинный и не зависит от того, где стоит водоём.
    """
    data = _example()
    assert data["general"]["timezone"] == "Europe/Moscow"
    del data["delivery"]["time_zone"]
    assert _parse(data).delivery.time_zone == "UTC"


def test_delivery_time_zone_is_read_and_validated() -> None:
    """Зона штампа имени файла читается из конфига и проверяется как зона IANA (FR-30)."""
    data = _example()
    data["delivery"]["time_zone"] = "Europe/Moscow"
    assert _parse(data).delivery.time_zone == "Europe/Moscow"
    data = _example()
    data["delivery"]["time_zone"] = "не зона"
    # Ошибка называет своё место (ключ, а не ``general.timezone``) и причину;
    # точная формулировка зависит от наличия базы зон (см. тесты времени выше).
    _rejects(data, "delivery.time_zone")
    _rejects(data, "зона IANA")


# --- Файл как источник: ошибки чтения и синтаксиса ----------------------------


def test_missing_file_is_config_error(tmp_path: Path) -> None:
    """Отсутствующий файл — ошибка конфигурации, а не исключение ввода-вывода (FR-05)."""
    with pytest.raises(ConfigError) as error:
        load_config(tmp_path / "нет-такого.yaml")
    assert "не удалось прочитать" in str(error.value)


def test_broken_yaml_syntax_is_config_error(tmp_path: Path) -> None:
    """Синтаксис YAML проверяется: битый файл даёт понятное сообщение (FR-05)."""
    broken = tmp_path / "broken.yaml"
    broken.write_text("locations: [\n  - id: senezh\n", encoding="utf-8")
    with pytest.raises(ConfigError) as error:
        load_config(broken)
    assert "ошибка синтаксиса YAML" in str(error.value)


def test_empty_file_is_config_error(tmp_path: Path) -> None:
    """Пустой файл не описывает ничего (FR-01)."""
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    _rejects_file(empty, "файл конфигурации пуст")


def test_non_mapping_root_is_config_error() -> None:
    """Список вместо словаря в корне — ошибка схемы (1.6)."""
    with pytest.raises(ConfigError) as error:
        parse_config(["location"], source="тест")
    assert "ожидался раздел" in str(error.value)


def _rejects_file(path: Path, expected: str) -> None:
    """Ожидать :class:`ConfigError` при чтении файла с данным текстом ошибки."""
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert expected in str(error.value)


# --- Команды validate и locations (FR-05, FR-35) ------------------------------


def test_cli_validate_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    """``icewizard validate`` на примере конфига: код 0 и сводка (FR-05)."""
    code = main(["validate", "--config", str(EXAMPLE)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "конфигурация корректна" in captured.out
    assert "провайдеров: 1; локаций: 1" in captured.out
    assert captured.err == ""


def test_cli_validate_exits_two_on_broken_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ошибка конфига — код возврата 2 и сообщение с путём до места (FR-05)."""
    broken = tmp_path / "config.yaml"
    broken.write_text("locations: []\nproviders: []\n", encoding="utf-8")
    code = main(["validate", "--config", str(broken)])
    captured = capsys.readouterr()
    assert code == EXIT_CONFIG_ERROR
    assert "ошибка конфигурации" in captured.err
    assert "список источников данных пуст" in captured.err


def test_cli_locations_prints_locations_and_providers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``icewizard locations`` печатает водоёмы, их источники и пороги (FR-35)."""
    code = main(["locations", "--config", str(EXAMPLE)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "senezh — Озеро Сенеж" in captured.out
    assert "senezh (rp5, станция 27612)" in captured.out
    assert "55.83135/37.62204" in captured.out
    assert "замер 2024-12-01: 0.08 м" in captured.out
    assert "пороги: лёд 0.07 м" in captured.out
    assert captured.err == ""


def test_cli_locations_exits_two_on_broken_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``icewizard locations`` на битом конфиге — тоже код 2 (FR-35)."""
    broken = tmp_path / "config.yaml"
    broken.write_text("providers: []\nlocations: []\n", encoding="utf-8")
    assert main(["locations", "--config", str(broken)]) == EXIT_CONFIG_ERROR
    assert "ошибка конфигурации" in capsys.readouterr().err
