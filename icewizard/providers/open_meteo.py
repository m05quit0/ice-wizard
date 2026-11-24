"""Источник Open-Meteo: архив реанализа и прогноз по координатам (FR-06, FR-07, FR-10, FR-37).

Формат архива установлен эмпирически 2026-11-06, формат прогноза подтверждён живым ответом
2026-11-10: схема ответа у них одна. Источник координатный: номер станции ВМО не нужен,
точка задаётся ``archive``/``forecast`` в записи провайдера:

    GET https://archive-api.open-meteo.com/v1/archive   (реанализ, шаг 1 ч, с 1940 г.)
    GET https://api.open-meteo.com/v1/forecast          (прогноз, шаг 1 ч, ≤ 16 суток)
    ?latitude=55.75&longitude=37.62&start_date=2024-11-01&end_date=2024-11-01
    &hourly=temperature_2m,...&timezone=GMT&wind_speed_unit=ms

Ответ — JSON: параллельные колонки ``hourly.<величина>`` одинаковой длины и ``hourly.time``
в запрошенной зоне (``timezone=GMT`` ⇒ это UTC, FR-06). Единицы приводятся к СИ:
``wind_speed_unit=ms`` просит ветер сразу в м/с, облачность и влажность приходят в процентах
(доля 0…1 — внутри ряда), ``precipitation``/``rain``/``showers`` — в мм (≡ кг/м²),
``snow_depth`` — в метрах. Пустое значение (``null``) остаётся пропуском, а не нулём (P7).

Невозможное значение **необязательной** колонки (FR-07) — тоже пропуск, а не сбой локации:
2026-11-20 Open-Meteo вернул ``shortwave_radiation = -1.0`` на 2026-11-23 18:00 UTC сразу трём
точкам из девяти, и строгая проверка диапазона уносила эти водоёмы из отчёта целиком — хотя
радиация необязательна и в рабочем конфиге выключена (``melt.solar: false``). Такие величины
(``relative_humidity_2m``, ``shortwave_radiation``, ``surface_pressure``) отдают пропуск и
предупреждение в лог, а колонки состава FR-07 остаются строгими: без них час не описать, и
неверная величина — сбой.

Твёрдые осадки приходят уже пересчитанными на воду: проверено, что
``precipitation = rain + showers + вода-снега`` (без расхождений на дождливом периоде,
2026-11-06). Поэтому масса снега не домысливается, а считается как остаток
(``precipitation − rain − showers``), а ``snowfall`` источника **не используется**: это высота
снега в сантиметрах, а не масса (внутренний ряд — кг/м², FR-06). Вид осадков часа выводится из
компонент: только жидкие — дождь, только твёрдые — снег, оба — смешанные; если источник не
разделил осадки (``rain``/``showers`` пусты), тип — «неизвестно», масса снега не подставляется (P7).

Прогноз Open-Meteo ограничен ``forecast_days`` ≤ 16 (предел API); запросить более широкое окно —
ошибка, а не молча неполный ряд. Момент начала окна прогноза берётся у ``clock`` (в тестах
подменяется), поэтому разбор проверяется без сети. Живой прогноз проверен 2026-11-10 (Москва:
25 часов, покрытие 1.0): состав колонок, единицы и запись времени совпали с архивом и с фикстурой
``forecast_sample.json``, поэтому разбор архива и прогноза — один код.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, cast

from . import register_provider
from .attribution import attribution
from .base import (
    HOUR,
    HourlyPoint,
    HourlySeries,
    NoDataError,
    PrecipType,
    ProviderError,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    hour_key,
    to_utc,
)
from .http import DEFAULT_RETRIES, DEFAULT_TIMEOUT_S, DEFAULT_USER_AGENT, Fetcher

logger = logging.getLogger(__name__)

#: Строка ``providers[].type`` для этого источника (ключ в реестре провайдеров).
PROVIDER_TYPE = "open-meteo"

#: Реанализ (ERA5/ERA5-Land): история с 1940 г., шаг 1 ч.
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

#: Прогноз: несколько моделей, шаг 1 ч, предел окна — 16 суток.
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

#: Часовые величины запроса (FR-07): состав задаётся явно, чтобы ответ не менялся от умолчаний API.
HOURLY_VARIABLES: tuple[str, ...] = (
    "temperature_2m",
    "wind_speed_10m",
    "cloud_cover",
    "precipitation",
    "rain",
    "showers",
    "snow_depth",
    "relative_humidity_2m",
    "surface_pressure",
    "shortwave_radiation",
)

#: Без этих колонок час не описать: температура, ветер, облачность, осадки, высота снега (FR-07).
REQUIRED_VARIABLES: tuple[str, ...] = (
    "temperature_2m",
    "wind_speed_10m",
    "cloud_cover",
    "precipitation",
    "snow_depth",
)

#: Необязательные величины (FR-07): берутся, если источник их отдал, иначе остаются пропуском.
#: ``rain``/``showers`` задают вид осадков и долю твёрдых в них: без них тип часа остаётся
#: «неизвестно», а масса снега — пустой, потому что пропорцию домысливать нельзя (P7).
#: Невозможное значение такой колонки — тоже пропуск, а не сбой локации (:func:`_optional_gap`).
OPTIONAL_VARIABLES: tuple[str, ...] = (
    "rain",
    "showers",
    "relative_humidity_2m",
    "surface_pressure",
    "shortwave_radiation",
)

#: Облачность и влажность источник отдаёт в процентах; внутренний ряд — доля 0…1 (FR-06).
PERCENT = 100.0

#: Коридор приземного давления, гПа: пределы поверхности Земли (FR-07, ICE-84).
#: Ниже 300 гПа не бывает даже на вершине Эвереста (≈337 гПа), выше 1100 гПа на планете
#: не наблюдалось (рекорд ≈1084 гПа). Давление необязательно, поэтому выход за коридор —
#: пропуск часа с предупреждением (:func:`_optional_gap`), а не сбой локации.
PRESSURE_MIN_HPA = 300.0
PRESSURE_MAX_HPA = 1100.0

#: Предел прогноза API: ``forecast_days`` не больше 16.
MAX_FORECAST_DAYS = 16

#: Погрешность сравнения компонент осадков, мм: ниже — «осадков этого вида не было».
PRECIP_EPSILON = 1e-3

#: Параметры запроса, общие для архива и прогноза: UTC и СИ, явный состав колонок (FR-06).
BASE_PARAMS: Mapping[str, str] = {
    "hourly": ",".join(HOURLY_VARIABLES),
    "timezone": "GMT",
    "wind_speed_unit": "ms",
}


def _utc_now() -> datetime:
    """Текущий момент в UTC — начало окна прогноза (в тестах подменяется через ``clock``)."""
    return datetime.now(timezone.utc)


def parse_time(text: str) -> datetime:
    """Разобрать время ответа: ``2024-11-01T00:00`` ⇒ tz-aware UTC (запрошен ``timezone=GMT``).

    Если источник всё же вернул смещение, оно уважается — момент всё равно приводится к UTC
    (FR-06). Время без зоны получает ``UTC``: иначе :class:`~icewizard.providers.base.HourlyPoint`
    отвергнет точку как «время без зоны».
    """
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _column(hourly: Mapping[str, Any], key: str, index: int) -> float | None:
    """Число часа ``index`` из колонки ответа; ``null`` источника — пропуск, а не ноль (P7)."""
    column = hourly.get(key)
    if not isinstance(column, list):
        return None
    value = column[index]
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderError(f"колонка {key!r} содержит не число: {value!r}")
    return float(value)


def _fraction(value: float | None, name: str) -> float | None:
    """Проценты источника → доля 0…1 (FR-06); выход за диапазон — ошибка разбора.

    Так читаются проценты **обязательной** колонки (облачность): в составе FR-07 невозможная
    величина означает испорченный ответ, а не пропуск. У необязательных колонок правило другое —
    :func:`_optional_gap`.
    """
    if value is None:
        return None
    fraction = value / PERCENT
    if not 0.0 <= fraction <= 1.0:
        raise ProviderError(f"{name} = {value!r} вне диапазона 0…100 %: ожидались проценты")
    return fraction


def _optional_gap(
    value: float | None, key: str, stamp: str, *, low: float, high: float | None = None
) -> float | None:
    """Невозможное значение необязательной колонки — пропуск часа, а не сбой локации (FR-07, P7).

    Источник умеет отдавать неверную величину в отдельном часе: 2026-11-20 Open-Meteo вернул
    ``shortwave_radiation = -1.0`` на 2026-11-23 18:00 UTC трём точкам из девяти, и строгая
    проверка диапазона выбрасывала целые локации из отчёта. Величина необязательна (FR-07) и в
    рабочем конфиге выключена (``melt.solar: false``), поэтому час остаётся без неё, а причина
    уходит в лог: молчаливой подмены значений нет (P7, FR-33). ``high=None`` — сверху не ограничено.
    """
    if value is None:
        return value
    if value < low or (high is not None and value > high):
        logger.warning(
            "Open-Meteo: %s = %r в %s — значение невозможно, час остаётся без величины (FR-07)",
            key,
            value,
            stamp,
        )
        return None
    return value


def combine_precipitation(
    precip_mm: float | None, rain_mm: float | None, showers_mm: float | None
) -> tuple[PrecipType | None, float | None]:
    """Вид осадков и масса снега (водный эквивалент) по компонентам ответа (FR-07, P7).

    Open-Meteo отдаёт твёрдые осадки пересчитанными на воду (проверено: ``precipitation`` =
    ``rain`` + ``showers`` + вода-снега), поэтому масса снега — это остаток, а не догадка.
    Возврат: ``(None, None)`` — осадки не измерены; ``(NONE, 0.0)`` — измерены, но их не было;
    ``(UNKNOWN, None)`` — осадки были, но источник не разделил их на жидкие и твёрдые (P7).
    """
    if precip_mm is None:
        return None, None
    if precip_mm <= PRECIP_EPSILON:
        return PrecipType.NONE, 0.0
    if rain_mm is None or showers_mm is None:
        return PrecipType.UNKNOWN, None
    liquid = max(0.0, rain_mm + showers_mm)
    snow = max(0.0, precip_mm - liquid)
    has_rain = liquid > PRECIP_EPSILON
    has_snow = snow > PRECIP_EPSILON
    if has_rain and has_snow:
        return PrecipType.MIXED, snow
    if has_snow:
        return PrecipType.SNOW, snow
    return PrecipType.RAIN, 0.0


def parse_hourly(payload: Mapping[str, Any]) -> tuple[HourlyPoint, ...]:
    """Собрать часовой ряд в СИ и UTC из JSON-ответа Open-Meteo (FR-06, FR-07, P7).

    Невозможное значение обязательной колонки — ошибка разбора, невозможное значение
    необязательной — пропуск часа с предупреждением в логе (:func:`_optional_gap`).
    """
    _raise_on_error(payload)
    hourly = payload.get("hourly")
    if not isinstance(hourly, Mapping):
        raise ProviderError("ответ Open-Meteo без блока hourly: разбор невозможен")
    times = hourly.get("time")
    if not isinstance(times, list):
        raise ProviderError("ответ Open-Meteo без колонки time: разбор невозможен")
    missing = [key for key in REQUIRED_VARIABLES if key not in hourly]
    if missing:
        raise ProviderError(
            "ответ Open-Meteo без колонок: " + ", ".join(missing) + " (ожидается состав FR-07)"
        )
    for key in HOURLY_VARIABLES:
        column = hourly.get(key)
        if column is None:
            continue
        if not isinstance(column, list) or len(column) != len(times):
            raise ProviderError(
                f"колонка {key!r} не совпадает по длине со временем: ответ испорчен"
            )
    points: list[HourlyPoint] = []
    for index, stamp in enumerate(times):
        if not isinstance(stamp, str):
            raise ProviderError(f"в колонке time не строка: {stamp!r}")
        precip = _column(hourly, "precipitation", index)
        precip_type, snowfall = combine_precipitation(
            precip,
            _column(hourly, "rain", index),
            _column(hourly, "showers", index),
        )
        humidity = _optional_gap(
            _column(hourly, "relative_humidity_2m", index),
            "relative_humidity_2m",
            stamp,
            low=0.0,
            high=PERCENT,
        )
        points.append(
            HourlyPoint(
                time_utc=parse_time(stamp),
                temp_c=_column(hourly, "temperature_2m", index),
                wind_ms=_column(hourly, "wind_speed_10m", index),
                cloud_fraction=_fraction(_column(hourly, "cloud_cover", index), "cloud_cover"),
                precip_kg_m2=precip,
                precip_type=precip_type,
                snow_depth_m=_column(hourly, "snow_depth", index),
                snowfall_kg_m2=snowfall,
                humidity_fraction=_fraction(humidity, "relative_humidity_2m"),
                pressure_hpa=_optional_gap(
                    _column(hourly, "surface_pressure", index),
                    "surface_pressure",
                    stamp,
                    low=PRESSURE_MIN_HPA,
                    high=PRESSURE_MAX_HPA,
                ),
                shortwave_w_m2=_optional_gap(
                    _column(hourly, "shortwave_radiation", index),
                    "shortwave_radiation",
                    stamp,
                    low=0.0,
                ),
            )
        )
    return tuple(points)


def _raise_on_error(payload: Mapping[str, Any]) -> None:
    """Ошибка источника приходит конвертом ``error``/``reason`` — сообщить причину как есть."""
    if payload.get("error"):
        reason = payload.get("reason")
        raise ProviderError(
            f"Open-Meteo вернул ошибку: {reason if reason else 'причина не указана'}"
        )


def _optional_str(value: object) -> str | None:
    """Необязательная строка из параметра конфигурации (``None`` остаётся ``None``)."""
    return None if value is None else str(value)


def _optional_float(value: object) -> float | None:
    """Необязательное число из параметра конфигурации (``None`` остаётся ``None``)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ProviderError(f"ожидалось число, получено {value!r}")
    try:
        return float(value)
    except ValueError as exc:
        raise ProviderError(f"ожидалось число, получено {value!r}") from exc


