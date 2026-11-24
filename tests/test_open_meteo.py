"""Проверки источника Open-Meteo: разбор ответа, СИ + UTC, тип и масса снега (FR-06, FR-07, FR-37).

Фикстуры ``fixtures/open_meteo/*.json`` — выдержки ответов архива и прогноза: состав колонок и
единицы повторяют живой ответ источника (архив — проверено 2026-11-06, прогноз — 2026-11-10);
значения вымышлены.
Сеть в тестах не используется: HTTP-сессия подменяется, поэтому проверяется именно разбор —
запрошенные единицы (``wind_speed_unit=ms``) и зона (``timezone=GMT``), проценты → доля,
``null`` → пропуск, а не ноль (P7), и вывод массы снега как водного эквивалента осадков.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import pytest
import requests
import yaml
from icewizard.config import parse_config
from icewizard.providers import (
    PLANNED_PROVIDER_TYPES,
    PROVIDER_REGISTRY,
    HourlySeries,
    NoDataError,
    PrecipType,
    ProviderError,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    WeatherProvider,
    create_provider,
    declared_provider_types,
)
from icewizard.providers.http import Fetcher
from icewizard.providers.open_meteo import (
    ARCHIVE_URL,
    FORECAST_URL,
    HOURLY_VARIABLES,
    MAX_FORECAST_DAYS,
    PROVIDER_TYPE,
    OpenMeteoProvider,
    combine_precipitation,
    parse_hourly,
    parse_time,
)

UTC = timezone.utc
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "open_meteo"
EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config.example.yaml"

#: Точка архива из фикстуры — та же, что в записи ``archive`` источника примера конфига.
ARCHIVE_LAT = 55.83135
ARCHIVE_LON = 37.62204


def _fixture(name: str) -> str:
    """Текст фикстуры: тело ответа источника (значения вымышлены)."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def _payload(name: str) -> dict[str, Any]:
    """JSON-ответ из фикстуры (структура — с живого ответа, значения вымышлены)."""
    return cast("dict[str, Any]", json.loads(_fixture(name)))


def _archive_payload() -> dict[str, Any]:
    """Разобранный ответ архива: удобно «портить» по одному полю."""
    return _payload("archive_sample.json")


class _FakeSession:
    """Подмена HTTP-сессии: отдаёт заданное тело и запоминает вызовы (сеть не нужна)."""

    def __init__(self, body: str, *, status: int = 200) -> None:
        self.body = body
        self.status = status
        self.calls: list[dict[str, object]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> requests.Response:
        """Записать вызов и вернуть синтетический ответ ``requests``."""
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": params,
                "data": data,
                "headers": headers,
                "timeout": timeout,
            }
        )
        response = requests.Response()
        response.status_code = self.status
        response.url = url
        response.reason = "OK"
        response.encoding = "utf-8"
        response._content = self.body.encode("utf-8")
        response._content_consumed = True
        return response


def _provider(
    body: str, *, clock: Callable[[], datetime] | None = None, **params: Any
) -> tuple[OpenMeteoProvider, _FakeSession]:
    """Источник с подменённой сессией: сеть не нужна, вызовы видны в ``session.calls``."""
    session = _FakeSession(body)
    arguments: dict[str, Any] = {
        "id": "senezh_open_meteo",
        "archive_latitude": ARCHIVE_LAT,
        "archive_longitude": ARCHIVE_LON,
        "forecast_latitude": 55.75583,
        "forecast_longitude": 37.61778,
        "fetcher": Fetcher(session=session),
    }
    arguments.update(params)
    if clock is not None:
        arguments["clock"] = clock
    return OpenMeteoProvider(**arguments), session


def _params(session: _FakeSession) -> Mapping[str, str]:
    """Параметры запроса, ушедшего источнику (проверки СИ и UTC)."""
    return cast("Mapping[str, str]", session.calls[0]["params"])


def _point() -> ProviderPoint:
    """Точка запроса без координат: архив берёт их из записи провайдера (FR-03)."""
    return ProviderPoint(station_code="27612")


#: Окно часов в фикстурах: 2024-11-01, 00:00…07:00 UTC.
_START = datetime(2024, 11, 1, tzinfo=UTC)
_END = datetime(2024, 11, 1, 7, tzinfo=UTC)


