"""Проверки источника rp5.ru: таблица станции, прогноз пункта, СИ + UTC, пропуски (FR-06, FR-07).

Фикстуры ``fixtures/rp5/synop_table.html`` (таблица станции) и
``fixtures/rp5/forecast_table.html`` (подробная таблица прогноза пункта) — синтетические
копии разметки (значения вымышлены: условия rp5.ru запрещают перепубликацию данных, R-2),
поэтому проверяется именно разбор: подписи источника, приведение к СИ, перевод местного
времени пункта в UTC, агрегация нескольких сроков одного часа и окно прогноза от текущего
часа (часы источника подменяются). Сеть в тестах не используется: HTTP-сессия
подменяется, а зона станции задаётся готовым ``tzinfo`` (база зон IANA есть не в каждом
окружении: Windows без пакета ``tzdata``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import pytest
import requests
import yaml
from icewizard.config import ConfigError, parse_config, tz_database_available
from icewizard.providers import (
    PROVIDER_REGISTRY,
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

#: Правило объединения видов осадков часа — общее для архивных источников, живёт рядом с
#: :class:`~icewizard.providers.base.PrecipType` (его использует и noaa-isd).
from icewizard.providers.base import combine_precip_types
from icewizard.providers.http import Fetcher
from icewizard.providers.rp5 import (
    PROVIDER_TYPE,
    Rp5Forecast,
    Rp5Observation,
    Rp5Provider,
    aggregate_hourly,
    forecast_to_points,
    parse_archive_table,
    parse_cloud_fraction,
    parse_forecast_cloud,
    parse_forecast_day,
    parse_forecast_humidity,
    parse_forecast_precip_type,
    parse_forecast_precipitation,
    parse_forecast_pressure,
    parse_forecast_snowfall,
    parse_forecast_table,
    parse_forecast_temperature,
    parse_forecast_wind,
    parse_precipitation,
    parse_snow_depth,
    parse_temperature,
    parse_wind,
    plan_requests,
    resolve_timezone,
)

UTC = timezone.utc
#: Зона станции в тестах — фиксированный сдвиг: база зон IANA есть не везде.
MSK = timezone(timedelta(hours=3), "MSK")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rp5" / "synop_table.html"
LEGACY_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rp5" / "synop_table_legacy.html"
FORECAST_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rp5" / "forecast_table.html"
EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config.example.yaml"

#: Адрес страницы архива по номеру ВМО: rp5 отвечает на него 301 в адрес страницы станции.
ARCHIVE_URL = "https://rp5.ru/archive.php?wmo_id=27612&lang=ru"
#: Куда этот адрес перенаправляет (проверено живой страницей 2026-11-11): сюда и уходит
#: запрос периода — при перенаправлении тело POST теряется, и выборка не доходит.
STATION_PAGE_URL = (
    "https://rp5.ru/%D0%90%D1%80%D1%85%D0%B8%D0%B2_%D0%BF%D0%BE%D0%B3%D0%BE%D0%B4%D1%8B_"
    "%D0%B2_%D0%9C%D0%BE%D1%81%D0%BA%D0%B2%D0%B5_(%D0%92%D0%94%D0%9D%D0%A5)"
)

#: Текущие сутки прогноза в тестах: подписи суток rp5 печатает без года.
FORECAST_TODAY = date(2026, 2, 9)
#: Имя страницы пункта у rp5: он печатает название в предложном падеже, подстановкой не выводится.
MOSCOW_PAGE = "Погода_в_Москве_(ВДНХ)"
#: Адрес страницы пункта «Москва (ВДНХ)»: кириллица в процентах, скобки — как есть.
MOSCOW_PAGE_URL = (
    "https://rp5.ru/%D0%9F%D0%BE%D0%B3%D0%BE%D0%B4%D0%B0_%D0%B2_%D0%9C%D0%BE%D1%81%D0%BA"
    "%D0%B2%D0%B5_(%D0%92%D0%94%D0%9D%D0%A5)"
)
#: Время часов фикстуры прогноза (местное время пункта): сутки 21…23, 00…05, 00…09.
FORECAST_HOURS: tuple[datetime, ...] = (
    datetime(2026, 2, 9, 21, 0, tzinfo=MSK),
    datetime(2026, 2, 9, 22, 0, tzinfo=MSK),
    datetime(2026, 2, 9, 23, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 0, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 1, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 2, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 3, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 4, 0, tzinfo=MSK),
    datetime(2026, 2, 10, 5, 0, tzinfo=MSK),
    datetime(2026, 2, 11, 0, 0, tzinfo=MSK),
    datetime(2026, 2, 11, 3, 0, tzinfo=MSK),
    datetime(2026, 2, 11, 6, 0, tzinfo=MSK),
    datetime(2026, 2, 11, 9, 0, tzinfo=MSK),
)

#: Колонки таблицы rp5, которые использует источник (порядок — как на странице).
COLUMNS: tuple[str, ...] = (
    "Дата / Местное время",
    "T",
    "DD",
    "Ff",
    "ff10",
    "ff3",
    "N",
    "WW",
    "W1",
    "W2",
    "RRR",
    "tR",
    "sss",
)


def _fixture(*, legacy: bool = False) -> str:
    """Разметка страницы станции из фикстуры (значения вымышлены, структура — с живой).

    ``legacy`` берёт ту же выдержку в прежней разметке таблицы (дата — отдельной
    строкой-заголовком суток): источник сменил её к 2026-11-11 (ICE-68), и обе разметки
    должны давать один и тот же ряд.
    """
    return (LEGACY_FIXTURE if legacy else FIXTURE).read_text(encoding="utf-8")


def _table(
    ww: str = "&nbsp;", *, t: str = "1.0 33", n: str = "100 %. 10 / 10", live: bool = False
) -> str:
    """Мини-таблица rp5 с одним сроком: удобно проверять разбор отдельной подписи.

    ``live`` собирает её в живой разметке архива (проверено 2026-11-11): дата суток — первая
    ячейка первой строки суток, поэтому строка срока длиннее заголовка на одну ячейку (ICE-68).
    """
    cells = [
        "21",
        t,
        "Ветер, дующий с запада",
        "Штиль",
        "&nbsp;",
        "&nbsp;",
        n,
        ww,
        "&nbsp;",
        "&nbsp;",
        "1.0 0.03",
        "12",
        "&nbsp;",
    ]
    body = "".join(f"<td>{cell}</td>" for cell in cells)
    if live:
        head = f'<th colspan="2">{COLUMNS[0]}</th>' + "".join(
            f"<th>{name}</th>" for name in COLUMNS[1:]
        )
        rows = f'<tr><td class="cl_dt" rowspan="1">2024г. 1 ноября, пятница</td>{body}</tr>'
    else:
        head = "".join(f"<th>{cell}</th>" for cell in COLUMNS)
        rows = f'<tr><td colspan="13">2024г. 1 ноября, пятница</td></tr><tr>{body}</tr>'
    return f'<table id="archiveTable"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>'


def _observations(*, legacy: bool = False) -> tuple[Rp5Observation, ...]:
    """Наблюдения из фикстуры: время — местное время станции (MSK)."""
    return parse_archive_table(_fixture(legacy=legacy), timezone=MSK)


class _FakeSession:
    """Подмена HTTP-сессии: отдаёт заданное тело и запоминает вызовы (сеть не нужна).

    ``final_url`` — адрес, на который «переехал» запрос (как у ``requests`` после 301):
    так проверяется, что период уходит на страницу станции, а не на ``archive.php``.
    """

    def __init__(self, body: str, *, status: int = 200, final_url: str | None = None) -> None:
        self.body = body
        self.status = status
        self.final_url = final_url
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
        response.url = self.final_url or url
        response.reason = "OK"
        response.encoding = "utf-8"
        response._content = self.body.encode("utf-8")
        response._content_consumed = True
        return response


def _provider() -> tuple[Rp5Provider, _FakeSession]:
    """Источник с подменённой сетью: второй элемент — записанные запросы."""
    session = _FakeSession(_fixture(), final_url=STATION_PAGE_URL)
    provider = Rp5Provider(
        id="vdnh",
        station_code="27612",
        timezone=MSK,
        fetcher=Fetcher(session=session, sleep=lambda _: None),
    )
    return provider, session


def _forecast_html() -> str:
    """Разметка подробной таблицы прогноза из фикстуры (структура — с живой страницы)."""
    return FORECAST_FIXTURE.read_text(encoding="utf-8")


def _forecast() -> tuple[Rp5Forecast, ...]:
    """Часы прогноза из фикстуры: время — местное время пункта (MSK)."""
    return parse_forecast_table(_forecast_html(), timezone=MSK, today=FORECAST_TODAY)


def _forecast_provider(
    *,
    clock: datetime,
    settlement: str | None = "Москва (ВДНХ)",
    page: str | None = MOSCOW_PAGE,
    town_id: str | None = None,
    body: str | None = None,
) -> tuple[Rp5Provider, _FakeSession]:
    """Источник прогноза с подменённой сетью: окно считается от подменённых часов ``clock``.

    По умолчанию задано имя страницы пункта (``options.rp5_page``) — настоящее у rp5;
    чтобы проверить, как имя собирается из названия пункта, ``page`` передают ``None``.
    """
    session = _FakeSession(_forecast_html() if body is None else body)
    provider = Rp5Provider(
        id="vdnh",
        settlement=settlement,
        page=page,
        town_id=town_id,
        timezone=MSK,
        fetcher=Fetcher(session=session, sleep=lambda _: None),
        clock=lambda: clock,
    )
    return provider, session


# --- разбор подписей источника -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [("-4.7 24", -4.7), ("9.1 48", 9.1), ("0.0 32", 0.0), ("", None)],
)
def test_temperature_is_celsius(text: str, expected: float | None) -> None:
    """Температура берётся как °C: второе число подписи — °F и игнорируется."""
    assert parse_temperature(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Тихий ветер (1 м/с) (4 км/ч) (2 мили/час)", 1.0),
        ("Свежий ветер (11 м/с) (40 км/ч)", 11.0),
        ("11 м/с 40 км/ч 25 миль/час", 11.0),
        ("Штиль", 0.0),
        ("Штиль, безветрие", 0.0),
        ("", None),
    ],
)
def test_wind_is_metres_per_second(text: str, expected: float | None) -> None:
    """Ветер — м/с: число берётся у «м/с», а не у «км/ч» или «миль/час» (FR-06)."""
    assert parse_wind(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("100 %. 10 / 10 . 8 окт", 1.0),
        ("60 %. 6 / 10 . 5 окт", 0.6),
        ("40 %. 4 / 10 . 3 окты", 0.4),
        ("20 – 30 %. 2 / 10 – 3 / 10 . 1-2 окты", 0.25),
        ("70 – 80 %. 7 / 10 – 8 / 10 . 6 окт", 0.75),
        ("90 или более, но не 100 % 9 / 10 или более, но не 10 / 10", 0.95),
        ("10 % или менее, но не 0 1 / 10 или менее, но не 0 окт", 0.05),
        ("Облаков нет. Облаков нет. Облаков нет.", 0.0),
        ("", None),
    ],
)
def test_cloudiness_becomes_a_fraction(text: str, expected: float | None) -> None:
    """Облачность — доля 0…1: проценты и октанты остаются на границе ввода (FR-06)."""
    assert parse_cloud_fraction(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("15.0 0.59", 15.0),
        ("0.5 0.02", 0.5),
        ("Осадков нет Осадков нет", 0.0),
        ("Следы осадков Следы осадков", 0.0),
        ("", None),
    ],
)
def test_precipitation_is_millimetres(text: str, expected: float | None) -> None:
    """Осадки за срок — кг/м² (≡ мм); «следы» и «нет» — 0.0, пустая ячейка — пропуск (P7)."""
    assert parse_precipitation(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"), [("42 16.5", 0.42), ("1 0.4", 0.01), ("0", 0.0), ("", None)]
)
def test_snow_depth_is_metres(text: str, expected: float | None) -> None:
    """Высота снежного покрова — метры, а не сантиметры (FR-06)."""
    assert parse_snow_depth(text) == expected


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("Снег с перерывами слабый в срок наблюдения.", PrecipType.SNOW),
        ("Снежная крупа слабая в срок наблюдения.", PrecipType.SNOW),
        ("Дождь незамерзающий непрерывный слабый в срок наблюдения.", PrecipType.RAIN),
        ("Дождь (незамерзающий) неливневый.", PrecipType.RAIN),
        ("Ливень (ливни).", PrecipType.RAIN),
        ("Дождь ледяной.", PrecipType.RAIN),
        ("Дождь со снегом слабый в срок наблюдения.", PrecipType.MIXED),
        ("Град.", PrecipType.UNKNOWN),
        ("Туман.", PrecipType.NONE),
    ],
)
def test_precipitation_type_from_source_phrases(phrase: str, expected: PrecipType) -> None:
    """Вид осадков по подписи: «ледяной дождь» — дождь, град — осадки неизвестного вида."""
    observation = parse_archive_table(_table(phrase), timezone=MSK)[0]
    assert combine_precip_types([observation.precip_type]) == expected


def test_combined_types_are_mixed() -> None:
    """Дождь и снег в одном часе — смешанные осадки; один вид — он же."""
    assert combine_precip_types([PrecipType.SNOW, PrecipType.RAIN]) is PrecipType.MIXED
    assert combine_precip_types([PrecipType.SNOW, PrecipType.NONE]) is PrecipType.SNOW
    assert combine_precip_types([PrecipType.NONE, PrecipType.NONE]) is PrecipType.NONE
    assert combine_precip_types([PrecipType.SNOW, PrecipType.UNKNOWN]) is PrecipType.UNKNOWN


# --- таблица и ряд -------------------------------------------------------------


def test_table_is_parsed_into_observations() -> None:
    """Строки-заголовки суток задают дату, сроки — час; год наследуется заголовками без года."""
    observations = _observations()
    assert len(observations) == 8
    assert observations[0].time == datetime(2024, 11, 2, 21, 0, tzinfo=MSK)
    assert observations[-1].time == datetime(2024, 10, 31, 15, 0, tzinfo=MSK)
    assert {item.time.year for item in observations} == {2024}


def test_both_live_layouts_give_the_same_series() -> None:
    """Обе разметки источника — одна и та же таблица, поэтому и ряд один (ICE-68).

    В живой разметке (``synop_table.html``, проверено 2026-11-11) дата суток — первая ячейка
    первой строки суток (``rowspan``), и строка суток на ячейку длиннее заголовка; в прежней
    (``synop_table_legacy.html``, проверено 2026-11-05) дата печаталась отдельной
    строкой-заголовком, а строки сроков совпадали с заголовком по числу ячеек. Значения в
    выдержках одни и те же, поэтому разбор обязан дать одинаковые наблюдения — включая
    время, порядок строк (от новых к старым) и пропуски величин (P7).
    """
    live = _observations()
    legacy = _observations(legacy=True)
    assert live == legacy
    assert len(live) == 8
    assert live[0].time == datetime(2024, 11, 2, 21, 0, tzinfo=MSK) == legacy[0].time
    assert [item.snow_depth_m is None for item in live] == [
        item.snow_depth_m is None for item in legacy
    ]


def test_values_are_converted_to_si() -> None:
    """Все величины приходят в СИ: °C, м/с, доля облачности, мм, метры (FR-06, FR-07)."""
    newest, later, morning, *rest = _observations()
    assert (newest.temp_c, newest.wind_ms, newest.cloud_fraction) == (1.4, 0.0, 0.0)
    assert (newest.precip_kg_m2, newest.snow_depth_m) == (0.0, None)
    assert newest.precip_type is PrecipType.NONE
    assert (later.wind_ms, later.cloud_fraction) == (1.0, 0.6)
    assert (morning.wind_ms, morning.cloud_fraction) == (11.0, 0.95)
    assert morning.precip_type is PrecipType.SNOW
    mixed = rest[0]
    assert mixed.precip_type is PrecipType.MIXED
    assert (mixed.precip_kg_m2, mixed.snow_depth_m) == (3.0, 0.01)
    snowy = rest[2]
    assert (snowy.precip_kg_m2, snowy.snow_depth_m) == (12.0, 0.42)
    assert snowy.precip_type is PrecipType.SNOW
    assert rest[-1].precip_type is PrecipType.RAIN


def test_missing_measurements_stay_none() -> None:
    """Пустая ячейка — пропуск, а не ноль (P7)."""
    observations = _observations()
    assert observations[0].snow_depth_m is None
    assert observations[1].precip_kg_m2 is None
    assert observations[4].precip_type is PrecipType.NONE


def test_aggregation_merges_terms_of_one_hour() -> None:
    """Несколько сроков одного часа: средние, сумма осадков, последняя высота снега (FR-06)."""
    hour = datetime(2024, 11, 1, 6, 0, tzinfo=MSK)
    points = aggregate_hourly(
        [
            Rp5Observation(
                time=hour,
                temp_c=-4.0,
                wind_ms=2.0,
                cloud_fraction=0.5,
                precip_kg_m2=1.0,
                precip_type=PrecipType.SNOW,
                snow_depth_m=0.10,
            ),
            Rp5Observation(
                time=hour.replace(minute=40),
                temp_c=-6.0,
                wind_ms=4.0,
                cloud_fraction=1.0,
                precip_kg_m2=2.0,
                precip_type=PrecipType.RAIN,
                snow_depth_m=0.12,
            ),
        ]
    )
    assert len(points) == 1
    point = points[0]
    assert point.time_utc == datetime(2024, 11, 1, 3, 0, tzinfo=UTC)
    assert (point.temp_c, point.wind_ms, point.cloud_fraction) == (-5.0, 3.0, 0.75)
    assert point.precip_kg_m2 == 3.0
    assert point.precip_type is PrecipType.MIXED
    assert point.snow_depth_m == 0.12
    assert point.snowfall_kg_m2 is None


def test_snowfall_mass_equals_snow_precipitation() -> None:
    """При типе «снег» масса снега равна осадкам за срок (пересчёт на воду)."""
    points = aggregate_hourly(
        [
            Rp5Observation(
                time=datetime(2024, 11, 1, 9, 0, tzinfo=MSK),
                temp_c=-2.0,
                precip_kg_m2=2.5,
                precip_type=PrecipType.SNOW,
            )
        ]
    )
    assert points[0].snowfall_kg_m2 == 2.5


# --- провайдер -----------------------------------------------------------------


def _payload(call: dict[str, object]) -> Mapping[str, str]:
    """Поля формы записанного вызова (тело POST)."""
    payload = call["data"]
    if not isinstance(payload, dict):
        raise AssertionError(f"ожидалось тело запроса, получено {payload!r}")
    return cast("Mapping[str, str]", payload)


def _posts(session: _FakeSession) -> list[Mapping[str, str]]:
    """Поля формы записанных POST-запросов: страницу станции сначала находят GET-ом."""
    return [_payload(call) for call in session.calls if call["method"] == "POST"]


def test_series_has_hourly_step_and_gaps() -> None:
    """Ряд часовой: 3-часовые сроки станции дают часы, остальное — разрыв (FR-06, P7)."""
    provider, session = _provider()
    series = provider.fetch_archive(
        ProviderPoint(station_code="27612"),
        datetime(2024, 11, 1, tzinfo=UTC),
        datetime(2024, 11, 2, 23, tzinfo=UTC),
    )
    assert series.kind is SeriesKind.ARCHIVE
    assert "rp5.ru" in series.source and "27612" in series.source
    # Сводка отчёта — имя и условия без станции (ICE-91): станция у каждого водоёма
    # своя (FR-03), и в общей подписи источника она повторялась бы на каждом водоёме.
    assert series.source_short == provider.source_short
    assert series.source_short.startswith("rp5.ru")
    assert "27612" not in series.source_short
    assert series.first_utc == datetime(2024, 11, 1, 6, 0, tzinfo=UTC)
    assert series.last_utc == datetime(2024, 11, 2, 18, 0, tzinfo=UTC)
    assert series.hours == 6
    assert series.span_hours == 37
    assert series.missing_hours == 31
    assert not series.coverage_ok(0.9)
    assert all(point.temp_c is not None for point in series.points)
    assert _posts(session) == [{"ArchDate": "03.11.2024", "pe": "7"}]


def test_request_goes_to_station_page() -> None:
    """Период уходит на страницу станции: до неё номер ВМО доводится перенаправлением.

    ``archive.php?wmo_id=…`` rp5 отвечает 301 (проверено 2026-11-11), а при перенаправлении
    тело POST теряется — поэтому сначала находится адрес страницы станции, и уже на него
    отправляются ``ArchDate`` и ``pe`` (ICE-68: без этого периода сервер не видит и отдаёт
    всегда одни и те же последние сутки).
    """
    provider, session = _provider()
    provider.fetch_archive(
        ProviderPoint(station_code="27612"),
        datetime(2024, 11, 1, tzinfo=UTC),
        datetime(2024, 11, 1, 12, tzinfo=UTC),
    )
    find, post = session.calls
    assert (find["method"], find["url"], find["params"], find["data"]) == (
        "GET",
        ARCHIVE_URL,
        None,
        None,
    )
    assert (post["method"], post["url"], post["params"]) == ("POST", STATION_PAGE_URL, None)
    for call in (find, post):
        headers = call["headers"]
        if not isinstance(headers, Mapping):
            raise AssertionError(f"ожидались заголовки запроса, получено {headers!r}")
        assert "User-Agent" in headers
        assert headers["Referer"] == call["url"]


def test_station_page_is_found_once() -> None:
    """Адрес страницы станции запоминается: длинная история не повторяет перенаправление."""
    provider, session = _provider()
    provider.fetch_archive(
        ProviderPoint(station_code="27612"),
        datetime(2024, 10, 2, tzinfo=UTC),
        datetime(2024, 11, 30, tzinfo=UTC),
    )
    assert [call["method"] for call in session.calls] == ["GET", "POST", "POST"]


@pytest.mark.parametrize(
    ("t_from", "t_to", "expected"),
    [
        (date(2024, 11, 1), date(2024, 11, 1), ((date(2024, 11, 1), 1),)),
        (date(2024, 11, 1), date(2024, 11, 3), ((date(2024, 11, 3), 7),)),
        (
            date(2024, 10, 1),
            date(2024, 11, 14),
            ((date(2024, 10, 15), 30), (date(2024, 11, 14), 30)),
        ),
        (
            date(2024, 9, 1),
            date(2024, 10, 30),
            ((date(2024, 9, 30), 30), (date(2024, 10, 30), 30)),
        ),
    ],
)
def test_period_is_split_into_form_requests(
    t_from: date, t_to: date, expected: tuple[tuple[date, int], ...]
) -> None:
    """Форма принимает 1, 7 или 30 суток: длинная история делится на несколько запросов."""
    assert plan_requests(t_from, t_to) == expected


def test_long_history_asks_for_several_periods() -> None:
    """История длиннее 30 суток: несколько запросов, порядок — от прошлого к настоящему."""
    provider, session = _provider()
    provider.fetch_archive(
        ProviderPoint(station_code="27612"),
        datetime(2024, 10, 2, tzinfo=UTC),
        datetime(2024, 11, 30, tzinfo=UTC),
    )
    assert [payload["ArchDate"] for payload in _posts(session)] == [
        "31.10.2024",
        "30.11.2024",
    ]
    assert {payload["pe"] for payload in _posts(session)} == {"30"}


def test_reversed_range_is_rejected() -> None:
    """Конец раньше начала — ошибка, а не пустой ряд."""
    provider, _ = _provider()
    with pytest.raises(SeriesError, match="раньше начала"):
        provider.fetch_archive(
            ProviderPoint(station_code="27612"),
            datetime(2024, 11, 2, tzinfo=UTC),
            datetime(2024, 11, 1, tzinfo=UTC),
        )
    with pytest.raises(SeriesError, match="раньше начала"):
        plan_requests(date(2024, 11, 2), date(2024, 11, 1))


def test_station_code_is_required() -> None:
    """Без номера станции архив rp5 запросить нечем (FR-03)."""
    provider = Rp5Provider(
        id="rp5", timezone=MSK, fetcher=Fetcher(session=_FakeSession(_fixture()))
    )
    with pytest.raises(SeriesError, match="станции ВМО"):
        provider.fetch_archive(
            ProviderPoint(settlement="Москва"),
            datetime(2024, 11, 1, tzinfo=UTC),
            datetime(2024, 11, 2, tzinfo=UTC),
        )


# --- прогноз: подписи источника -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [("+ 3", 3.0), ("+3", 3.0), ("\u22124", -4.0), ("-11", -11.0), ("0", 0.0), ("", None)],
)
def test_forecast_temperature_is_celsius(text: str, expected: float | None) -> None:
    """Температура часа — °C: знак rp5 печатает отдельно от цифры, ноль — без знака."""
    assert parse_forecast_temperature(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("3", 3.0), ("Штиль", 0.0), ("Штиль, безветрие", 0.0), ("", None), ("&nbsp;", None)],
)
def test_forecast_wind_is_metres_per_second(text: str, expected: float | None) -> None:
    """Ветер часа — м/с: «Штиль» — это ноль, пустая ячейка — пропуск (P7)."""
    assert parse_forecast_wind(text) == expected


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        (
            "Облачность без осадков (облака нижнего яруса 82%, среднего яруса 100%, верхнего "
            "яруса, прозрачные для солнечных и лунных лучей, 17%)",
            1.0,
        ),
        ("Пасмурная погода (облака нижнего яруса 74%, среднего яруса 44%)", 0.74),
        ("Пасмурная погода (облака нижнего яруса 30%)", 0.3),
        ("Ясно (облаков нет)", 0.0),
        ("Значительная облачность", None),
        ("", None),
    ],
)
def test_forecast_cloud_is_the_highest_tier(hint: str, expected: float | None) -> None:
    """Облачность — доля 0…1 по наибольшему ярусу подсказки: градацию источник не переводит."""
    assert parse_forecast_cloud(hint) == expected


@pytest.mark.parametrize(
    ("tooltip", "expected"),
    [
        ("Cлабый дождь (0.3 мм воды за 1 час с 22:00 до 23:00)", 0.3),
        ("Слабый снег с дождём (0.3 см снега и 0.2 мм воды за 1 час)", 0.5),
        ("Слабый снег (в среднем 0.1 см снега за 1 час с 00:00 до 03:00)", 0.1),
        ("Явления погоды отсутствуют", 0.0),
        ("Следы осадков", None),
        ("", None),
    ],
)
def test_forecast_precipitation_is_water_millimetres(tooltip: str, expected: float | None) -> None:
    """Осадки часа — кг/м² (≡ мм): снег берётся в водном эквиваленте, без снега — это ноль."""
    value = parse_forecast_precipitation(tooltip)
    if expected is None:
        assert value is None
    else:
        assert value == pytest.approx(expected)


@pytest.mark.parametrize(
    ("tooltip", "expected"),
    [
        ("Слабый снег с дождём (0.3 см снега и 0.2 мм воды за 1 час)", 0.3),
        ("Слабый снег (в среднем 0.1 см снега за 1 час)", 0.1),
        ("Cлабый дождь (0.3 мм воды за 1 час)", 0.0),
        ("Явления погоды отсутствуют", 0.0),
        ("Туман (видимость 500 м)", None),
        ("", None),
    ],
)
def test_forecast_snowfall_is_the_snow_component_only(tooltip: str, expected: float | None) -> None:
    """Масса снега часа — только снежная составляющая подсказки; незнакомая подсказка — пропуск."""
    value = parse_forecast_snowfall(tooltip)
    if expected is None:
        assert value is None
    else:
        assert value == pytest.approx(expected)


def test_forecast_imperial_amounts_are_converted() -> None:
    """Вариант «дюймы» (страница в имперских единицах) приводится к миллиметрам (FR-06)."""
    hint = "Cлабый снег (0.04 дюйма снега за 1 час с 02:00 до 03:00)"
    assert parse_forecast_precipitation(hint) == pytest.approx(0.1016)
    assert parse_forecast_snowfall(hint) == pytest.approx(0.1016)


@pytest.mark.parametrize(
    ("tooltip", "expected"),
    [
        ("Cлабый дождь (0.3 мм воды за 1 час)", PrecipType.RAIN),
        ("Слабый снег с дождём (0.3 см снега и 0.2 мм воды)", PrecipType.MIXED),
        ("Слабый снег (0.1 см снега)", PrecipType.SNOW),
        ("Слабый ледяной дождь (0.3 мм воды за 1 час)", PrecipType.RAIN),
        ("Град (0.5 мм воды за 1 час)", PrecipType.UNKNOWN),
        ("Явления погоды отсутствуют", PrecipType.NONE),
        ("", PrecipType.NONE),
    ],
)
def test_forecast_precip_type_is_read_from_the_tooltip(tooltip: str, expected: PrecipType) -> None:
    """Вид осадков часа: «снег с дождём» — смешанные, град без дождя и снега — неизвестный (P7)."""
    assert parse_forecast_precip_type(tooltip) is expected


def test_forecast_humidity_and_pressure_are_si() -> None:
    """Влажность — доля 0…1, давление — гПа; пустая ячейка — пропуск (FR-06, P7)."""
    assert parse_forecast_humidity("61") == 0.61
    assert parse_forecast_humidity("") is None
    assert parse_forecast_pressure("1004") == 1004.0
    assert parse_forecast_pressure("") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Сегодня, понедельник, 9 февраля", date(2026, 2, 9)),
        ("Вторник, 10 февраля", date(2026, 2, 10)),
        ("30 декабря", date(2026, 12, 30)),
        ("1 января", date(2027, 1, 1)),
        ("Местное время", None),
        ("", None),
    ],
)
def test_forecast_day_takes_the_year_from_today(text: str, expected: date | None) -> None:
    """Год подписи суток берётся из ``today``, прошедшие сутки — следующие (Новый год)."""
    assert parse_forecast_day(text, today=FORECAST_TODAY) == expected


# --- прогноз: таблица и ряд ----------------------------------------------------


def test_forecast_table_is_parsed_hourly() -> None:
    """Сетка прогноза: сроки через час, дальше через 3 часа; сутки берутся по сбросу часов."""
    assert [item.time for item in _forecast()] == list(FORECAST_HOURS)


def test_forecast_values_are_converted_to_si() -> None:
    """Величины — по метрическим вариантам ячеек (не по °F, км/ч и мм рт. ст.), время — местное."""
    first = _forecast()[0]
    assert (first.temp_c, first.wind_ms, first.cloud_fraction) == (3.0, 1.0, 1.0)
    assert (first.precip_kg_m2, first.snowfall_kg_m2) == (0.0, 0.0)
    assert first.precip_type is PrecipType.NONE
    assert (first.humidity_fraction, first.pressure_hpa) == (0.96, 1007.0)


def test_forecast_mixed_precipitation_is_summed() -> None:
    """«Снег с дождём» — смешанные осадки: снег и вода складываются в водном эквиваленте."""
    mixed = _forecast()[2]
    assert mixed.precip_type is PrecipType.MIXED
    assert mixed.precip_kg_m2 == pytest.approx(0.5)
    assert mixed.snowfall_kg_m2 == pytest.approx(0.3)
    assert mixed.wind_ms == 0.0


def test_forecast_hidden_variants_do_not_leak_into_values() -> None:
    """Скрытые дюймы не подменяют величину часа: берётся метрический вариант (FR-06)."""
    snowy = _forecast()[5]
    assert snowy.precip_type is PrecipType.SNOW
    assert snowy.precip_kg_m2 == pytest.approx(0.1016)
    assert snowy.snowfall_kg_m2 == pytest.approx(0.1016)
    assert snowy.wind_ms is None


def test_forecast_missing_values_stay_none() -> None:
    """Пустая ячейка — пропуск, «облаков нет» — 0.0, подсказка без процентов — пропуск (P7)."""
    forecast = _forecast()
    assert (forecast[4].precip_kg_m2, forecast[4].snowfall_kg_m2) == (None, None)
    assert forecast[4].cloud_fraction == 0.0
    assert forecast[6].humidity_fraction is None
    assert forecast[7].pressure_hpa is None
    assert forecast[8].cloud_fraction is None
    assert forecast[11].cloud_fraction is None


def test_forecast_service_rows_are_ignored() -> None:
    """Строки-ловушки («Ощущается как», «порывы») величинами часа не считаются (P7)."""
    forecast = _forecast()
    assert all(item.temp_c != -19.0 for item in forecast)
    assert all(item.wind_ms != 9.0 for item in forecast)


def test_forecast_points_are_utc() -> None:
    """Местное время пункта переводится в UTC, сетка часов пропусками не заполняется (FR-06)."""
    points = forecast_to_points(_forecast())
    assert points[0].time_utc == datetime(2026, 2, 9, 18, 0, tzinfo=UTC)
    assert points[3].time_utc == datetime(2026, 2, 9, 21, 0, tzinfo=UTC)
    assert points[-1].time_utc == datetime(2026, 2, 11, 6, 0, tzinfo=UTC)


# --- прогноз: провайдер --------------------------------------------------------


def test_forecast_starts_at_the_current_hour() -> None:
    """Окно — от текущего часа; подробная таблица кончается на 05:00 местного 10 февраля."""
    provider, session = _forecast_provider(clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK))
    series = provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 24)
    assert series.kind is SeriesKind.FORECAST
    assert "rp5.ru" in series.source and "Москва (ВДНХ)" in series.source
    assert series.first_utc == datetime(2026, 2, 9, 18, 0, tzinfo=UTC)
    assert series.last_utc == datetime(2026, 2, 10, 2, 0, tzinfo=UTC)
    assert series.hours == 9
    assert session.calls[0]["url"] == MOSCOW_PAGE_URL


def test_forecast_keeps_three_hour_steps_apart() -> None:
    """Сетка часов прогноза не растягивается: 3-часовые сроки дают пропуски в окне (P7)."""
    provider, _ = _forecast_provider(clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK))
    series = provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 30)
    assert series.hours == 11
    assert series.span_hours == 31
    assert series.missing_hours == 20
    assert not series.coverage_ok(0.9)


def test_forecast_request_is_a_plain_get() -> None:
    """Запрос — GET страницы пункта: без тела формы, с общим ``User-Agent`` (FR-35)."""
    provider, session = _forecast_provider(clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK))
    provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 6)
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["params"] is None
    assert call["data"] is None
    headers = call["headers"]
    if not isinstance(headers, Mapping):
        raise AssertionError(f"ожидались заголовки запроса, получено {headers!r}")
    assert "User-Agent" in headers


def test_forecast_page_name_wins_over_the_settlement_name() -> None:
    """Адрес берётся из имени страницы, а название пункта остаётся подписью отчёта (FR-37)."""
    provider, session = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK), settlement="Калининград"
    )
    series = provider.fetch_forecast(ProviderPoint(latitude=55.75, longitude=37.62), 6)
    assert session.calls[0]["url"] == MOSCOW_PAGE_URL
    assert "Калининград" in series.source


def test_forecast_page_name_is_built_from_the_settlement() -> None:
    """Без ``options.rp5_page`` имя страницы подставляется из названия пункта как есть."""
    provider, session = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK),
        settlement="Москве (ВДНХ)",
        page=None,
    )
    provider.fetch_forecast(ProviderPoint(latitude=55.75, longitude=37.62), 6)
    assert session.calls[0]["url"] == MOSCOW_PAGE_URL


def test_forecast_settlement_of_the_point_wins() -> None:
    """Название пункта из точки запроса перекрывает запись источника (FR-03)."""
    provider, session = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK), settlement="Калининград", page=None
    )
    provider.fetch_forecast(ProviderPoint(settlement="Москве (ВДНХ)"), 6)
    assert session.calls[0]["url"] == MOSCOW_PAGE_URL


def test_forecast_page_is_taken_by_town_id() -> None:
    """Номер пункта (``options.town_id``) работает без названия: rp5 сам приводит его к пункту."""
    provider, session = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK),
        settlement=None,
        page=None,
        town_id="5483",
    )
    series = provider.fetch_forecast(ProviderPoint(latitude=55.75, longitude=37.62), 6)
    assert session.calls[0]["url"] == "https://rp5.ru/town.php?id=5483"
    assert "5483" in series.source


def test_forecast_town_id_beats_the_page_name() -> None:
    """Номер пункта надёжнее имени страницы: rp5 сам приводит его к названию пункта."""
    provider, session = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK), town_id="5483"
    )
    provider.fetch_forecast(ProviderPoint(latitude=55.75, longitude=37.62), 6)
    assert session.calls[0]["url"] == "https://rp5.ru/town.php?id=5483"


def test_forecast_needs_a_settlement() -> None:
    """Без названия пункта, имени его страницы и номера прогноз запросить нечем (FR-03)."""
    provider, _ = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK), settlement=None, page=None
    )
    with pytest.raises(SeriesError, match="требует пункт"):
        provider.fetch_forecast(ProviderPoint(station_code="27612"), 6)


def test_forecast_hours_must_be_positive() -> None:
    """Окно прогноза меньше часа — ошибка запроса, а не пустой ряд."""
    provider, _ = _forecast_provider(clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK))
    with pytest.raises(SeriesError, match="минимум на час"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 0)


def test_stale_forecast_page_is_reported() -> None:
    """Первые сутки страницы не совпали с текущими — ошибка, а не чужой ряд (P7)."""
    provider, _ = _forecast_provider(clock=datetime(2026, 2, 11, 10, 0, tzinfo=MSK))
    with pytest.raises(ProviderError, match="страница устарела"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 6)


def test_forecast_beyond_the_table_is_no_data() -> None:
    """Окно за пределами таблицы (часов в нём нет) — NoDataError: домысливать нельзя (P7)."""
    provider, _ = _forecast_provider(clock=datetime(2026, 2, 10, 12, 0, tzinfo=MSK))
    with pytest.raises(NoDataError, match="не отдал часов"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 7)


def test_forecast_page_without_table_is_reported() -> None:
    """Нет подробной таблицы (страница станции либо чужое название пункта) — ошибка разметки."""
    provider, _ = _forecast_provider(clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK), body=_fixture())
    with pytest.raises(ProviderError, match="нет таблицы прогноза пункта"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 6)


def test_forecast_coarse_table_alone_is_reported() -> None:
    """Ответ с одной обзорной таблицей (``forecastTable``) не читается: сроки через 6 часов."""
    provider, _ = _forecast_provider(
        clock=datetime(2026, 2, 9, 21, 0, tzinfo=MSK),
        body=_fixture().replace('id="archiveTable"', 'id="forecastTable"', 1),
    )
    with pytest.raises(ProviderError, match="только обзорная таблица"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва (ВДНХ)"), 6)


def test_server_failure_is_reported() -> None:
    """Отказ сервера — ProviderError с числом попыток (FR-35, код возврата 3)."""
    provider = Rp5Provider(
        id="rp5",
        station_code="27612",
        timezone=MSK,
        fetcher=Fetcher(
            session=_FakeSession("нет данных", status=503), retries=2, sleep=lambda _: None
        ),
    )
    with pytest.raises(ProviderError, match="нет ответа за 2 попыток"):
        provider.fetch_archive(
            ProviderPoint(station_code="27612"),
            datetime(2024, 11, 1, tzinfo=UTC),
            datetime(2024, 11, 1, 6, tzinfo=UTC),
        )


# --- сбои источника, реестр и конфигурация -------------------------------------


def test_missing_table_is_reported() -> None:
    """Исчезла таблица архива — понятная ошибка о смене разметки, а не пустой ряд."""
    with pytest.raises(ProviderError, match="нет таблицы архива"):
        parse_archive_table("<html><body>страница без таблицы</body></html>", timezone=MSK)


def test_missing_columns_are_reported() -> None:
    """Пропала нужная колонка — ошибка с перечислением полей, которых не хватает."""
    html = (
        '<table id="archiveTable"><thead><tr><th>T</th><th>N</th></tr></thead>'
        "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
    )
    with pytest.raises(ProviderError, match="нет колонок"):
        parse_archive_table(html, timezone=MSK)


def test_table_without_terms_is_no_data() -> None:
    """Заголовок без сроков — нет данных за период (``NoDataError``), а не пустой ряд."""
    head = "".join(f"<th>{name}</th>" for name in COLUMNS)
    empty = f'<table id="archiveTable"><thead><tr>{head}</tr></thead><tbody></tbody></table>'
    with pytest.raises(NoDataError, match="нет ни одного срока"):
        parse_archive_table(empty, timezone=MSK)


@pytest.mark.parametrize("legacy", [False, True])
def test_broken_rows_are_skipped(legacy: bool) -> None:
    """Строки, не сводящиеся к сетке сроков, пропускаются: домысливать нельзя (P7)."""
    html = _fixture(legacy=legacy).replace(
        "<tbody>", "<tbody><tr><td>служебная строка</td><td>ещё ячейка</td></tr>", 1
    )
    assert len(parse_archive_table(html, timezone=MSK)) == 8


def test_live_layout_row_is_read_by_column_names() -> None:
    """Живая разметка: дата — первая ячейка строки суток, величины — по именам колонок (ICE-68)."""
    observation = parse_archive_table(
        _table("Дождь.", t="7.7 46", n="40 %. 4 / 10 . 3 окты", live=True), timezone=MSK
    )[0]
    assert observation.time == datetime(2024, 11, 1, 21, 0, tzinfo=MSK)
    assert (observation.temp_c, observation.wind_ms) == (7.7, 0.0)
    assert (observation.cloud_fraction, observation.precip_kg_m2) == (0.4, 1.0)
    assert observation.snow_depth_m is None
    assert observation.precip_type is PrecipType.RAIN


def test_extra_cell_without_a_date_is_skipped() -> None:
    """Лишняя ячейка в живой разметке — это дата: строка без неё сроком не считается (P7)."""
    stray = "<tr><td>служебное</td>" + "<td>1</td>" * 29 + "</tr>"
    html = _fixture().replace("<tbody>", f"<tbody>{stray}", 1)
    assert len(parse_archive_table(html, timezone=MSK)) == 8


def test_registry_and_protocol() -> None:
    """Источник зарегистрирован по строке типа и соответствует протоколу (NFR-10)."""
    assert PROVIDER_TYPE in PROVIDER_REGISTRY
    provider = create_provider("rp5", id="vdnh", station_code="27612", timezone="UTC")
    assert isinstance(provider, WeatherProvider)
    assert provider.type == "rp5"
    assert provider.id == "vdnh"
    declared = declared_provider_types()
    assert "rp5" in declared
    assert "open-meteo" in declared  # ещё не реализован, но объявлен схемой (1.6)


@pytest.mark.parametrize(("name", "hours"), [("UTC", 0.0), ("GMT", 0.0), ("utc", 0.0)])
def test_utc_needs_no_iana_database(name: str, hours: float) -> None:
    """``UTC``/``GMT`` работают всегда: база зон IANA для них не нужна."""
    assert resolve_timezone(name).utcoffset(None) == timedelta(hours=hours)


def test_fixed_offset_is_used_without_iana_database() -> None:
    """Без базы зон сдвиг станции задаётся явно; без сдвига — понятная ошибка."""
    zone = resolve_timezone("Не/Такая-Зона", offset_hours=3)
    assert zone.utcoffset(None) == timedelta(hours=3)
    with pytest.raises(ProviderError, match="базы зон IANA"):
        resolve_timezone("Не/Такая-Зона")


def test_provider_is_built_from_config() -> None:
    """Конфигурация собирает источник: станция и подпись источника (FR-03, 1.6)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("senezh"))
    assert isinstance(provider, Rp5Provider)
    assert provider.station_code == "27612"
    assert "27612" in provider.attribution


