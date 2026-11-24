"""Проверки источника MET Norway: разбор ответа, СИ + UTC, тип и масса снега (FR-06, FR-07, FR-37).

Фикстура ``fixtures/met_no/forecast_sample.json`` — выдержка ответа Locationforecast 2.0
(``compact``): оболочка, сетка сроков, состав величин, единицы и блоки осадков повторяют живой
ответ источника (проверено 2026-11-11), значения вымышлены. Сеть в тестах не используется:
HTTP-сессия подменяется, поэтому проверяется именно разбор — ``Z`` → UTC, проценты → доля, сумма
осадков за интервал вместо часовой интенсивности (решение от 2026-11-11, вариант «A»), вывод вида
и массы снега, пропуски как ``None`` (P7), окно прогноза от подменённого часа и обязательный
контакт в ``User-Agent`` (требование MET Norway).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import pytest
import requests
import yaml
from icewizard.config import Config, parse_config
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
from icewizard.providers.http import DEFAULT_USER_AGENT, Fetcher
from icewizard.providers.met_no import (
    FORECAST_URL,
    MAX_FORECAST_DAYS,
    PRECIP_BLOCKS,
    PROVIDER_TYPE,
    MetNoProvider,
    Precipitation,
    has_contact,
    parse_time,
    parse_timeseries,
    precipitation_details,
    precipitation_of,
    symbol_precip_type,
)

UTC = timezone.utc
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "met_no"
EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config.example.yaml"

#: Контакт в ``User-Agent``: MET Norway требует его от клиента, без него источник не собирается.
CONTACT_UA = "ice-wizard-test/0.1 (contact@example.org)"

#: Точка прогноза из фикстуры — та же, что в записи ``forecast`` примера конфига.
FORECAST_LAT = 55.75583
FORECAST_LON = 37.61778

#: Момент, от которого считается окно прогноза: первый срок фикстуры — 2026-11-11T15:00Z.
START = datetime(2026, 11, 11, 15, tzinfo=UTC)


def _fixture() -> str:
    """Текст фикстуры: тело ответа источника (значения вымышлены)."""
    return (FIXTURES / "forecast_sample.json").read_text(encoding="utf-8")


def _payload() -> dict[str, Any]:
    """JSON-ответ из фикстуры (структура — с живого ответа, значения вымышлены)."""
    return cast("dict[str, Any]", json.loads(_fixture()))


def _entry(index: int) -> Mapping[str, Any]:
    """Блок ``data`` срока фикстуры: проверки осадков идут по сырому ответу, а не по ряду."""
    entries = _payload()["properties"]["timeseries"]
    return cast("Mapping[str, Any]", entries[index]["data"])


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
) -> tuple[MetNoProvider, _FakeSession]:
    """Источник с подменённой сессией: сеть не нужна, вызовы видны в ``session.calls``."""
    session = _FakeSession(body)
    arguments: dict[str, Any] = {
        "id": "moscow_met_no",
        "forecast_latitude": FORECAST_LAT,
        "forecast_longitude": FORECAST_LON,
        "user_agent": CONTACT_UA,
        "fetcher": Fetcher(session=session, user_agent=CONTACT_UA),
    }
    arguments.update(params)
    if clock is not None:
        arguments["clock"] = clock
    return MetNoProvider(**arguments), session


def _params(session: _FakeSession) -> Mapping[str, str]:
    """Параметры запроса, ушедшего источнику (проверки точки и UTC)."""
    return cast("Mapping[str, str]", session.calls[0]["params"])


def _clock(moment: datetime) -> Callable[[], datetime]:
    """Подменяемый текущий момент: окно прогноза считается от него (сети не нужно)."""

    def now() -> datetime:
        return moment

    return now


def _point() -> ProviderPoint:
    """Точка запроса без координат: прогноз берёт их из записи провайдера (FR-03)."""
    return ProviderPoint(station_code="27612")


# --- Реестр источников --------------------------------------------------------


def test_provider_is_registered() -> None:
    """Модуль регистрирует себя сам: тип в реестре и в допустимых типах конфига (NFR-10)."""
    assert PROVIDER_TYPE == "met-no"
    assert PROVIDER_TYPE in PROVIDER_REGISTRY
    assert PROVIDER_TYPE in declared_provider_types()
    assert PROVIDER_TYPE not in PLANNED_PROVIDER_TYPES
    provider = create_provider(
        PROVIDER_TYPE,
        id="met",
        forecast_latitude=FORECAST_LAT,
        forecast_longitude=FORECAST_LON,
        user_agent=CONTACT_UA,
    )
    assert isinstance(provider, WeatherProvider)
    assert provider.type == PROVIDER_TYPE
    assert isinstance(provider, MetNoProvider)


def test_provider_factory_requires_id() -> None:
    """Запись без ``id`` источником не становится: имя нужно атрибуции и логу (FR-03)."""
    with pytest.raises(ProviderError, match="id"):
        create_provider(PROVIDER_TYPE, user_agent=CONTACT_UA)


def test_provider_factory_requires_contact() -> None:
    """Без контакта в ``User-Agent`` источник не собирается: MET Norway требует контакт (FR-35)."""
    with pytest.raises(SeriesError, match="контакт"):
        create_provider(
            PROVIDER_TYPE,
            id="met",
            forecast_latitude=FORECAST_LAT,
            forecast_longitude=FORECAST_LON,
        )


# --- Время и контакт ----------------------------------------------------------


def test_parse_time_zulu_is_utc() -> None:
    """``Z`` в конце срока — это UTC: время приходит уже в нужной зоне (FR-06)."""
    assert parse_time("2026-11-11T15:00:00Z") == datetime(2026, 11, 11, 15, tzinfo=UTC)


def test_parse_time_respects_offset() -> None:
    """Если источник вернул смещение, момент всё равно приводится к UTC (FR-06)."""
    assert parse_time("2026-11-11T18:00:00+03:00") == datetime(2026, 11, 11, 15, tzinfo=UTC)


def test_parse_time_without_zone_is_utc() -> None:
    """Время без зоны принимается как UTC: иначе точка ряда не прошла бы проверку FR-06."""
    assert parse_time("2026-11-11T15:00:00") == datetime(2026, 11, 11, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (CONTACT_UA, True),
        ("ice-wizard/0.1 (https://example.org/ice-wizard)", True),
        (DEFAULT_USER_AGENT, False),
        ("ice-wizard/0.1", False),
    ],
)
def test_has_contact(user_agent: str, expected: bool) -> None:
    """Контакт — e-mail или ссылка; безличное имя клиента контактом не считается (FR-35)."""
    assert has_contact(user_agent) is expected


# --- Код погоды → вид осадков -------------------------------------------------


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("lightsnow", PrecipType.SNOW),
        ("snowshowers_day", PrecipType.SNOW),
        ("heavysnow_polartwilight", PrecipType.SNOW),
        ("sleet", PrecipType.MIXED),
        ("lightsleet", PrecipType.MIXED),
        ("sleetshowersandthunder_night", PrecipType.MIXED),
        ("rain", PrecipType.RAIN),
        ("lightrainshowers_night", PrecipType.RAIN),
        ("rainandthunder", PrecipType.RAIN),
        ("clearsky", None),
        ("fair_day", None),
        ("partlycloudy_night", None),
        ("cloudy", None),
        ("fog", None),
        ("", None),
        (None, None),
        (42, None),
    ],
)
def test_symbol_precip_type(symbol: object, expected: PrecipType | None) -> None:
    """Код погоды разбирается по группе: снег, слякоть, дождь; прочие коды — не про осадки."""
    assert symbol_precip_type(symbol) is expected


def test_precip_blocks_order() -> None:
    """Осадки берутся из самого точного блока: час важнее шести часов, шесть — двенадцати."""
    assert tuple(PRECIP_BLOCKS) == ("next_1_hours", "next_6_hours", "next_12_hours")
    assert [PRECIP_BLOCKS[block] for block in PRECIP_BLOCKS] == [1, 6, 12]


# --- Разбор ряда --------------------------------------------------------------


def test_parse_timeseries_keeps_source_grid() -> None:
    """Точка — на каждый срок источника: час сменяется шестью, часы между сроками — разрыв."""
    points = parse_timeseries(_payload())
    assert len(points) == 20
    assert points[0].time_utc == START
    assert points[-1].time_utc == datetime(2026, 11, 13, 6, tzinfo=UTC)
    steps = [
        (b.time_utc - a.time_utc).total_seconds() / 3600
        for a, b in zip(points, points[1:], strict=False)
    ]
    assert steps == [1.0] * 15 + [6.0] * 4


def test_parse_timeseries_converts_to_si_and_utc() -> None:
    """Величины приводятся к СИ, время — к UTC (FR-06, FR-07)."""
    first = parse_timeseries(_payload())[0]
    assert first.time_utc == datetime(2026, 11, 11, 15, tzinfo=UTC)
    assert first.temp_c == pytest.approx(2.2)
    assert first.wind_ms == pytest.approx(2.4)
    assert first.cloud_fraction == pytest.approx(1.0)
    assert first.humidity_fraction == pytest.approx(0.729)
    assert first.pressure_hpa == pytest.approx(1013.0)
    assert first.precip_kg_m2 == pytest.approx(0.0)
    assert first.precip_type is PrecipType.NONE
    assert first.snowfall_kg_m2 == pytest.approx(0.0)


def test_parse_timeseries_has_no_snow_depth_or_radiation() -> None:
    """В ``compact`` нет высоты снега и радиации: это пропуск, а не ноль (P7, FR-07)."""
    for point in parse_timeseries(_payload()):
        assert point.snow_depth_m is None
        assert point.shortwave_w_m2 is None


def test_parse_timeseries_cloud_extremes() -> None:
    """Облачность 100 % — это 1.0, 20 % — 0.2, 0 % — 0.0: доля, а не проценты (FR-06)."""
    points = parse_timeseries(_payload())
    assert points[0].cloud_fraction == pytest.approx(1.0)
    assert points[15].cloud_fraction == pytest.approx(0.2)
    assert points[17].cloud_fraction == pytest.approx(0.0)


def test_precipitation_of_prefers_hourly_block() -> None:
    """Часовой блок точнее шестичасового, поэтому сумма берётся из него (решение «A»)."""
    precip = precipitation_of(_entry(3))
    assert precip.amount_kg_m2 == pytest.approx(0.4)
    assert precip.period_hours == 1
    assert precip.precip_type is PrecipType.SNOW


def test_precipitation_of_falls_back_to_six_hours() -> None:
    """Пустой часовой блок не мешает: сумма берётся из шестичасового с интервалом 6 ч."""
    precip = precipitation_of(_entry(7))
    assert precip.amount_kg_m2 == pytest.approx(1.5)
    assert precip.period_hours == 6
    assert precip.precip_type is PrecipType.SNOW


def test_precipitation_of_twelve_hours_is_last_resort() -> None:
    """Двенадцатичасовой блок — последняя очередь: он грубее и в живом ответе пуст."""
    precip = precipitation_of(
        {
            "next_12_hours": {
                "summary": {"symbol_code": "snow"},
                "details": {"precipitation_amount": 0.8},
            }
        }
    )
    assert precip.amount_kg_m2 == pytest.approx(0.8)
    assert precip.period_hours == 12
    assert precip.precip_type is PrecipType.SNOW


def test_precipitation_of_without_blocks_is_missing() -> None:
    """Срок без блоков осадков — пропуск, а не ноль: в живом ответе такие сроки были (P7)."""
    precip = precipitation_of(_entry(11))
    assert precip.amount_kg_m2 is None
    assert precip.period_hours is None
    assert precip.precip_type is None


def test_parse_timeseries_keeps_interval_sum() -> None:
    """Сумма за 6 часов остаётся суммой за 6 часов: в часовую интенсивность её не пересчитывают."""
    point = parse_timeseries(_payload())[15]
    assert point.precip_kg_m2 == pytest.approx(2.5)
    assert point.precip_type is PrecipType.MIXED
    assert point.snowfall_kg_m2 is None
    assert precipitation_of(_entry(15)).period_hours == 6


def test_parse_timeseries_snowfall_is_water_equivalent() -> None:
    """Масса снега — водный эквивалент осадков у кодов снега (FR-07)."""
    points = parse_timeseries(_payload())
    assert points[3].precip_type is PrecipType.SNOW
    assert points[3].snowfall_kg_m2 == pytest.approx(0.4)
    assert points[19].precip_type is PrecipType.SNOW
    assert points[19].snowfall_kg_m2 == pytest.approx(3.0)


def test_parse_timeseries_rain_has_no_snow() -> None:
    """Дождь: осадки как есть, масса снега — ноль (FR-07)."""
    point = parse_timeseries(_payload())[5]
    assert point.precip_type is PrecipType.RAIN
    assert point.precip_kg_m2 == pytest.approx(0.3)
    assert point.snowfall_kg_m2 == pytest.approx(0.0)


def test_parse_timeseries_unknown_phase_keeps_amount() -> None:
    """Сумма есть, а код не про осадки: вид «неизвестно», масса снега не подставляется (P7)."""
    point = parse_timeseries(_payload())[18]
    assert point.precip_kg_m2 == pytest.approx(0.5)
    assert point.precip_type is PrecipType.UNKNOWN
    assert point.snowfall_kg_m2 is None


def test_parse_timeseries_dry_terms() -> None:
    """Нулевая сумма — «осадков не было», а не пропуск: тип NONE и масса снега ноль (P7)."""
    point = parse_timeseries(_payload())[12]
    assert point.precip_type is PrecipType.NONE
    assert point.precip_kg_m2 == pytest.approx(0.0)
    assert point.snowfall_kg_m2 == pytest.approx(0.0)


def test_parse_timeseries_nulls_are_gaps() -> None:
    """``null`` источника — пропуск величины, а не ноль (P7)."""
    points = parse_timeseries(_payload())
    assert points[6].temp_c is None
    assert points[6].humidity_fraction is None
    assert points[7].cloud_fraction is None
    assert points[7].precip_kg_m2 == pytest.approx(1.5)
    assert points[11].precip_kg_m2 is None
    assert points[11].precip_type is None
    assert points[11].temp_c == pytest.approx(-1.0)


@pytest.mark.parametrize(
    ("precip", "expected"),
    [
        (Precipitation(None, None, None), (None, None)),
        (Precipitation(5e-4, 1, PrecipType.RAIN), (PrecipType.NONE, 0.0)),
        (Precipitation(0.0, 1, PrecipType.SNOW), (PrecipType.NONE, 0.0)),
        (Precipitation(1.2, 6, PrecipType.SNOW), (PrecipType.SNOW, 1.2)),
        (Precipitation(0.5, 1, PrecipType.RAIN), (PrecipType.RAIN, 0.0)),
        (Precipitation(0.5, 6, PrecipType.MIXED), (PrecipType.MIXED, None)),
        (Precipitation(0.5, 6, None), (PrecipType.UNKNOWN, None)),
    ],
)
def test_precipitation_details(
    precip: Precipitation, expected: tuple[PrecipType | None, float | None]
) -> None:
    """Вид осадков и масса снега: снег — водный эквивалент, слякоть — без доли снега (P7)."""
    assert precipitation_details(precip) == expected


# --- Ошибки разбора -----------------------------------------------------------


def _first_term(payload: dict[str, Any]) -> dict[str, Any]:
    """Первый срок ответа: удобно «портить» по одному полю."""
    return cast("dict[str, Any]", payload["properties"]["timeseries"][0])


def _first_data(payload: dict[str, Any]) -> dict[str, Any]:
    """``data`` первого срока — там блоки ``instant`` и осадков."""
    return cast("dict[str, Any]", _first_term(payload)["data"])


def _first_details(payload: dict[str, Any]) -> dict[str, Any]:
    """Мгновенные величины первого срока."""
    return cast("dict[str, Any]", _first_data(payload)["instant"]["details"])


def test_parse_timeseries_requires_properties() -> None:
    """Без ``properties`` разбирать нечего: ошибка источника, а не пустой ряд (P7)."""
    payload = _payload()
    del payload["properties"]
    with pytest.raises(ProviderError, match="properties"):
        parse_timeseries(payload)


def test_parse_timeseries_requires_timeseries() -> None:
    """``properties`` без ``timeseries`` — та же ошибка: состав ответа изменился."""
    payload = _payload()
    payload["properties"] = {"meta": {}}
    with pytest.raises(ProviderError, match="timeseries"):
        parse_timeseries(payload)


def test_parse_timeseries_rejects_non_object_term() -> None:
    """Срок не объектом — разбор невозможен: читать наугад нельзя (P7)."""
    payload = _payload()
    payload["properties"]["timeseries"][0] = "срок"
    with pytest.raises(ProviderError, match="не объект JSON"):
        parse_timeseries(payload)


def test_parse_timeseries_requires_time() -> None:
    """Срок без времени не привязать к часу: ошибка разбора."""
    payload = _payload()
    del _first_term(payload)["time"]
    with pytest.raises(ProviderError, match="нет времени"):
        parse_timeseries(payload)


def test_parse_timeseries_requires_data() -> None:
    """Срок без ``data`` — ошибка разбора, а не пропуск всего часа."""
    payload = _payload()
    del _first_term(payload)["data"]
    with pytest.raises(ProviderError, match="нет блока data"):
        parse_timeseries(payload)


def test_parse_timeseries_requires_instant_details() -> None:
    """Без ``instant.details`` величин нет: ошибка разбора (ожидается состав FR-07)."""
    payload = _payload()
    _first_data(payload)["instant"] = {}
    with pytest.raises(ProviderError, match="instant.details"):
        parse_timeseries(payload)


def test_parse_timeseries_rejects_text_value() -> None:
    """Текст вместо числа — испорченный ответ, а не пропуск (P7)."""
    payload = _payload()
    _first_details(payload)["air_temperature"] = "2.2"
    with pytest.raises(ProviderError, match="не число"):
        parse_timeseries(payload)


def test_parse_timeseries_rejects_cloud_out_of_range() -> None:
    """Облачность больше 100 % означает не проценты: ошибка разбора ловит ловушку единиц."""
    payload = _payload()
    _first_details(payload)["cloud_area_fraction"] = 120.0
    with pytest.raises(ProviderError, match="вне диапазона"):
        parse_timeseries(payload)


def test_parse_timeseries_rejects_precipitation_text() -> None:
    """Сумма осадков текстом — та же ошибка разбора, что и у остальных величин."""
    payload = _payload()
    _first_data(payload)["next_1_hours"] = {
        "summary": {"symbol_code": "rain"},
        "details": {"precipitation_amount": "0.3"},
    }
    with pytest.raises(ProviderError, match="не число"):
        parse_timeseries(payload)


def test_parse_timeseries_reports_source_error() -> None:
    """Конверт ошибки источника сообщается как есть: код и причина (FR-35)."""
    with pytest.raises(ProviderError, match="Forbidden"):
        parse_timeseries({"error": {"code": "Forbidden", "message": "нет доступа"}})


def test_parse_timeseries_reports_plain_error() -> None:
    """Ошибка не объектом тоже читается: причина печатается без выдумывания кода."""
    with pytest.raises(ProviderError, match="нет доступа"):
        parse_timeseries({"error": "нет доступа"})


# --- Прогноз ------------------------------------------------------------------


def test_fetch_forecast_window_from_current_hour() -> None:
    """Окно — от текущего часа включительно до ``start + hours`` включительно (FR-06)."""
    provider, session = _provider(
        _fixture(), clock=_clock(datetime(2026, 11, 11, 15, 30, tzinfo=UTC))
    )
    series = provider.fetch_forecast(_point(), 4)
    assert isinstance(series, HourlySeries)
    assert series.kind is SeriesKind.FORECAST
    assert [point.time_utc for point in series.points] == [
        datetime(2026, 11, 11, hour, tzinfo=UTC) for hour in range(15, 20)
    ]
    assert session.calls[0]["url"] == FORECAST_URL
    assert session.calls[0]["method"] == "GET"
    params = _params(session)
    assert params["lat"] == "55.75583"
    assert params["lon"] == "37.61778"


def test_fetch_forecast_sends_contact_user_agent() -> None:
    """Контакт из настроек уходит в запрос: MET Norway требует его от клиента (FR-35)."""
    provider, session = _provider(_fixture(), clock=_clock(START))
    provider.fetch_forecast(_point(), 1)
    headers = cast("Mapping[str, str]", session.calls[0]["headers"])
    assert headers["User-Agent"] == CONTACT_UA


def test_fetch_forecast_carries_attribution() -> None:
    """Ряд несёт атрибуцию источника, а сводка отчёта — её короткую подпись (FR-37, ICE-91).

    Короткая подпись — та же лицензия без координат: точка данных у каждого водоёма
    своя (FR-03), и в общей подписи источника она повторялась бы на каждом водоёме.
    """
    provider, _ = _provider(_fixture(), clock=_clock(START))
    series = provider.fetch_forecast(_point(), 1)
    assert "MET Norway" in series.source
    assert "CC BY 4.0/NLOD" in series.source
    assert series.source_short == provider.source_short
    assert "MET Norway" in series.source_short and "CC BY 4.0/NLOD" in series.source_short
    assert "55.7558/37.6178" not in series.source_short  # точки данных в сводке нет


def test_fetch_forecast_tail_keeps_gaps() -> None:
    """Хвост прогноза разрежен: точка на срок, а часы между сроками — разрыв, не перенос (P7)."""
    provider, _ = _provider(_fixture(), clock=_clock(START))
    series = provider.fetch_forecast(_point(), 48)
    assert series.hours == 20
    assert series.coverage < 0.5
    assert series.gap_hours
    assert [point.time_utc.hour % 6 for point in series.points[15:]] == [0] * 5


def test_fetch_forecast_rejects_shorter_than_hour() -> None:
    """Прогноз меньше часа бессмыслен: ошибка вызова, а не пустое окно (FR-06)."""
    provider, session = _provider(_fixture(), clock=_clock(START))
    with pytest.raises(SeriesError, match="минимум на час"):
        provider.fetch_forecast(_point(), 0)
    assert session.calls == []


def test_fetch_forecast_over_api_limit_is_error() -> None:
    """Предел прогноза (9 суток) — ошибка, а не молча неполный ряд; в сеть не идём."""
    provider, session = _provider(_fixture(), clock=_clock(START))
    with pytest.raises(ProviderError, match=f"{MAX_FORECAST_DAYS} сутками"):
        provider.fetch_forecast(_point(), MAX_FORECAST_DAYS * 24 + 1)
    assert session.calls == []


def test_fetch_forecast_requires_coordinates() -> None:
    """Прогноз берёт координаты из ``forecast`` записи либо из точки вызова (FR-03)."""
    provider, _ = _provider(
        _fixture(),
        clock=_clock(START),
        forecast_latitude=None,
        forecast_longitude=None,
    )
    with pytest.raises(SeriesError, match="требует координаты"):
        provider.fetch_forecast(_point(), 2)
    series = provider.fetch_forecast(ProviderPoint(latitude=56.2, longitude=36.95), 2)
    assert series.hours == 3


def test_fetch_forecast_point_wins_over_record() -> None:
    """Координаты точки вызова важнее записи провайдера (FR-03)."""
    provider, session = _provider(_fixture(), clock=_clock(START))
    provider.fetch_forecast(ProviderPoint(latitude=56.2, longitude=36.95), 1)
    params = _params(session)
    assert params["lat"] == "56.20000"
    assert params["lon"] == "36.95000"


def test_fetch_forecast_without_terms_is_nodata() -> None:
    """Окно вне ряда — «данных нет»: пустой ряд вместо выдуманных часов (FR-35)."""
    provider, _ = _provider(_fixture(), clock=_clock(datetime(2027, 1, 1, tzinfo=UTC)))
    with pytest.raises(NoDataError, match="не отдал сроков"):
        provider.fetch_forecast(_point(), 3)


# --- Архив, настройки и ответы источника --------------------------------------


def test_fetch_archive_explains_frost() -> None:
    """Архив MET Norway — отдельный сервис Frost: ошибка с подсказкой, а не пустой ряд (FR-03)."""
    provider, session = _provider(_fixture(), clock=_clock(START))
    with pytest.raises(ProviderError, match="Frost"):
        provider.fetch_archive(_point(), START, START)
    assert session.calls == []


def test_user_agent_without_contact_is_error() -> None:
    """Безличный ``User-Agent`` для этого источника не годится: контакт обязателен (FR-35)."""
    with pytest.raises(SeriesError, match="контакт"):
        MetNoProvider(id="met", user_agent=DEFAULT_USER_AGENT)


def test_attribution_mentions_license_and_place() -> None:
    """Атрибуция называет источник, лицензию, точку и отсутствие архива (FR-37)."""
    provider, _ = _provider(_fixture())
    assert provider.type == PROVIDER_TYPE
    assert provider.id == "moscow_met_no"
    assert "MET Norway" in provider.attribution
    assert "CC BY 4.0/NLOD" in provider.attribution
    assert "55.7558/37.6178" in provider.attribution
    assert "Frost" in provider.attribution


def test_coordinates_must_be_paired() -> None:
    """Координаты точки прогноза задаются только вместе: иначе точка не определена (FR-03)."""
    with pytest.raises(SeriesError, match="только вместе"):
        _provider(_fixture(), forecast_latitude=FORECAST_LAT, forecast_longitude=None)


def test_coordinates_out_of_range() -> None:
    """Координаты вне диапазона — ошибка настроек, а не запрос в источник."""
    with pytest.raises(SeriesError, match="вне диапазона"):
        _provider(_fixture(), forecast_latitude=99.0, forecast_longitude=FORECAST_LON)


def test_request_rejects_non_json() -> None:
    """Ответ не JSON — ошибка источника с началом тела: разбирать нечего (FR-35)."""
    provider, _ = _provider("<html>сервис недоступен</html>", clock=_clock(START))
    with pytest.raises(ProviderError, match="не JSON"):
        provider.fetch_forecast(_point(), 1)


def test_request_rejects_non_object_json() -> None:
    """JSON не объектом (например, список) — та же ошибка источника (FR-35)."""
    provider, _ = _provider("[1, 2]", clock=_clock(START))
    with pytest.raises(ProviderError, match="не объект JSON"):
        provider.fetch_forecast(_point(), 1)


def test_request_reports_source_error_envelope() -> None:
    """Конверт ошибки от источника доходит до вызывающего с кодом и причиной (FR-35)."""
    body = json.dumps({"error": {"code": "Forbidden", "message": "нет доступа"}})
    provider, _ = _provider(body, clock=_clock(START))
    with pytest.raises(ProviderError, match="Forbidden"):
        provider.fetch_forecast(_point(), 1)


def test_fetch_forecast_empty_timeseries_is_nodata() -> None:
    """Пустой ``timeseries`` — «данных нет», а не ошибка разбора (FR-35)."""
    provider, _ = _provider('{"properties": {"timeseries": []}}', clock=_clock(START))
    with pytest.raises(NoDataError, match="не отдал сроков"):
        provider.fetch_forecast(_point(), 1)


# --- Конфигурация -------------------------------------------------------------


def _met_no_record(**overrides: Any) -> dict[str, Any]:
    """Запись ``providers[]`` для met-no: контакт в ``options``, точки ``archive``/``forecast``.

    Точки ``archive`` и ``forecast`` обязательны схемой 1.6; архив этим источником не
    используется (он у rp5/noaa-isd), но запись должна быть полной, как и у open-meteo.
    """
    record: dict[str, Any] = {
        "id": "moscow_met_no",
        "type": PROVIDER_TYPE,
        "station_code": "27612",
        "archive": {"latitude": 55.83135, "longitude": 37.62204},
        "forecast": {"latitude": FORECAST_LAT, "longitude": FORECAST_LON},
        "options": {"user_agent": CONTACT_UA},
    }
    record.update(overrides)
    return record


def _config_with(record: dict[str, Any]) -> Config:
    """Пример конфига плюс запись источника в разделе ``providers`` (1.6)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data.setdefault("providers", []).append(record)
    return parse_config(data, source="тест")


