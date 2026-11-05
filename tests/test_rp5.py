"""Проверки источника rp5.ru: таблица станции, СИ + UTC, пропуски (FR-06, FR-07, FR-37).

Фикстура ``fixtures/rp5/synop_table.html`` — синтетическая копия разметки страницы
станции (значения вымышлены: условия rp5.ru запрещают перепубликацию данных, R-2),
поэтому проверяется именно разбор: подписи источника, приведение к СИ, перевод
местного времени станции в UTC и агрегация нескольких сроков одного часа. Сеть в
тестах не используется: HTTP-сессия подменяется, а зона станции задаётся готовым
``tzinfo`` (база зон IANA есть не в каждом окружении: Windows без пакета ``tzdata``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import pytest
import requests
import yaml
from iceradar.config import ConfigError, parse_config
from iceradar.providers import (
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
from iceradar.providers.http import Fetcher
from iceradar.providers.rp5 import (
    PROVIDER_TYPE,
    Rp5Observation,
    Rp5Provider,
    aggregate_hourly,
    combine_precip_types,
    parse_archive_table,
    parse_cloud_fraction,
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
EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config.example.yaml"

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


def _fixture() -> str:
    """Разметка страницы станции из фикстуры (значения вымышлены, структура — с живой)."""
    return FIXTURE.read_text(encoding="utf-8")


def _table(ww: str = "&nbsp;", *, t: str = "1.0 33", n: str = "100 %. 10 / 10") -> str:
    """Мини-таблица rp5 с одним сроком: удобно проверять разбор отдельной подписи."""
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
    head = "".join(f"<th>{cell}</th>" for cell in COLUMNS)
    return (
        '<table id="archiveTable"><thead><tr>'
        f"{head}"
        "</tr></thead><tbody>"
        '<tr><td colspan="13">2024г. 1 ноября, пятница</td></tr>'
        f"<tr>{body}</tr>"
        "</tbody></table>"
    )


def _observations() -> tuple[Rp5Observation, ...]:
    """Наблюдения из фикстуры: время — местное время станции (MSK)."""
    return parse_archive_table(_fixture(), timezone=MSK)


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


def _provider() -> tuple[Rp5Provider, _FakeSession]:
    """Источник с подменённой сетью: второй элемент — записанные запросы."""
    session = _FakeSession(_fixture())
    provider = Rp5Provider(
        id="vdnh",
        station_code="27612",
        timezone=MSK,
        fetcher=Fetcher(session=session, sleep=lambda _: None),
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
    assert series.first_utc == datetime(2024, 11, 1, 6, 0, tzinfo=UTC)
    assert series.last_utc == datetime(2024, 11, 2, 18, 0, tzinfo=UTC)
    assert series.hours == 6
    assert series.span_hours == 37
    assert series.missing_hours == 31
    assert not series.coverage_ok(0.9)
    assert all(point.temp_c is not None for point in series.points)
    assert _payload(session.calls[0]) == {
        "wmo_id": "27612",
        "ArchDate": "03.11.2024",
        "pe": "7",
    }


def test_request_goes_to_station_page() -> None:
    """Запрос — POST на страницу станции: номер ВМО в строке запроса, поля формы — в теле."""
    provider, session = _provider()
    provider.fetch_archive(
        ProviderPoint(station_code="27612"),
        datetime(2024, 11, 1, tzinfo=UTC),
        datetime(2024, 11, 1, 12, tzinfo=UTC),
    )
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://rp5.ru/archive.php?wmo_id=27612&lang=ru"
    assert call["params"] is None
    headers = call["headers"]
    if not isinstance(headers, Mapping):
        raise AssertionError(f"ожидались заголовки запроса, получено {headers!r}")
    assert "User-Agent" in headers
    assert headers["Referer"] == call["url"]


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
    assert [_payload(call)["ArchDate"] for call in session.calls] == [
        "31.10.2024",
        "30.11.2024",
    ]
    assert {_payload(call)["pe"] for call in session.calls} == {"30"}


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


def test_forecast_is_not_implemented() -> None:
    """Прогноз rp5 не реализован: подсказка про взаимозаменяемый источник (FR-03, R-2)."""
    provider, _ = _provider()
    with pytest.raises(ProviderError, match="met-no"):
        provider.fetch_forecast(ProviderPoint(settlement="Москва"), 24)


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


def test_broken_rows_are_skipped() -> None:
    """Строки, не сводящиеся к сетке сроков, пропускаются: домысливать нельзя (P7)."""
    html = _fixture().replace(
        "<tbody>", "<tbody><tr><td>служебная строка</td><td>ещё ячейка</td></tr>", 1
    )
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
    """Конфигурация собирает источник: станция, пояс и свободные ``options`` (FR-03, 1.6)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data["providers"][0]["options"] = {"timezone_offset_hours": 3}
    config = parse_config(data, source="тест")
    provider = config.build_provider(config.provider("moscow_vdnh"))
    assert isinstance(provider, Rp5Provider)
    assert provider.station_code == "27612"
    assert "27612" in provider.attribution
    assert provider.timezone.utcoffset(None) == timedelta(hours=3)


def test_options_cannot_take_record_names() -> None:
    """Служебные имена записи в ``options`` запрещены: иначе неясно, что победило."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data["providers"][0]["options"] = {"station_code": "12345"}
    with pytest.raises(ConfigError, match=r"options\.station_code"):
        parse_config(data, source="тест")