@pytest.mark.skipif(
    tz_database_available(), reason="есть база зон IANA: пояс берётся из зоны станции"
)
def test_timezone_offset_is_used_without_iana_database() -> None:
    """Без базы зон пояс станции задаётся сдвигом ``options.timezone_offset_hours`` (FR-03)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data["locations"][0]["provider"]["options"] = {"timezone_offset_hours": 3}
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("senezh"))
    assert isinstance(provider, Rp5Provider)
    assert provider.timezone.utcoffset(None) == timedelta(hours=3)


def test_forecast_town_id_comes_from_options() -> None:
    """``options.town_id`` доходит из конфигурации до источника: прогноз и без названия (FR-03)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    # Сдвиг задаётся явно: базы зон IANA (tzdata) в окружении тестов может не быть.
    data["locations"][0]["provider"]["options"] = {"town_id": "5483", "timezone_offset_hours": 3}
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("senezh"))
    assert isinstance(provider, Rp5Provider)
    assert provider.town_id == "5483"


def test_forecast_page_name_comes_from_options() -> None:
    """``options.rp5_page`` доходит из конфигурации до источника: имя страницы пункта (FR-06)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    # Сдвиг задаётся явно: базы зон IANA (tzdata) в окружении тестов может не быть.
    data["locations"][0]["provider"]["options"] = {
        "rp5_page": MOSCOW_PAGE,
        "timezone_offset_hours": 3,
    }
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("senezh"))
    assert isinstance(provider, Rp5Provider)
    assert provider.page == MOSCOW_PAGE


def test_options_cannot_take_record_names() -> None:
    """Служебные имена записи в ``options`` запрещены: иначе неясно, что победило."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data["locations"][0]["provider"]["options"] = {"station_code": "12345"}
    with pytest.raises(ConfigError, match=r"options\.station_code"):
        parse_config(data, source="тест")
