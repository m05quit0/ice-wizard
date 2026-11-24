"""Проверки источника NOAA ISD: файл станции за год, СИ + UTC, свёртка сроков в час (FR-06, FR-07).

Фикстура ``fixtures/noaa_isd/2024_sample.csv`` — файл станции за год: состав колонок, группы
наблюдений и записи значений повторяют живой файл NCEI, **значения вымышлены** (набор ISD
распространяется свободно, но неамериканские наблюдения в нём подпадают под резолюцию 40 ВМО,
R-8, поэтому чужие строки в репозиторий не попадают). Проверяется именно разбор: единицы и UTC,
выбор самой точной суммы осадков часа, покрытие ярусов облачности, пропуски источника как
``None``, а не ноль (P7), и поведение при отсутствии файла за год (404 — «года ещё нет»).

Сеть в тестах не используется: HTTP-сессия подменяется, поэтому запросы видны, а ответы задаются
по адресу; пояс станции источнику не нужен — время в файлах уже UTC.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
import yaml
from icewizard.config import Config, parse_config
from icewizard.providers import (
    PLANNED_PROVIDER_TYPES,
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
from icewizard.providers.http import Fetcher
from icewizard.providers.noaa_isd import (
    BULK_URL,
    ISD_STATION_OPTION,
    MAX_WINDOW_YEARS,
    PROVIDER_TYPE,
    NoaaIsdProvider,
    aggregate_hourly,
    create_noaa_isd_provider,
    humidity_fraction,
    parse_cloud_fraction,
    parse_csv,
    parse_dew_point,
    parse_layer_coverage,
    parse_precip_type,
    parse_precipitation,
    parse_pressure,
    parse_snow_depth,
    parse_temperature,
    parse_time,
    parse_wind,
    station_id,
    window_years,
)

UTC = timezone.utc
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "noaa_isd"
SAMPLE = FIXTURES / "2024_sample.csv"
EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config.example.yaml"

#: Колонки файла ISD — как в живом CSV: разбор ищет поля по именам, а не по номерам.
COLUMNS: tuple[str, ...] = (
    "STATION",
    "DATE",
    "SOURCE",
    "LATITUDE",
    "LONGITUDE",
    "ELEVATION",
    "NAME",
    "REPORT_TYPE",
    "CALL_SIGN",
    "QUALITY_CONTROL",
    "WND",
    "CIG",
    "VIS",
    "TMP",
    "DEW",
    "SLP",
    "AA1",
    "AJ1",
    "AY1",
    "AY2",
    "AZ1",
    "AZ2",
    "GA1",
    "GA2",
    "GA3",
    "GE1",
    "GF1",
    "IA1",
    "KA1",
    "MA1",
    "MD1",
    "MW1",
    "OC1",
    "OD1",
    "REM",
    "EQD",
)

#: Номер станции ВДНХ и его код ISD: правило источника проверяется тестами (FR-03).
WMO = "27612"
STATION = "27612099999"
#: Номер станции Пулкова: вторая станция нужна, чтобы проверять приоритет точки запроса.
PULKOVO_WMO = "26063"
PULKOVO_STATION = "26063099999"


def _fixture() -> str:
    """Текст фикстуры: тело ответа источника (структура — с живой, значения вымышлены)."""
    return SAMPLE.read_text(encoding="utf-8")


def _row(**cells: str) -> list[str]:
    """Строка файла: незаданные поля пусты, как у сводки без этих групп (P7)."""
    values: dict[str, str] = dict.fromkeys(COLUMNS, "")
    values.update(STATION=STATION, DATE="2024-01-10T00:00:00", NAME="TEST", REM="SYN004BUFR")
    for name, value in cells.items():
        if name not in values:
            raise AssertionError(f"нет колонки {name!r}")
        values[name] = value
    return [values[name] for name in COLUMNS]


def _csv(*rows: Sequence[str]) -> str:
    """Файл станции: шапка и строки в кавычках — так их пишет источник."""
    lines = [",".join(f'"{name}"' for name in COLUMNS)]
    lines.extend(",".join(f'"{cell}"' for cell in row) for row in rows)
    return "\n".join(lines) + "\n"


class _FakeSession:
    """Подмена HTTP-сессии: тело по адресу запроса, незнакомый адрес — 404 (сеть не нужна).

    У источника отсутствие файла за год — обычное состояние («год ещё не выложен»), поэтому
    подмена отвечает 404 на всё, чего нет в словаре тел. ``fail_status`` задаёт единый ответ на
    любой запрос — так проверяются отказы источника, которые ошибкой обращения и должны остаться.
    """

    def __init__(
        self,
        files: Mapping[str, str] | None = None,
        *,
        fail_status: int | None = None,
        reason: str = "Not Found",
    ) -> None:
        self.files = dict(files or {})
        self.fail_status = fail_status
        self.reason = reason
        self.calls: list[str] = []
        self.headers: list[Mapping[str, str]] = []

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
        del params, data, timeout
        self.calls.append(url)
        self.headers.append(dict(headers or {}))
        body = "" if self.fail_status is not None else self.files.get(url, "")
        response = requests.Response()
        response.status_code = (
            self.fail_status
            if self.fail_status is not None
            else (200 if url in self.files else 404)
        )
        response.url = url
        response.reason = "OK" if response.status_code == 200 else self.reason
        response.encoding = "utf-8"
        response._content = body.encode("utf-8")
        response._content_consumed = True
        return response


def _provider(
    *,
    files: Mapping[str, str] | None = None,
    fail_status: int | None = None,
    station_code: str | None = WMO,
    **params: Any,
) -> tuple[NoaaIsdProvider, _FakeSession]:
    """Источник с подменённой сессией: сеть не нужна, адреса запросов видны в ``session.calls``."""
    session = _FakeSession(files, fail_status=fail_status)
    arguments: dict[str, Any] = {
        "id": "moscow_isd",
        "station_code": station_code,
        "fetcher": Fetcher(session=session, pause_s=0.0),
    }
    arguments.update(params)
    return NoaaIsdProvider(**arguments), session


def _year_file(year: int = 2024) -> dict[str, str]:
    """Ответ источника: файл станции ВДНХ за год (тело — фикстура)."""
    return {f"{BULK_URL}/{year}/{STATION}.csv": _fixture()}


def _point(station_code: str | None = None) -> ProviderPoint:
    """Точка запроса: без кода станции источник берёт его из записи (FR-03)."""
    if station_code is None:
        return ProviderPoint(latitude=55.83, longitude=37.62)
    return ProviderPoint(station_code=station_code)


# --- Реестр источников --------------------------------------------------------


def test_provider_is_registered() -> None:
    """Модуль регистрирует себя сам: тип в реестре и в допустимых типах конфига (NFR-10)."""
    assert PROVIDER_TYPE == "noaa-isd"
    assert PROVIDER_TYPE in PROVIDER_REGISTRY
    assert PROVIDER_TYPE in declared_provider_types()
    assert PROVIDER_TYPE not in PLANNED_PROVIDER_TYPES
    provider = create_provider(PROVIDER_TYPE, id="isd", station_code=WMO)
    assert isinstance(provider, WeatherProvider)
    assert isinstance(provider, NoaaIsdProvider)
    assert provider.type == PROVIDER_TYPE


def test_provider_factory_requires_id() -> None:
    """Запись без ``id`` источником не становится: имя нужно атрибуции и логу (FR-03)."""
    with pytest.raises(ProviderError, match="id"):
        create_provider(PROVIDER_TYPE, station_code=WMO)


def test_factory_takes_station_from_options() -> None:
    """``options.station_id`` задаёт код станции целиком, минуя вывод из номера ВМО (FR-03)."""
    provider = create_noaa_isd_provider(
        id="isd", station_code=WMO, **{ISD_STATION_OPTION: PULKOVO_STATION}
    )
    assert provider.station == PULKOVO_STATION
    assert provider.station_code == WMO


def test_provider_without_station_code_has_no_station() -> None:
    """Без ``station_code`` источник собирается: код станции может прийти из точки запроса."""
    provider = create_provider(PROVIDER_TYPE, id="isd")
    assert isinstance(provider, NoaaIsdProvider)
    assert provider.station is None


def test_bad_station_code_fails_at_build_time() -> None:
    """Нецифровой номер станции — ошибка настройки сразу, а не «пустой архив» (FR-35)."""
    with pytest.raises(SeriesError, match="не число"):
        create_provider(PROVIDER_TYPE, id="isd", station_code="ВДНХ")


# --- Код станции --------------------------------------------------------------


def test_station_id_from_wmo_number() -> None:
    """Номер ВМО превращается в код станции ISD: пять цифр, служебный ноль, ``99999`` (FR-03)."""
    assert station_id(WMO) == STATION
    assert station_id("22113") == "22113099999"


def test_station_id_pads_short_numbers() -> None:
    """Короткий номер дополняется ведущими нулями — так выглядят 4-значные номера у источника."""
    assert station_id("2907") == "02907099999"


def test_station_id_accepts_usaf_and_full_code() -> None:
    """Готовый код принимается: 6 знаков — USAF без WBAN, 11 — станция целиком."""
    assert station_id("276120") == STATION
    assert station_id(STATION) == STATION


def test_station_id_rejects_non_digits() -> None:
    """Буквы в номере станции — ошибка настройки с объяснением, а не пустой архив (FR-35)."""
    with pytest.raises(SeriesError, match="не число"):
        station_id("27612a")


def test_station_id_rejects_too_long_code() -> None:
    """Код непонятной длины отклоняется: 11 знаков — это станция, до 5 — номер ВМО."""
    with pytest.raises(SeriesError, match="USAF"):
        station_id("276120999")


# --- Время срока --------------------------------------------------------------


def test_parse_time_is_utc_without_zone() -> None:
    """Время файла записано без зоны и оно уже UTC — так его и принимаем (FR-06)."""
    assert parse_time("2024-01-10T03:00:00") == datetime(2024, 1, 10, 3, tzinfo=UTC)


def test_parse_time_converts_offset() -> None:
    """Если у времени всё-таки есть смещение, момент приводится к UTC (FR-06)."""
    assert parse_time("2024-01-10T06:00:00+03:00") == datetime(2024, 1, 10, 3, tzinfo=UTC)


def test_parse_time_reports_broken_stamp() -> None:
    """Непонятная дата — ошибка источника: молча пропустить срок нельзя (FR-35)."""
    with pytest.raises(ProviderError, match="не разбирается"):
        parse_time("10.01.2024 03:00")


# --- Величины: температура, точка росы, давление, ветер ------------------------


def test_parse_temperature_is_tenths_of_degree() -> None:
    """``TMP`` — десятые доли °C, знак приходит в самом поле (FR-06)."""
    assert parse_temperature("-0037,1") == -3.7
    assert parse_temperature("+0045,1") == 4.5


@pytest.mark.parametrize("text", ["", "+9999,9", "-9999,9", "99999,9"])
def test_parse_temperature_missing_is_none(text: str) -> None:
    """Лестница девяток (в том числе со знаком) — пропуск, а не 999.9 °C (P7)."""
    assert parse_temperature(text) is None


def test_parse_temperature_reports_not_a_number() -> None:
    """Если поле перестало быть числом, источник сообщает об этом, а не молчит (FR-35)."""
    with pytest.raises(ProviderError, match="TMP"):
        parse_temperature("нет данных")


def test_parse_dew_point_is_tenths_of_degree() -> None:
    """``DEW`` — тоже десятые доли °C: точка росы нужна для влажности."""
    assert parse_dew_point("-0069,1") == -6.9


def test_parse_pressure_is_tenths_of_hpa() -> None:
    """``SLP`` — давление на уровне моря в десятых долях гПа."""
    assert parse_pressure("10083,1") == 1008.3
    assert parse_pressure("99999,9") is None


def test_parse_wind_is_tenths_of_ms() -> None:
    """``WND`` — направление, качество, тип, скорость, качество; скорость в десятых долях м/с."""
    assert parse_wind("350,1,N,0040,1") == 4.0
    assert parse_wind("090,1,N,0110,1") == 11.0


def test_parse_wind_calm_is_zero_and_missing_is_none() -> None:
    """Штиль источника — это ноль м/с, а ``9999`` — пропуск (P7)."""
    assert parse_wind("000,1,N,0000,1") == 0.0
    assert parse_wind("999,9,N,9999,9") is None
    assert parse_wind("") is None


# --- Осадки и высота снега ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12,0020,9,1", (2.0, 12)),  # 2 мм за 12 часов — тот же случай, что в живом файле
        ("6,0001,2,1", (0.1, 6)),
        ("1,0008,3,1", (0.8, 1)),
        ("99,0090,3,1", (9.0, None)),  # период не указан — сумма есть, длина нет
        ("99,9999,9,9", (None, None)),
        ("", (None, None)),
    ],
)
def test_parse_precipitation_is_interval_sum(
    text: str, expected: tuple[float | None, int | None]
) -> None:
    """``AA1`` — сумма в десятых долях мм и период: сумма берётся как есть (FR-07, P7)."""
    assert parse_precipitation(text) == expected


def test_parse_precipitation_reports_not_a_number() -> None:
    """Нечисловая сумма — ошибка источника: молча потерять осадки нельзя (FR-35)."""
    with pytest.raises(ProviderError, match="AA1"):
        parse_precipitation("много,немного,9,1")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0014,9,1,999999,9,9", 0.14),  # 14 см — группа 43014 исходной сводки
        ("0021,3,1,999999,9,9", 0.21),
        ("0005,3,1,000500,9,9", 0.05),
        ("0000,3,1,000010,9,9", 0.0),
        ("", None),
        ("9999,9,1,999999,9,9", None),
    ],
)
def test_parse_snow_depth_is_centimetres(text: str, expected: float | None) -> None:
    """``AJ1`` — высота снега в сантиметрах: в ряд идёт метры, пропуск остаётся ``None`` (P7)."""
    assert parse_snow_depth(text) == expected


# --- Облачность ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("06,1,+00540,1,06,1", 0.75),  # шесть октантов из восьми
        ("08,1,+00210,1,07,1", 1.0),
        ("00,1,+99999,9,03,1", 0.0),
        ("09,1,+00122,1,99,9", 1.0),  # «небо закрыто»: в живом файле так помечены сводки с VV
        ("99,9,+99999,9,00,1", None),
        ("", None),
    ],
)
def test_parse_layer_coverage(text: str, expected: float | None) -> None:
    """Покрытие яруса — октанты, доля неба: ``9`` это «небо закрыто», а ``99`` — пропуск (FR-06)."""
    assert parse_layer_coverage(text) == expected


def test_parse_cloud_fraction_sums_layers() -> None:
    """Общей облачности у источника нет: доля складывается из ярусов (FR-06)."""
    assert parse_cloud_fraction("04,1,+00213,1,99,9") == 0.5
    assert parse_cloud_fraction("06,1,+00540,1,06,1") == 0.75
    assert parse_cloud_fraction("09,1,+00122,1,99,9") == 1.0


def test_parse_cloud_fraction_caps_at_full_sky() -> None:
    """Ярусы перекрываются: сплошная облачность (4 + 8 + 8 октантов) остаётся единицей."""
    assert (
        parse_cloud_fraction("04,1,+00213,1,99,9", "08,1,+00900,1,99,9", "08,1,+03000,1,03,1")
        == 1.0
    )


def test_parse_cloud_fraction_without_layers_is_none() -> None:
    """Без ярусов облачность — пропуск, а не «ясно»: сводка о них просто молчит (P7)."""
    assert parse_cloud_fraction("", "", "") is None
    assert parse_cloud_fraction("99,9,+99999,9,00,1") is None


def test_parse_cloud_fraction_skips_missing_layer() -> None:
    """Пропущенный ярус не мешает остальным: считается то, что источник назвал."""
    assert parse_cloud_fraction("06,1,+00540,1,06,1", "99,9,+99999,9,00,1") == 0.75


# --- Вид осадков ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("71,1", PrecipType.SNOW),  # непрерывный снег (в живом файле — группа 77172)
        ("70,1", PrecipType.SNOW),
        ("85,1", PrecipType.SNOW),  # ливневой снег (-SHSN)
        ("61,1", PrecipType.RAIN),
        ("51,1", PrecipType.RAIN),  # морось (-DZ)
        ("66,1", PrecipType.RAIN),  # переохлаждённый дождь
        ("80,1", PrecipType.RAIN),  # ливневой дождь (-SHRA)
        ("68,1", PrecipType.MIXED),
        ("83,1", PrecipType.MIXED),  # ливень дождя со снегом (-SHRASN)
        ("36,1", PrecipType.NONE),  # низовая метель (DRSN): осадков в срок нет
        ("02,1", PrecipType.NONE),
        ("89,1", PrecipType.UNKNOWN),  # град: вид не назван (P7)
        ("96,1", PrecipType.UNKNOWN),
        ("99,1", PrecipType.UNKNOWN),  # код ``99`` — гроза с градом, а не пропуск
        ("999,9", PrecipType.NONE),  # лестница девяток длиннее кода — пропуск
        ("", PrecipType.NONE),
    ],
)
def test_parse_precip_type_by_weather_code(text: str, expected: PrecipType) -> None:
    """Вид осадков — по коду ``ww`` таблицы 4677: гадать там, где вид не назван, нельзя (FR-07)."""
    assert parse_precip_type(text) is expected


def test_parse_precip_type_reports_not_a_number() -> None:
    """Нечисловой код погоды — ошибка источника, а не «осадков нет» (FR-35)."""
    with pytest.raises(ProviderError, match="MW1"):
        parse_precip_type("снег,1")


# --- Влажность по точке росы ---------------------------------------------------


def test_humidity_fraction_from_dew_point() -> None:
    """Влажность считается по точке росы (формула Магнуса) — это производная величина (FR-07)."""
    assert humidity_fraction(0.0, -6.9) == pytest.approx(0.598, abs=0.01)
    assert humidity_fraction(-0.5, -0.5) == 1.0
    assert humidity_fraction(-3.7, -6.9) == pytest.approx(0.785, abs=0.01)


def test_humidity_fraction_clamps_and_skips() -> None:
    """Точка росы выше температуры после округления даёт 1.0, а пропуски — ``None`` (P7)."""
    assert humidity_fraction(1.0, 5.0) == 1.0
    assert humidity_fraction(1.0, None) is None
    assert humidity_fraction(None, -5.0) is None


# --- Разбор файла станции -----------------------------------------------------


def test_parse_fixture_file() -> None:
    """Фикстура разбирается целиком: десять сроков с величинами в СИ и временем в UTC (FR-06)."""
    observations = parse_csv(_fixture())
    assert len(observations) == 10
    first = observations[0]
    assert first.time == datetime(2024, 1, 10, 0, tzinfo=UTC)
    assert first.temp_c == -3.7
    assert first.wind_ms == 4.0
    assert first.pressure_hpa == 1008.3
    assert first.cloud_fraction == 0.75
    assert first.precip_kg_m2 == 2.0
    assert first.precip_period_h == 12
    assert first.precip_type is PrecipType.SNOW
    assert first.snow_depth_m == 0.14
    assert first.humidity_fraction == pytest.approx(0.785, abs=0.01)


def test_parse_csv_reads_missing_codes_as_none() -> None:
    """Лестница девяток это пропуск, а не 999.9 °C и не 99999 гПа: срок остаётся без величин."""
    observation = parse_csv(_fixture())[5]
    assert observation.time == datetime(2024, 1, 10, 9, tzinfo=UTC)
    assert observation.temp_c is None
    assert observation.humidity_fraction is None
    assert observation.pressure_hpa is None
    assert observation.wind_ms is None
    assert observation.cloud_fraction is None
    assert observation.precip_kg_m2 is None
    assert observation.snow_depth_m is None


def test_parse_csv_requires_columns() -> None:
    """Пропала колонка — ошибка источника: состав полей изменился (FR-35)."""
    header = ",".join(f'"{name}"' for name in COLUMNS if name != "TMP")
    with pytest.raises(ProviderError, match="нет колонок TMP"):
        parse_csv(header + "\n")


def test_parse_csv_without_rows_is_nodata() -> None:
    """Файл без наблюдений — «данных нет», а не пустой ряд без объяснения (FR-35)."""
    with pytest.raises(NoDataError, match="нет ни одного срока"):
        parse_csv(_csv())
    with pytest.raises(NoDataError, match="нет ни одного срока"):
        parse_csv("")


def test_parse_csv_skips_rows_without_date() -> None:
    """Пустые строки и строки без времени — хвост файла, а не наблюдение: они пропускаются."""
    text = _csv(_row(DATE="2024-01-10T03:00:00", TMP="-0037,1"), _row(DATE="")) + "\n"
    observations = parse_csv(text)
    assert len(observations) == 1
    assert observations[0].time == datetime(2024, 1, 10, 3, tzinfo=UTC)


def test_parse_csv_tolerates_short_row() -> None:
    """Обрезанная строка даёт срок без величин: время есть, остальное — пропуск (P7)."""
    header = ",".join(f'"{name}"' for name in COLUMNS)
    observations = parse_csv(header + '\n"27612099999","2024-01-10T03:00:00"\n')
    assert observations[0].time == datetime(2024, 1, 10, 3, tzinfo=UTC)
    assert observations[0].temp_c is None


# --- Свёртка сроков в час ------------------------------------------------------


def _points() -> Sequence[Any]:
    """Часовой ряд из фикстуры: так проверяются свёртка и отбор по окну запроса."""
    return aggregate_hourly(parse_csv(_fixture()))


def test_aggregate_keeps_every_hour_of_the_fixture() -> None:
    """Сетка ряда — часы наблюдений: пропущенные часы остаются разрывом, а не переносом (P7)."""
    assert [point.time_utc for point in _points()] == [
        datetime(2024, 1, 10, hour, tzinfo=UTC) for hour in (0, 3, 6, 7, 9, 12, 15)
    ] + [
        datetime(2024, 1, 11, 3, tzinfo=UTC),
        datetime(2024, 1, 12, 6, tzinfo=UTC),
    ]


def test_aggregate_snow_hour_keeps_snowfall() -> None:
    """Снег: масса снега равна воде осадков часа, высота покрова — с последнего срока (FR-07)."""
    first = _points()[0]
    assert first.temp_c == -3.7
    assert first.precip_kg_m2 == 2.0
    assert first.precip_type is PrecipType.SNOW
    assert first.snowfall_kg_m2 == 2.0
    assert first.snow_depth_m == 0.14
    assert first.cloud_fraction == 0.75
    assert first.pressure_hpa == 1008.3


def test_aggregate_picks_most_precise_precipitation() -> None:
    """В часе 06:00 есть сумма за 12 часов и сумма за час: в ряд идёт точная, а не их сумма."""
    hour = _points()[2]
    assert hour.time_utc == datetime(2024, 1, 10, 6, tzinfo=UTC)
    assert hour.precip_kg_m2 == 0.8
    assert hour.temp_c == pytest.approx(-0.4)  # среднее двух сроков часа
    assert hour.wind_ms == pytest.approx(4.5)
    assert hour.cloud_fraction == 1.0  # «небо закрыто» у SYNOP и 8 октантов у METAR
    assert hour.snow_depth_m == 0.21  # последний срок часа
    assert hour.pressure_hpa == pytest.approx(1001.35)


def test_aggregate_mixed_precipitation_has_no_snowfall() -> None:
    """Дождь и снег в одном часе — смешанные осадки: доля снега не указана, её не домысливают."""
    hour = _points()[2]
    assert hour.precip_type is PrecipType.MIXED
    assert hour.snowfall_kg_m2 is None


def test_aggregate_unnamed_kind_becomes_unknown() -> None:
    """Код «осадков в срок нет» при ненулевой сумме: вид не назван — час получает «неизвестно»."""
    hour = _points()[1]
    assert hour.precip_kg_m2 == 0.1
    assert hour.precip_type is PrecipType.UNKNOWN
    assert hour.snowfall_kg_m2 is None


def test_aggregate_calm_wind_is_zero() -> None:
    """Штиль источника доходит до ряда нулём м/с, а не пропуском (FR-06)."""
    assert _points()[3].wind_ms == 0.0


def test_aggregate_caps_cloud_layers() -> None:
    """Три яруса с суммой больше восьми октантов дают сплошную облачность, а не 2.5 (FR-06)."""
    assert _points()[3].cloud_fraction == 1.0


def test_aggregate_hour_without_values_keeps_time_only() -> None:
    """Срок без величин остаётся в ряду без температуры: шаг модели будет пропущен (P7)."""
    hour = _points()[4]
    assert not hour.has_temp
    assert hour.wind_ms is None
    assert hour.precip_type is PrecipType.NONE


def test_aggregate_unknown_period_keeps_sum() -> None:
    """Сумма с непонятным периодом всё равно идёт в ряд — потерять осадки нельзя (P7)."""
    hour = _points()[5]
    assert hour.precip_kg_m2 == 9.0
    assert hour.precip_type is PrecipType.RAIN
    assert hour.snowfall_kg_m2 is None  # дождь: масса снега не подставляется


def test_aggregate_snow_without_amount_has_no_mass() -> None:
    """Вид «снег» без суммы: масса снега не выдумывается из ничего (P7)."""
    hour = _points()[7]
    assert hour.precip_type is PrecipType.SNOW
    assert hour.precip_kg_m2 is None
    assert hour.snowfall_kg_m2 is None
    assert hour.snow_depth_m == 0.26
    assert hour.cloud_fraction is None  # у SYNOP нет ярусов: пропуск, а не «ясно»


def test_aggregate_empty_input() -> None:
    """Без наблюдений ряд пуст: часов не выдумывается (P7)."""
    assert aggregate_hourly(()) == ()


# --- Выбор точной суммы внутри часа -------------------------------------------


def _two_rows(first: dict[str, str], second: dict[str, str]) -> Sequence[Any]:
    """Два срока одного часа: свёртка выбирает из них сумму осадков по правилу точности."""
    return aggregate_hourly(parse_csv(_csv(_row(**first), _row(**second))))


def test_shorter_period_wins_regardless_of_order() -> None:
    """Периоды сумм перекрываются: короткий (час) точнее длинного (12 часов) в любом порядке."""
    metar = {"DATE": "2024-01-10T06:30:00", "AA1": "1,0008,3,1", "MW1": "61,1"}
    synop = {"DATE": "2024-01-10T06:00:00", "AA1": "12,0030,3,1", "MW1": "61,1"}
    assert _two_rows(synop, metar)[0].precip_kg_m2 == 0.8
    assert _two_rows(metar, synop)[0].precip_kg_m2 == 0.8


def test_known_period_wins_over_unknown() -> None:
    """Срок с известным периодом точнее срока с периодом «не указан» (``99``)."""
    unknown = {"DATE": "2024-01-10T03:30:00", "AA1": "99,0090,3,1"}
    known = {"DATE": "2024-01-10T03:00:00", "AA1": "6,0012,3,1"}
    assert _two_rows(unknown, known)[0].precip_kg_m2 == 1.2


def test_later_row_wins_at_equal_precision() -> None:
    """При равных периодах берётся поздний срок: он описывает последний интервал часа."""
    early = {"DATE": "2024-01-10T03:00:00", "AA1": "99,0010,3,1"}
    late = {"DATE": "2024-01-10T03:45:00", "AA1": "99,0020,3,1"}
    assert _two_rows(early, late)[0].precip_kg_m2 == 2.0
    assert _two_rows(late, early)[0].precip_kg_m2 == 2.0


def test_rain_beside_quiet_row_stays_rain() -> None:
    """Вид часа складывается из сроков: дождь рядом со «сведений нет» остаётся дождём."""
    raining = {"DATE": "2024-01-10T03:00:00", "MW1": "61,1", "AA1": "1,0010,3,1"}
    quiet = {"DATE": "2024-01-10T03:30:00", "MW1": "02,1"}
    hour = _two_rows(raining, quiet)[0]
    assert hour.precip_type is PrecipType.RAIN
    assert hour.snowfall_kg_m2 is None


def test_rain_and_snow_in_one_hour_become_mixed() -> None:
    """Дождь и снег в одном часе — смешанные осадки: масса снега не выдумывается (FR-07, P7)."""
    rain = {"DATE": "2024-01-10T03:00:00", "MW1": "61,1", "AA1": "1,0010,3,1"}
    snow = {"DATE": "2024-01-10T03:30:00", "MW1": "71,1", "AA1": "1,0010,3,1"}
    hour = _two_rows(rain, snow)[0]
    assert hour.precip_type is PrecipType.MIXED
    assert hour.snowfall_kg_m2 is None


# --- Окно запроса: годы и часы -------------------------------------------------


def test_window_years_covers_whole_window() -> None:
    """Годы окна: у источника файл на каждый год, поэтому окно режется по годам."""
    assert window_years(datetime(2023, 12, 31, tzinfo=UTC), datetime(2024, 1, 2, tzinfo=UTC)) == (
        2023,
        2024,
    )
    start = datetime(2015, 1, 1, tzinfo=UTC)
    assert len(window_years(start, datetime(2024, 1, 1, tzinfo=UTC))) == 10


def _window(days: int = 1, *, start: datetime | None = None) -> tuple[datetime, datetime]:
    """Интервал запроса архива: по умолчанию сутки от 10 января 2024 года."""
    begin = start or datetime(2024, 1, 10, tzinfo=UTC)
    return begin, begin + timedelta(days=days)


def test_fetch_archive_reads_year_file() -> None:
    """Архив — файл станции за год: ряд в СИ, UTC, с атрибуцией источника (FR-06, FR-37)."""
    provider, session = _provider(files=_year_file())
    start, end = _window()
    series = provider.fetch_archive(_point(), start, end)
    assert series.kind is SeriesKind.ARCHIVE
    assert series.hours == 7  # часы 00, 03, 06, 07, 09, 12 и 15
    assert series.first_utc == start
    assert series.last_utc == datetime(2024, 1, 10, 15, tzinfo=UTC)
    assert session.calls == [f"{BULK_URL}/2024/{STATION}.csv"]
    assert "NOAA ISD" in series.source
    assert STATION in series.source
    # Сводка отчёта — без станции (ICE-91): её выбирает вызов, и у каждого водоёма она
    # своя (FR-03) — в общей подписи станция повторялась бы на каждом водоёме.
    assert series.source_short == provider.source_short
    assert "NOAA ISD" in series.source_short
    assert STATION not in series.source_short


def test_fetch_archive_keeps_gaps() -> None:
    """Часы без наблюдений остаются разрывом: ряд не заполняется переносом значений (P7)."""
    provider, _ = _provider(files=_year_file())
    start, end = _window()
    series = provider.fetch_archive(_point(), start, end)
    assert series.span_hours == 16
    assert series.missing_hours == 9
    assert series.no_temp_hours == 1  # срок 09:00 без величин


def test_fetch_archive_filters_rows_outside_window() -> None:
    """Строки вне окна отбрасываются: файл года читается целиком, а ряд — только по окну."""
    provider, _ = _provider(files=_year_file())
    start = datetime(2024, 1, 11, tzinfo=UTC)
    series = provider.fetch_archive(_point(), start, start + timedelta(days=2))
    assert series.hours == 2  # 11 января 03:00 и 12 января 06:00
    assert series.first_utc == datetime(2024, 1, 11, 3, tzinfo=UTC)


def test_fetch_archive_skips_missing_years() -> None:
    """Файла за год нет — это «года ещё не выложили»: берутся те годы, что есть (FR-35)."""
    provider, session = _provider(files=_year_file(2024))
    start = datetime(2023, 12, 31, 21, tzinfo=UTC)
    series = provider.fetch_archive(_point(), start, datetime(2024, 1, 10, 15, tzinfo=UTC))
    assert session.calls == [
        f"{BULK_URL}/2023/{STATION}.csv",
        f"{BULK_URL}/2024/{STATION}.csv",
    ]
    assert series.hours == 7


def test_fetch_archive_without_any_file_reports_station() -> None:
    """Нет файлов ни за один год окна — ошибка обращения с подсказкой про код станции (FR-35)."""
    provider, _ = _provider()
    start, end = _window()
    with pytest.raises(ProviderError, match="options.station_id"):
        provider.fetch_archive(_point(), start, end)


def test_fetch_archive_without_rows_in_window_is_nodata() -> None:
    """Файлы есть, а сроков в окне нет — «данных нет»: молча отдать пустой ряд нельзя (FR-35)."""
    provider, _ = _provider(files=_year_file(2015))  # файл года есть, но строки в нём — 2024
    start = datetime(2015, 1, 10, tzinfo=UTC)
    with pytest.raises(NoDataError, match="сроков в окне"):
        provider.fetch_archive(_point(), start, start + timedelta(days=1))


def test_fetch_archive_reports_source_failure() -> None:
    """Отказ источника (5xx) остаётся ошибкой обращения: повторы клиента его не скрывают (FR-35)."""
    provider, session = _provider(fail_status=503)
    start, end = _window()
    with pytest.raises(ProviderError, match="HTTP 503"):
        provider.fetch_archive(_point(), start, end)
    assert len(session.calls) == 3  # повторы клиента


def test_fetch_archive_sends_client_user_agent() -> None:
    """Обращение к источнику идёт с общим ``User-Agent`` клиента, а не «пустым» (FR-35)."""
    provider, session = _provider(files=_year_file())
    start, end = _window()
    provider.fetch_archive(_point(), start, end)
    assert session.headers[0]["User-Agent"].startswith("ice-wizard/")


def test_fetch_archive_takes_station_from_point() -> None:
    """Код станции из точки запроса важнее записи источника: одна запись на несколько станций."""
    provider, session = _provider(files={f"{BULK_URL}/2024/{PULKOVO_STATION}.csv": _fixture()})
    start, end = _window()
    series = provider.fetch_archive(_point(PULKOVO_WMO), start, end)
    assert session.calls == [f"{BULK_URL}/2024/{PULKOVO_STATION}.csv"]
    assert PULKOVO_STATION in series.source


def test_fetch_archive_point_station_wins_over_options() -> None:
    """``options.station_id`` — запасной код станции: точка запроса перекрывает и его (FR-03)."""
    provider, session = _provider(files=_year_file(), station=PULKOVO_STATION)
    start, end = _window()
    provider.fetch_archive(_point(WMO), start, end)
    assert session.calls == [f"{BULK_URL}/2024/{STATION}.csv"]


def test_fetch_archive_uses_options_station_without_point_code() -> None:
    """Точка без кода станции: источник берёт код из ``options.station_id`` (FR-03)."""
    provider, session = _provider(
        files={f"{BULK_URL}/2024/{PULKOVO_STATION}.csv": _fixture()},
        station=PULKOVO_STATION,
    )
    start, end = _window()
    provider.fetch_archive(_point(), start, end)
    assert session.calls == [f"{BULK_URL}/2024/{PULKOVO_STATION}.csv"]


def test_fetch_archive_requires_station() -> None:
    """Без кода станции архиву нечего запрашивать: ошибка с подсказкой, а не пустой ряд (FR-03)."""
    provider, _ = _provider(station_code=None, files=_year_file())
    start, end = _window()
    with pytest.raises(SeriesError, match="station_code"):
        provider.fetch_archive(_point(), start, end)


def test_fetch_archive_rejects_bad_point_code() -> None:
    """Нецифровой код станции в точке запроса — та же ошибка настройки (FR-35)."""
    provider, _ = _provider(files=_year_file())
    start, end = _window()
    with pytest.raises(SeriesError, match="не число"):
        provider.fetch_archive(_point("ВДНХ"), start, end)


def test_fetch_archive_rejects_reversed_window() -> None:
    """Конец интервала раньше начала — ошибка вызова, а не пустой ряд (FR-06)."""
    provider, _ = _provider(files=_year_file())
    with pytest.raises(SeriesError, match="раньше начала"):
        provider.fetch_archive(
            _point(), datetime(2024, 1, 11, tzinfo=UTC), datetime(2024, 1, 10, tzinfo=UTC)
        )


def test_fetch_archive_rejects_too_wide_window() -> None:
    """Окно шире предела отклоняется до сети: файл запрашивается целиком за год (FR-04)."""
    provider, session = _provider(files=_year_file())
    with pytest.raises(ProviderError, match=f"{MAX_WINDOW_YEARS} годами"):
        provider.fetch_archive(
            _point(),
            datetime(2000, 1, 1, tzinfo=UTC),
            datetime(2000 + MAX_WINDOW_YEARS, 1, 1, tzinfo=UTC),
        )
    assert session.calls == []


# --- Прогноза у источника нет -------------------------------------------


def test_fetch_forecast_is_not_supported() -> None:
    """Архивный источник прогноза не даёт: ошибка с подсказкой вместо пустого ряда (FR-03)."""
    provider, session = _provider(files=_year_file())
    with pytest.raises(ProviderError, match="метео|прогноз"):
        provider.fetch_forecast(_point(), 24)
    assert session.calls == []


def test_fetch_forecast_rejects_zero_hours() -> None:
    """Ноль часов — ошибка вызова ещё до объяснения про прогноз (как у rp5 и met-no)."""
    provider, _ = _provider(files=_year_file())
    with pytest.raises(SeriesError, match="минимум на час"):
        provider.fetch_forecast(_point(), 0)


# --- Атрибуция источника -------------------------------------------------------


def test_attribution_names_source_and_terms() -> None:
    """Атрибуция называет набор, место и условия использования (FR-37, R-8)."""
    provider, _ = _provider(settlement="Москва (ВДНХ)")
    assert provider.attribution.startswith("NOAA ISD")
    assert "Москва (ВДНХ)" in provider.attribution
    assert "резолюц" in provider.attribution


def test_series_source_names_station_actually_used() -> None:
    """Станция в атрибуции ряда — та, что запрошена вызовом, а не записью источника (FR-03)."""
    provider, _ = _provider(files={f"{BULK_URL}/2024/{PULKOVO_STATION}.csv": _fixture()})
    start, end = _window()
    series = provider.fetch_archive(_point(PULKOVO_WMO), start, end)
    assert f"станция ISD {PULKOVO_STATION}" in series.source


# --- Конфигурация --------------------------------------------------------------


def _isd_record(**overrides: Any) -> dict[str, Any]:
    """Запись ``providers[]`` для noaa-isd: точки обязательны схемой 1.6, нужна только archive.

    Прогнозных полей у записи нет по смыслу источника; ``forecast`` всё равно заполняется —
    схема требует обе точки, а источник прогноза не запрашивает.
    """
    record: dict[str, Any] = {
        "id": "moscow_isd",
        "type": PROVIDER_TYPE,
        "station_code": WMO,
        "settlement": "Москва (ВДНХ)",
        "archive": {"latitude": 55.83135, "longitude": 37.62204},
        "forecast": {"latitude": 55.75583, "longitude": 37.61778},
    }
    record.update(overrides)
    return record


def _config_with(record: dict[str, Any]) -> Config:
    """Пример конфига плюс запись источника в разделе ``providers`` (1.6)."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    data.setdefault("providers", []).append(record)
    return parse_config(data, source="тест")


def test_provider_is_built_from_config() -> None:
    """Конфигурация собирает источник: код станции выводится из номера ВМО (1.6, FR-03)."""
    config = _config_with(_isd_record())
    provider = config.build_provider(config.provider("moscow_isd"))
    assert isinstance(provider, NoaaIsdProvider)
    assert provider.id == "moscow_isd"
    assert provider.type == PROVIDER_TYPE
    assert provider.station == STATION
    assert "Москва (ВДНХ)" in provider.attribution


def test_config_passes_options_station_id() -> None:
    """``options.station_id`` доходит до источника: свободные параметры записи не теряются (1.6)."""
    config = _config_with(_isd_record(options={ISD_STATION_OPTION: PULKOVO_STATION}))
    provider = config.build_provider(config.provider("moscow_isd"))
    assert isinstance(provider, NoaaIsdProvider)
    assert provider.station == PULKOVO_STATION  # код из options перекрыл вывод из номера ВМО


def test_config_accepts_noaa_isd_type() -> None:
    """``noaa-isd`` — реализованный тип: ``validate`` его принимает, планируемым он не является."""
    assert PROVIDER_TYPE in declared_provider_types()
    assert PROVIDER_TYPE not in PLANNED_PROVIDER_TYPES