# --- Реестр источников --------------------------------------------------------


def test_provider_is_registered() -> None:
    """Модуль регистрирует себя сам: тип в реестре и в допустимых типах конфига (NFR-10)."""
    assert PROVIDER_TYPE in PROVIDER_REGISTRY
    assert PROVIDER_TYPE in declared_provider_types()
    assert PROVIDER_TYPE not in PLANNED_PROVIDER_TYPES
    provider = create_provider(
        PROVIDER_TYPE, id="om", archive_latitude=ARCHIVE_LAT, archive_longitude=ARCHIVE_LON
    )
    assert isinstance(provider, WeatherProvider)
    assert provider.type == PROVIDER_TYPE
    assert isinstance(provider, OpenMeteoProvider)


def test_provider_factory_requires_id() -> None:
    """Запись без ``id`` источником не становится: имя нужно атрибуции и логу (FR-03)."""
    with pytest.raises(ProviderError, match="id"):
        create_provider(PROVIDER_TYPE)


# --- Разбор времени и целых процентов ----------------------------------------


def test_parse_time_assumes_utc() -> None:
    """Время ответа без зоны — это UTC: источник запрошен с ``timezone=GMT`` (FR-06)."""
    assert parse_time("2024-11-01T00:00") == datetime(2024, 11, 1, 0, 0, tzinfo=UTC)


def test_parse_time_respects_offset() -> None:
    """Если источник вернул смещение, момент всё равно приводится к UTC (FR-06)."""
    assert parse_time("2024-11-01T03:00+03:00") == datetime(2024, 11, 1, 0, 0, tzinfo=UTC)


# --- Разбор часового ряда -----------------------------------------------------


def test_parse_hourly_converts_to_si_and_utc() -> None:
    """Величины приводятся к СИ, время — к UTC, а ряд остаётся часовым (FR-06, FR-07)."""
    points = parse_hourly(_payload("archive_sample.json"))
    assert len(points) == 8
    first = points[0]
    assert first.time_utc == datetime(2024, 11, 1, tzinfo=UTC)
    assert first.temp_c == pytest.approx(-3.2)
    assert first.wind_ms == pytest.approx(2.5)
    assert first.cloud_fraction == pytest.approx(0.87)
    assert first.precip_kg_m2 == pytest.approx(0.0)
    assert first.precip_type is PrecipType.NONE
    assert first.snow_depth_m == pytest.approx(0.04)
    assert first.humidity_fraction == pytest.approx(0.92)
    assert first.pressure_hpa == pytest.approx(1012.3)
    assert first.shortwave_w_m2 == pytest.approx(0.0)
    hour = points[1].time_utc - points[0].time_utc
    assert hour == points[2].time_utc - points[1].time_utc
    assert hour.total_seconds() == 3600.0


def test_parse_hourly_keeps_nulls_as_gaps() -> None:
    """``null`` источника — пропуск, а не ноль: и температура, и компоненты осадков (P7)."""
    points = parse_hourly(_payload("archive_sample.json"))
    gap = points[5]
    assert gap.temp_c is None
    assert gap.precip_kg_m2 == pytest.approx(0.5)
    assert gap.precip_type is PrecipType.UNKNOWN
    assert gap.snowfall_kg_m2 is None
    assert gap.snow_depth_m is not None
    dry = points[4]
    assert dry.precip_kg_m2 == pytest.approx(0.0)
    assert dry.precip_type is PrecipType.NONE
    assert dry.snowfall_kg_m2 == pytest.approx(0.0)


def test_snow_mass_is_water_equivalent_of_snow() -> None:
    """Масса снега — остаток осадков, а не высота снега ``snowfall`` (FR-07, 2026-11-06)."""
    by_hour = {point.time_utc.hour: point for point in parse_hourly(_archive_payload())}
    snow = by_hour[1]
    assert snow.precip_type is PrecipType.SNOW
    assert snow.precip_kg_m2 == pytest.approx(1.2)
    assert snow.snowfall_kg_m2 == pytest.approx(1.2)
    mixed = by_hour[2]
    assert mixed.precip_type is PrecipType.MIXED
    assert mixed.snowfall_kg_m2 == pytest.approx(0.4)
    rain = by_hour[3]
    assert rain.precip_type is PrecipType.RAIN
    assert rain.snowfall_kg_m2 == pytest.approx(0.0)