def test_provider_is_built_from_config() -> None:
    """Конфигурация собирает источник: точка ``forecast`` и контакт из ``options`` (1.6, FR-03)."""
    config = _config_with(_met_no_record())
    provider = config.build_provider(config.provider("moscow_met_no"))
    assert isinstance(provider, MetNoProvider)
    assert provider.id == "moscow_met_no"
    assert provider.type == PROVIDER_TYPE
    assert provider.settlement is None
    assert "55.7558/37.6178" in provider.attribution


def test_provider_keeps_free_options() -> None:
    """Свободные ``options`` источника сохраняются как есть: он берёт из них нужные себе (1.6)."""
    provider, _ = _provider(_fixture(), options={"user_agent": CONTACT_UA, "town_id": 5483})
    assert provider.options == {"user_agent": CONTACT_UA, "town_id": 5483}


def test_config_without_contact_builds_no_provider() -> None:
    """Запись без ``options.user_agent`` конфиг проходит, но источник не собирается (FR-35)."""
    config = _config_with(_met_no_record(options={}))
    with pytest.raises(SeriesError, match="контакт"):
        config.build_provider(config.provider("moscow_met_no"))


def test_config_accepts_met_no_type() -> None:
    """``met-no`` — реализованный тип: ``validate`` его принимает, «планируемым» он не является."""
    assert PROVIDER_TYPE in declared_provider_types()
    assert PROVIDER_TYPE not in PLANNED_PROVIDER_TYPES