def _coordinates(latitude: object, longitude: object, scope: str) -> tuple[float, float] | None:
    """Координаты точки из параметров конфигурации: обе или ни одной (FR-03)."""
    lat = _optional_float(latitude)
    lon = _optional_float(longitude)
    if lat is None and lon is None:
        return None
    if lat is None or lon is None:
        raise SeriesError(f"координаты точки {scope} задаются только вместе (FR-03)")
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise SeriesError(f"координаты точки {scope} вне диапазона: {lat:.4f}/{lon:.4f}")
    return lat, lon


class OpenMeteoProvider:
    """Архив реанализа и прогноз Open-Meteo по координатам точки (FR-03, FR-06, FR-07, FR-37).

    Источник координатный: ``station_code`` записи (обязательное поле схемы 1.6) не используется —
    точка задаётся ``archive``/``forecast``. Сеть — только через
    :class:`~icewizard.providers.http.Fetcher` (в тестах он подменяется), сам класс остаётся
    разбором и арифметикой.
    """

    #: Тип источника в реестре (``providers[].type``); атрибут экземпляра — так требует
    #: протокол :class:`~icewizard.providers.base.WeatherProvider` (FR-03).
    type: str = PROVIDER_TYPE

    def __init__(
        self,
        *,
        id: str,
        archive_latitude: float | None = None,
        archive_longitude: float | None = None,
        forecast_latitude: float | None = None,
        forecast_longitude: float | None = None,
        settlement: str | None = None,
        options: Mapping[str, Any] | None = None,
        fetcher: Fetcher | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str = DEFAULT_USER_AGENT,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.id = id
        self.settlement = settlement
        self.options: dict[str, Any] = dict(options or {})
        self._archive_point = _coordinates(archive_latitude, archive_longitude, "архива")
        self._forecast_point = _coordinates(forecast_latitude, forecast_longitude, "прогноза")
        place = self._forecast_point if self._forecast_point is not None else self._archive_point
        where = f", {place[0]:.4f}/{place[1]:.4f}" if place is not None else ""
        #: Атрибуция источника для отчёта (FR-37): лицензия CC BY 4.0 требует ссылки на источник.
        entry = attribution(
            "Open-Meteo.com",
            "CC BY 4.0 (ссылка на источник обязательна); архив — реанализ ERA5/ERA5-Land, "
            "прогноз — модели Open-Meteo",
            point=where,
        )
        self.attribution = entry.full
        #: Сводка отчёта (ICE-91): имя и лицензия без координат — они у каждого водоёма свои.
        self.source_short = entry.short
        self._now: Callable[[], datetime] = clock if clock is not None else _utc_now
        self._fetcher = (
            fetcher
            if fetcher is not None
            else Fetcher(timeout_s=timeout_s, retries=retries, user_agent=user_agent)
        )

    def fetch_archive(self, point: ProviderPoint, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Архив реанализа за интервал ``[t_from, t_to]`` в СИ и UTC (FR-06)."""
        latitude, longitude = self._target(point, self._archive_point, "архив")
        start, end = to_utc(t_from), to_utc(t_to)
        if end < start:
            raise SeriesError(
                f"конец интервала {end.isoformat()} раньше начала {start.isoformat()}"
            )
        payload = self._request(
            ARCHIVE_URL, latitude, longitude, start_date=start.date(), end_date=end.date()
        )
        points = parse_hourly(payload)
        inside = tuple(item for item in points if start <= item.time_utc <= end)
        if not inside:
            raise NoDataError(
                f"Open-Meteo не отдал часов {latitude:.4f}/{longitude:.4f} "
                f"за {start.isoformat()}…{end.isoformat()}"
            )
        return HourlySeries.from_points(
            inside,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.ARCHIVE,
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз на ``hours`` часов вперёд от текущего момента, в СИ и UTC (FR-06).

        Окно — от текущего часа включительно до ``start + hours`` включительно; шире 16 суток
        API прогноз не отдаёт, поэтому более широкий запрос — ошибка, а не молча неполный ряд.
        """
        if hours < 1:
            raise SeriesError(f"прогноз запрашивается минимум на час, получено {hours!r}")
        latitude, longitude = self._target(point, self._forecast_point, "прогноз")
        start = hour_key(self._now())
        end = start + HOUR * hours
        days = (end.date() - start.date()).days + 1
        if days > MAX_FORECAST_DAYS:
            raise ProviderError(
                f"прогноз Open-Meteo ограничен {MAX_FORECAST_DAYS} сутками (forecast_days): "
                f"запрошено {hours} ч — окно шире предела API"
            )
        payload = self._request(FORECAST_URL, latitude, longitude, forecast_days=days)
        points = parse_hourly(payload)
        inside = tuple(item for item in points if start <= item.time_utc <= end)
        if not inside:
            raise NoDataError(
                f"Open-Meteo не отдал часов прогноза {latitude:.4f}/{longitude:.4f} "
                f"за {start.isoformat()}…{end.isoformat()}"
            )
        return HourlySeries.from_points(
            inside,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.FORECAST,
        )

    def _target(
        self,
        point: ProviderPoint,
        default: tuple[float, float] | None,
        scope: str,
    ) -> tuple[float, float]:
        """Координаты запроса: точка вызова важнее записи провайдера (FR-03)."""
        if point.latitude is not None and point.longitude is not None:
            return point.latitude, point.longitude
        if default is not None:
            return default
        raise SeriesError(
            f"{scope} open-meteo требует координаты: задайте их в записи провайдера "
            "(archive/forecast) или в точке запроса (FR-03)"
        )

    def _request(
        self, url: str, latitude: float, longitude: float, **dates: object
    ) -> Mapping[str, Any]:
        """Запросить часовые данные по координатам: СИ, UTC и явный состав колонок (FR-06)."""
        params: dict[str, str] = {
            "latitude": f"{latitude:.5f}",
            "longitude": f"{longitude:.5f}",
            **BASE_PARAMS,
            **{key: str(value) for key, value in dates.items()},
        }
        response = self._fetcher.request("GET", url, params=params)
        try:
            payload = response.json()
        except ValueError as exc:
            body = " ".join(response.text.split())[:200]
            raise ProviderError(f"{url}: ответ не JSON; начало ответа: {body!r}") from exc
        if not isinstance(payload, Mapping):
            raise ProviderError(f"{url}: ответ не объект JSON: {type(payload).__name__}")
        return cast("Mapping[str, Any]", payload)


def create_open_meteo_provider(*args: Any, **params: Any) -> OpenMeteoProvider:
    """Фабрика для реестра: взять из записи ``providers[]`` нужные источнику поля.

    Позиционных аргументов у фабрики нет (``*args`` принимается ради совместимости с
    :data:`~icewizard.providers.ProviderFactory`). Источник координатный: ``station_code``
    (обязательное поле схемы 1.6) не используется — точки архива и прогноза берутся из
    ``archive``/``forecast`` (то есть ``archive_latitude``/``forecast_longitude`` и т. п.).
    """
    del args
    provider_id = params.get("id")
    if not provider_id:
        raise ProviderError("запись providers[] без id: источник open-meteo создать нельзя")
    return OpenMeteoProvider(
        id=str(provider_id),
        archive_latitude=params.get("archive_latitude"),
        archive_longitude=params.get("archive_longitude"),
        forecast_latitude=params.get("forecast_latitude"),
        forecast_longitude=params.get("forecast_longitude"),
        settlement=_optional_str(params.get("settlement")),
        options=params.get("options"),
        timeout_s=float(params.get("timeout_s", DEFAULT_TIMEOUT_S)),
        retries=int(params.get("retries", DEFAULT_RETRIES)),
        user_agent=_optional_str(params.get("user_agent")) or DEFAULT_USER_AGENT,
    )


register_provider(PROVIDER_TYPE, create_open_meteo_provider)