def test_optional_columns_may_be_absent() -> None:
    """Необязательные величины (FR-07) могут не прийти: тогда они остаются пропуском."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    for key in ("relative_humidity_2m", "surface_pressure", "shortwave_radiation"):
        del hourly[key]
    points = parse_hourly(payload)
    assert points[0].humidity_fraction is None
    assert points[0].pressure_hpa is None
    assert points[0].shortwave_w_m2 is None
    assert points[0].temp_c is not None


def test_missing_precip_components_leave_type_unknown() -> None:
    """Без разделения осадков тип часа — «неизвестно», масса снега пуста: догадок нет (P7)."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    for key in ("rain", "showers"):
        del hourly[key]
    by_hour = {point.time_utc.hour: point for point in parse_hourly(payload)}
    assert by_hour[1].precip_kg_m2 == pytest.approx(1.2)
    assert by_hour[1].precip_type is PrecipType.UNKNOWN
    assert by_hour[1].snowfall_kg_m2 is None
    assert by_hour[0].precip_type is PrecipType.NONE
    assert by_hour[0].snowfall_kg_m2 == pytest.approx(0.0)


# --- Тип и масса осадков ------------------------------------------------------


@pytest.mark.parametrize(
    ("precip", "rain", "showers", "kind", "snow"),
    [
        (None, 0.0, 0.0, None, None),
        (0.0, 0.0, 0.0, PrecipType.NONE, 0.0),
        (0.0005, 0.0, 0.0, PrecipType.NONE, 0.0),
        (1.2, 0.0, 0.0, PrecipType.SNOW, 1.2),
        (0.8, 0.4, 0.0, PrecipType.MIXED, 0.4),
        (1.4, 1.2, 0.2, PrecipType.RAIN, 0.0),
        (0.5, None, None, PrecipType.UNKNOWN, None),
        (1.0, 1.5, 0.0, PrecipType.RAIN, 0.0),
    ],
)
def test_combine_precipitation(
    precip: float | None,
    rain: float | None,
    showers: float | None,
    kind: PrecipType | None,
    snow: float | None,
) -> None:
    """Вид осадков и масса снега из компонент: снег — остаток, догадок нет (FR-07, P7).

    Последний случай — несогласованные данные источника (жидких осадков больше, чем всех):
    масса снега остаётся нулём, а не отрицательным числом.
    """
    assert combine_precipitation(precip, rain, showers) == (kind, snow)


# --- Ошибки источника и формата -----------------------------------------------


def test_error_envelope_is_reported() -> None:
    """Конверт ``error``/``reason`` источника поднимается как ошибка провайдера (FR-35)."""
    with pytest.raises(ProviderError, match="запрос вне диапазона архива"):
        parse_hourly({"error": True, "reason": "запрос вне диапазона архива"})


def test_missing_required_column_is_error() -> None:
    """Без колонки состава FR-07 час не описать: это ошибка, а не молчаливый пропуск."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    del hourly["wind_speed_10m"]
    with pytest.raises(ProviderError, match="wind_speed_10m"):
        parse_hourly(payload)


def test_column_length_mismatch_is_error() -> None:
    """Короткая колонка ломает соответствие часов: ответ считается испорченным."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hourly["cloud_cover"] = hourly["cloud_cover"][:4]
    with pytest.raises(ProviderError, match="cloud_cover"):
        parse_hourly(payload)


def test_percent_out_of_range_is_error() -> None:
    """Облачность сверх 100 % молча не «нормализуется»: это ошибка разбора (FR-06)."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hourly["cloud_cover"][0] = 150
    with pytest.raises(ProviderError, match="cloud_cover"):
        parse_hourly(payload)


def test_impossible_optional_value_becomes_gap(caplog: pytest.LogCaptureFixture) -> None:
    """Невозможная необязательная величина — пропуск часа, а не потеря локации (FR-07, P7).

    Живой случай 2026-11-20: Open-Meteo вернул ``shortwave_radiation = -1.0`` на 2026-11-23
    18:00 UTC трём точкам из девяти, и строгая проверка диапазона убирала эти водоёмы из отчёта
    целиком — хотя радиация необязательна (FR-07) и в рабочем конфиге выключена (``melt.solar``).
    О пропущенной величине сказано в логе: молчаливой подмены значений нет (P7, FR-33).
    """
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hours = len(hourly["time"])
    hourly["shortwave_radiation"][0] = -1.0
    hourly["relative_humidity_2m"][0] = 150
    with caplog.at_level(logging.WARNING, logger="icewizard.providers.open_meteo"):
        points = parse_hourly(payload)
    assert len(points) == hours, "часы с невозможной необязательной величиной не теряются"
    assert points[0].shortwave_w_m2 is None
    assert points[0].humidity_fraction is None
    assert points[1].shortwave_w_m2 == pytest.approx(0.0), "соседние часы не задеты"
    assert points[1].humidity_fraction == pytest.approx(0.95)
    assert "shortwave_radiation" in caplog.text
    assert "relative_humidity_2m" in caplog.text


def test_impossible_pressure_becomes_gap(caplog: pytest.LogCaptureFixture) -> None:
    """Невозможное давление — пропуск часа, а не потеря локации (FR-07, P7, ICE-84).

    ``surface_pressure`` не входит в состав FR-07 и в ядро не идёт, но правило одно
    для всех необязательных колонок: величине, которой нельзя верить, в ряду места
    нет — как у радиации, — а часы при этом не теряются.
    """
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hours = len(hourly["time"])
    hourly["surface_pressure"][0] = -1.0
    hourly["surface_pressure"][1] = 2000.0
    with caplog.at_level(logging.WARNING, logger="icewizard.providers.open_meteo"):
        points = parse_hourly(payload)
    clean = parse_hourly(_archive_payload())
    assert len(points) == hours, "часы с невозможным давлением не теряются"
    assert points[0].pressure_hpa is None
    assert points[1].pressure_hpa is None
    assert points[2].pressure_hpa == clean[2].pressure_hpa, "соседние часы не задеты"
    assert "surface_pressure" in caplog.text


def test_impossible_required_value_is_still_an_error() -> None:
    """У обязательных колонок FR-07 правило прежнее: невозможная величина — сбой разбора.

    Иначе ветер способен тихо стать пропуском, и модель посчитает день по неполной погоде.
    """
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hourly["wind_speed_10m"][0] = -1.0
    with pytest.raises(SeriesError, match="wind_ms"):
        parse_hourly(payload)


def test_non_numeric_value_is_error() -> None:
    """Строка вместо числа — ошибка формата с именем колонки."""
    payload = _archive_payload()
    hourly = cast("dict[str, Any]", payload["hourly"])
    hourly["temperature_2m"][0] = "холодно"
    with pytest.raises(ProviderError, match="temperature_2m"):
        parse_hourly(payload)


def test_missing_hourly_block_is_error() -> None:
    """Ответ без блока ``hourly`` или без ``time`` разобрать нельзя."""
    with pytest.raises(ProviderError, match="hourly"):
        parse_hourly({})
    with pytest.raises(ProviderError, match="time"):
        parse_hourly({"hourly": {}})


def test_non_json_response_is_error() -> None:
    """HTML вместо JSON (страница ошибки) — понятная ошибка, а не падение разбора."""
    provider, _ = _provider("<html>503 Service Unavailable</html>")
    with pytest.raises(ProviderError, match="не JSON"):
        provider.fetch_archive(_point(), datetime(2024, 11, 1, tzinfo=UTC), _END)


def test_json_array_response_is_error() -> None:
    """Массив JSON вместо объекта — не ответ источника, и об этом сообщается."""
    provider, _ = _provider("[]")
    with pytest.raises(ProviderError, match="не объект JSON"):
        provider.fetch_archive(_point(), _START, _END)


# --- Архив --------------------------------------------------------------------


def test_archive_request_asks_si_and_utc() -> None:
    """Запрос архива: координаты, UTC, ветер в м/с и явный состав колонок FR-07 (FR-06)."""
    provider, session = _provider(_fixture("archive_sample.json"))
    provider.fetch_archive(_point(), _START, _END)
    assert session.calls[0]["method"] == "GET"
    assert session.calls[0]["url"] == ARCHIVE_URL
    params = _params(session)
    assert params["latitude"] == "55.83135"
    assert params["longitude"] == "37.62204"
    assert params["timezone"] == "GMT"
    assert params["wind_speed_unit"] == "ms"
    assert params["start_date"] == "2024-11-01"
    assert params["end_date"] == "2024-11-01"
    assert set(params["hourly"].split(",")) == set(HOURLY_VARIABLES)
    assert "snowfall" not in params["hourly"]


def test_archive_series_is_archive_kind_with_attribution() -> None:
    """Результат — часовой ряд в СИ и UTC с атрибуцией источника (FR-06, FR-07, FR-37)."""
    provider, _ = _provider(_fixture("archive_sample.json"))
    start = datetime(2024, 11, 1, 2, tzinfo=UTC)
    end = datetime(2024, 11, 1, 4, tzinfo=UTC)
    series = provider.fetch_archive(_point(), start, end)
    assert isinstance(series, HourlySeries)
    assert series.kind is SeriesKind.ARCHIVE
    assert len(series.points) == 3
    assert series.points[0].time_utc == start
    assert series.points[0].precip_type is PrecipType.MIXED
    assert series.points[0].snowfall_kg_m2 == pytest.approx(0.4)
    assert "Open-Meteo" in series.source
    assert "CC BY" in series.source
    # Сводка отчёта — та же лицензия без координат (ICE-91): координаты у каждого
    # водоёма свои (FR-03), и в общей подписи источника они стояли бы у каждого.
    assert series.source_short == provider.source_short
    assert "Open-Meteo" in series.source_short and "CC BY" in series.source_short
    assert "55.7558/37.6178" not in series.source_short


def test_archive_window_includes_both_bounds() -> None:
    """Окно ``[t_from, t_to]`` берётся целиком: час начала и час конца входят в ряд (FR-06)."""
    provider, _ = _provider(_fixture("archive_sample.json"))
    start = datetime(2024, 11, 1, 3, tzinfo=UTC)
    end = datetime(2024, 11, 1, 5, tzinfo=UTC)
    series = provider.fetch_archive(_point(), start, end)
    assert [point.time_utc.hour for point in series.points] == [3, 4, 5]


def test_archive_interval_through_midnight_asks_two_dates() -> None:
    """Интервал через сутки запрашивается двумя датами; данных нет — ``NoDataError`` (FR-06)."""
    provider, session = _provider(_fixture("archive_sample.json"))
    start = datetime(2024, 11, 1, 22, tzinfo=UTC)
    end = datetime(2024, 11, 2, 2, tzinfo=UTC)
    with pytest.raises(NoDataError, match="2024-11-02"):
        provider.fetch_archive(_point(), start, end)
    params = _params(session)
    assert params["start_date"] == "2024-11-01"
    assert params["end_date"] == "2024-11-02"


def test_archive_reversed_window_is_rejected() -> None:
    """Конец раньше начала — ошибка вызова, а не пустой ряд; в сеть не идём (FR-06)."""
    provider, session = _provider(_fixture("archive_sample.json"))
    with pytest.raises(SeriesError, match="раньше начала"):
        provider.fetch_archive(_point(), _END, _START)
    assert session.calls == []


def test_point_coordinates_override_record() -> None:
    """Координаты точки вызова важнее координат записи провайдера (FR-03)."""
    provider, session = _provider(_fixture("archive_sample.json"))
    provider.fetch_archive(ProviderPoint(latitude=56.2, longitude=36.95), _START, _END)
    params = _params(session)
    assert params["latitude"] == "56.20000"
    assert params["longitude"] == "36.95000"


def test_archive_requires_coordinates_somewhere() -> None:
    """Без координат ни в записи, ни в точке запрос невозможен: ошибка с подсказкой (FR-03)."""
    provider, _ = _provider(
        _fixture("archive_sample.json"), archive_latitude=None, archive_longitude=None
    )
    with pytest.raises(SeriesError, match="координаты"):
        provider.fetch_archive(_point(), _START, _END)


def test_half_given_coordinates_are_rejected() -> None:
    """Координаты задаются только парой: одна из двух — ошибка конфигурации (FR-03)."""
    with pytest.raises(SeriesError, match="вместе"):
        _provider(_fixture("archive_sample.json"), forecast_latitude=None, forecast_longitude=37.6)


def test_attribution_names_source_and_license() -> None:
    """Атрибуция — имя источника, координаты прогноза и лицензия CC BY 4.0 (FR-37)."""
    provider, _ = _provider(_fixture("archive_sample.json"))
    assert provider.attribution.startswith("Open-Meteo.com")
    assert "55.7558/37.6178" in provider.attribution
    assert "CC BY 4.0" in provider.attribution


# --- Прогноз ------------------------------------------------------------------


def _clock(hour: int, minute: int = 15) -> Callable[[], datetime]:
    """Подмена текущего момента: окно прогноза проверяется без ожидания и без сети."""
    moment = datetime(2024, 11, 1, hour, minute, tzinfo=UTC)

    def now() -> datetime:
        return moment

    return now


def test_forecast_window_starts_at_current_hour() -> None:
    """Окно — от текущего часа включительно до ``start + hours`` включительно (FR-06)."""
    provider, session = _provider(_fixture("forecast_sample.json"), clock=_clock(3))
    series = provider.fetch_forecast(_point(), 4)
    assert series.kind is SeriesKind.FORECAST
    assert [point.time_utc.hour for point in series.points] == [3, 4, 5, 6, 7]
    assert session.calls[0]["url"] == FORECAST_URL
    params = _params(session)
    assert params["latitude"] == "55.75583"
    assert params["longitude"] == "37.61778"
    assert params["forecast_days"] == "1"
    assert set(params["hourly"].split(",")) == set(HOURLY_VARIABLES)


def test_forecast_window_through_midnight_asks_two_days() -> None:
    """Окно через полночь покрывается двумя сутками запроса (``forecast_days``, FR-06)."""
    provider, session = _provider(_fixture("forecast_sample.json"), clock=_clock(22))
    with pytest.raises(NoDataError, match="прогноза"):
        provider.fetch_forecast(_point(), 6)
    assert _params(session)["forecast_days"] == "2"


def test_forecast_over_api_limit_is_error() -> None:
    """Предел прогноза API (16 суток) — ошибка, а не молча неполный ряд; в сеть не идём."""
    provider, session = _provider(_fixture("forecast_sample.json"), clock=_clock(0))
    with pytest.raises(ProviderError, match=f"{MAX_FORECAST_DAYS} сутками"):
        provider.fetch_forecast(_point(), MAX_FORECAST_DAYS * 24 + 24)
    assert session.calls == []


def test_forecast_rejects_shorter_than_hour() -> None:
    """Прогноз меньше часа бессмыслен: ошибка вызова, а не пустое окно (FR-06)."""
    provider, session = _provider(_fixture("forecast_sample.json"), clock=_clock(0))
    with pytest.raises(SeriesError, match="минимум на час"):
        provider.fetch_forecast(_point(), 0)
    assert session.calls == []


def test_forecast_requires_forecast_coordinates() -> None:
    """Прогноз берёт координаты из ``forecast`` записи либо из точки вызова (FR-03)."""
    provider, _ = _provider(
        _fixture("forecast_sample.json"),
        clock=_clock(0),
        forecast_latitude=None,
        forecast_longitude=None,
    )
    with pytest.raises(SeriesError, match="прогноз open-meteo требует координаты"):
        provider.fetch_forecast(_point(), 2)
    series = provider.fetch_forecast(ProviderPoint(latitude=56.2, longitude=36.95), 2)
    assert [point.time_utc.hour for point in series.points] == [0, 1, 2]


# --- Конфигурация -------------------------------------------------------------


def test_provider_is_built_from_config() -> None:
    """Конфигурация собирает источник: точки ``archive``/``forecast`` из записи (1.6, FR-03)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data.setdefault("providers", []).append(
        {
            "id": "senezh_open_meteo",
            "type": PROVIDER_TYPE,
            "station_code": "27612",
            "archive": {"latitude": 56.2, "longitude": 36.95},
            "forecast": {"latitude": 56.2, "longitude": 36.95},
        }
    )
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("senezh_open_meteo"))
    assert isinstance(provider, OpenMeteoProvider)
    assert provider.id == "senezh_open_meteo"
    assert provider.type == PROVIDER_TYPE
    assert provider.settlement is None
    assert "56.2000/36.9500" in provider.attribution
