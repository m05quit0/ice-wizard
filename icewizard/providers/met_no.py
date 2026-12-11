"""Источник MET Norway: прогноз Locationforecast 2.0 по координатам (FR-06, FR-07, FR-37).

Схема ответа установлена живым запросом 2026-11-11 (Москва, 55.7558/37.6178):

    GET https://api.met.no/weatherapi/locationforecast/2.0/compact?lat=55.75583&lon=37.61778

Ответ — JSON с GeoJSON-подобной оболочкой (39 КБ): ``properties.timeseries`` — сроки прогноза,
у каждого ``data.instant.details`` с мгновенными величинами (``air_temperature`` °C,
``wind_speed`` м/с, ``cloud_area_fraction`` %, ``relative_humidity`` %,
``air_pressure_at_sea_level`` гПа) и блоки ``next_1_hours``/``next_6_hours``/``next_12_hours``
с суммой осадков (``details.precipitation_amount``, мм ≡ кг/м²) и кодом погоды
(``summary.symbol_code``). Единицы уже в СИ — ``properties.meta.units`` перечисляет celsius,
m/s, %, mm, hPa, — поэтому приводится только облачность и влажность: проценты → доля 0…1
(FR-06). Время сроков — ISO-8601 с ``Z``, то есть сразу UTC (FR-06), пересчёт зоны не нужен.

Две особенности источника, от которых зависит разбор:

* **сетка сроков неоднородна**: в живом ответе 63 срока через час, дальше 27 через 6 часов
  (охват около 9 суток). Ряд получает точку на каждый срок, а часы между ними остаются
  разрывом (``gap_hours``), а не заполняются переносом значения (P7): в хвосте прогноза
  часовой ряд разрежен, и это видно по покрытию, а не спрятано внутри источника;
* **осадки отданы суммой за интервал**: ``next_1_hours`` — за час, ``next_6_hours`` — за шесть
  часов. Сумма берётся как есть и относится к сроку (решение от 2026-11-11, вариант «A»): она
  не размазывается по часам и не пересчитывается в интенсивность часа, поэтому суммарная масса
  осадков за окно верна, а часовая интенсивность в хвосте прогноза грубее — домысливать её
  нельзя (P7). Из нескольких блоков выбирается самый точный, у которого сумма есть.

Фаза осадков отдельным полем не приходит: ``symbol_code`` — единственный признак
(``lightsnow``, ``sleet``, ``lightsleet``, ``rain``, ``heavyrainshowers``, …). Если сумма есть,
а код не из группы осадков (в живом ответе встречается ``cloudy`` при 0.1 мм), вид —
«неизвестно», масса снега не подставляется (P7). Масса снега (водный эквивалент) равна сумме
осадков только у кодов снега; у смешанных осадков доли снега и воды источник не указывает,
поэтому пропорция не домысливается, а у дождя масса снега — ноль.

Высоты снежного покрова и коротковолновой радиации в ``compact`` нет (они есть в ``complete``,
но для FR-07 не нужны) — эти величины остаются пропуском, как необязательные колонки
Open-Meteo. Архив MET Norway — отдельный сервис Frost (доступ по заявке), поэтому
:meth:`MetNoProvider.fetch_archive` сообщает об этом ошибкой с подсказкой: архив берётся у rp5
или noaa-isd (FR-03).

Источник **координатный**: ``station_code`` записи (обязательное поле схемы 1.6) не
используется — точка берётся из ``forecast`` записи или из точки запроса, а точка вызова важнее
записи (FR-03). MET Norway требует ``User-Agent`` с контактом (e-mail или ссылка) и вправе
блокировать обращения без него, поэтому контакт проверяется на входе: понятная ошибка настройки
вместо молчаливой блокировки (FR-35). Контакт задаётся в ``options.user_agent`` источника.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, NamedTuple, cast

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
)
from .http import DEFAULT_RETRIES, DEFAULT_TIMEOUT_S, DEFAULT_USER_AGENT, Fetcher

#: Строка ``providers[].type`` для этого источника (ключ в реестре провайдеров).
PROVIDER_TYPE = "met-no"

#: Прогноз Locationforecast 2.0 (вариант ``compact`` — то, что нужно FR-07, и 39 КБ вместо 62).
FORECAST_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"

#: Облачность и влажность источник отдаёт в процентах; внутренний ряд — доля 0…1 (FR-06).
PERCENT = 100.0

#: Предел окна прогноза, сутки: живой ответ 2026-11-11 покрывал 9 суток 9 часов (91 срок).
MAX_FORECAST_DAYS = 9

#: Погрешность сравнения сумм осадков, мм: ниже — «осадков этого вида не было».
PRECIP_EPSILON = 1e-3

#: Блоки осадков в порядке уточнения: имя блока → длина интервала, за который отдана сумма (ч).
PRECIP_BLOCKS: Mapping[str, int] = {"next_1_hours": 1, "next_6_hours": 6, "next_12_hours": 12}

#: Признаки фазы в коде погоды MET Norway; порядок проверки — от смешанных к жидким
#: (``sleetandthunder`` — смешанные осадки с грозой, ``rainandthunder`` — дождь с грозой).
SLEET_MARKER = "sleet"
SNOW_MARKER = "snow"
RAIN_MARKER = "rain"


class Precipitation(NamedTuple):
    """Осадки срока: сумма за интервал, длина интервала и вид осадков (FR-07, P7).

    Источник называет сумму за интервал (час, 6 или 12 часов), поэтому вместе с суммой
    сохраняется длина интервала: без неё сумма в 6 мм неотличима от часовой интенсивности,
    а пересчитывать её самой в час — домысел (P7).
    """

    amount_kg_m2: float | None
    """Сумма осадков за интервал, кг/м² (1 кг/м² ≡ 1 мм слоя воды)."""

    period_hours: int | None
    """Длина интервала, за который отдана сумма, ч; ``None`` — суммы нет."""

    precip_type: PrecipType | None
    """Вид осадков по коду погоды: ``None`` — код не про осадки (``clearsky``, ``cloudy``…)."""


def _utc_now() -> datetime:
    """Текущий момент в UTC — начало окна прогноза (в тестах подменяется через ``clock``)."""
    return datetime.now(timezone.utc)


def parse_time(text: str) -> datetime:
    """Разобрать время срока: ``2026-11-11T15:00:00Z`` ⇒ tz-aware UTC (FR-06).

    Источник всегда отдаёт время с ``Z`` (UTC), но время без зоны тоже принимается как UTC:
    :class:`~icewizard.providers.base.HourlyPoint` иначе отвергнет точку как «время без зоны».
    """
    stamp = text[:-1] + "+00:00" if text.endswith("Z") else text
    value = datetime.fromisoformat(stamp)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _number(value: object, name: str) -> float | None:
    """Число из блока ответа; ``null`` источника — пропуск, а не ноль (P7)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProviderError(f"{name} содержит не число: {value!r}")
    return float(value)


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


def _fraction(value: float | None, name: str) -> float | None:
    """Проценты источника → доля 0…1 (FR-06); выход за диапазон — ошибка разбора."""
    if value is None:
        return None
    fraction = value / PERCENT
    if not 0.0 <= fraction <= 1.0:
        raise ProviderError(f"{name} = {value!r} вне диапазона 0…100 %: ожидались проценты")
    return fraction


def _coordinates(latitude: object, longitude: object) -> tuple[float, float] | None:
    """Координаты точки прогноза из записи провайдера: обе или ни одной (FR-03)."""
    lat = _optional_float(latitude)
    lon = _optional_float(longitude)
    if lat is None and lon is None:
        return None
    if lat is None or lon is None:
        raise SeriesError("координаты точки прогноза задаются только вместе (FR-03)")
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise SeriesError(f"координаты точки прогноза вне диапазона: {lat:.4f}/{lon:.4f}")
    return lat, lon


def has_contact(user_agent: str) -> bool:
    """Есть ли в ``User-Agent`` контакт: e-mail или ссылка (требование MET Norway).

    Источник просит представляться с контактом и вправе блокировать безличные обращения,
    поэтому значение по умолчанию (``ice-wizard/<версия> (ice forecast; contact in config)``,
    версия — из :data:`icewizard.__version__`) для него не подходит: контакт задаётся в
    ``options.user_agent`` (FR-35).
    """
    return "@" in user_agent or "://" in user_agent


def symbol_precip_type(symbol: object) -> PrecipType | None:
    """Вид осадков по коду погоды MET Norway; ``None`` — код не про осадки (FR-07).

    Коды без осадков (``clearsky``, ``fair``, ``partlycloudy``, ``cloudy``, ``fog``) ничего не
    говорят о фазе; ``lightsnow``/``snow``/``snowshowers`` — снег; ``sleet``/``lightsleet``/
    ``sleetshowers`` (в том числе ``sleetandthunder``) — смешанные; всё с ``rain``
    (``lightrain``, ``heavyrainshowers``, ``rainandthunder``) — дождь. Суффиксы ``_day``,
    ``_night`` и ``_polartwilight`` на фазу не влияют, поэтому отдельно не разбираются.
    """
    if not isinstance(symbol, str) or not symbol:
        return None
    code = symbol.lower()
    if SLEET_MARKER in code:
        return PrecipType.MIXED
    if SNOW_MARKER in code:
        return PrecipType.SNOW
    if RAIN_MARKER in code:
        return PrecipType.RAIN
    return None


def precipitation_of(data: Mapping[str, Any]) -> Precipitation:
    """Осадки срока: сумма за интервал, длина интервала и вид по коду погоды (FR-07, P7).

    Сумма берётся из самого точного блока, в котором она есть: ``next_1_hours`` → час,
    ``next_6_hours`` → 6 часов, ``next_12_hours`` → 12 часов (в живом ответе у 12-часового
    блока сумма пуста, поэтому он и последний в очереди). Сумма не размазывается по часам и
    не пересчитывается в часовую интенсивность: это число, которое назвал источник, а срок
    ряда — тот, к которому оно отнесено (решение от 2026-11-11, вариант «A»).
    """
    for block, hours in PRECIP_BLOCKS.items():
        part = data.get(block)
        if not isinstance(part, Mapping):
            continue
        details = part.get("details")
        if not isinstance(details, Mapping):
            continue
        amount = _number(details.get("precipitation_amount"), f"{block}.precipitation_amount")
        if amount is None:
            continue
        summary = part.get("summary")
        symbol = summary.get("symbol_code") if isinstance(summary, Mapping) else None
        return Precipitation(
            amount_kg_m2=amount,
            period_hours=hours,
            precip_type=symbol_precip_type(symbol),
        )
    return Precipitation(amount_kg_m2=None, period_hours=None, precip_type=None)


def precipitation_details(precip: Precipitation) -> tuple[PrecipType | None, float | None]:
    """Вид осадков срока и масса снега (водный эквивалент) по осадкам (FR-07, P7).

    Возврат: ``(None, None)`` — осадки не измерены; ``(NONE, 0.0)`` — измерены, но их не было;
    ``(UNKNOWN, None)`` — осадки были, а код погоды их не называет; ``(SNOW, сумма)`` — снег;
    ``(RAIN, 0.0)`` — дождь; ``(MIXED, None)`` — смешанные осадки, доля снега источником не
    указана (пропорцию домысливать нельзя, P7).
    """
    amount = precip.amount_kg_m2
    if amount is None:
        return None, None
    if amount <= PRECIP_EPSILON:
        return PrecipType.NONE, 0.0
    if precip.precip_type is None:
        return PrecipType.UNKNOWN, None
    if precip.precip_type is PrecipType.SNOW:
        return PrecipType.SNOW, amount
    if precip.precip_type is PrecipType.RAIN:
        return PrecipType.RAIN, 0.0
    return PrecipType.MIXED, None


def _raise_on_error(payload: Mapping[str, Any]) -> None:
    """Ошибка источника приходит конвертом ``error`` (``code``/``message``) — сообщить как есть."""
    problem = payload.get("error")
    if not problem:
        return
    code = ""
    message = problem
    if isinstance(problem, Mapping):
        code = f" {problem.get('code')}" if problem.get("code") else ""
        message = problem.get("message")
    raise ProviderError(
        f"MET Norway вернул ошибку{code}: {message if message else 'причина не указана'}"
    )


def parse_timeseries(payload: Mapping[str, Any]) -> tuple[HourlyPoint, ...]:
    """Собрать ряд в СИ и UTC из ``properties.timeseries`` ответа MET Norway (FR-06, FR-07, P7).

    Точка — на каждый срок источника: сетка неоднородна (час, дальше 6 часов), и часы между
    сроками остаются разрывом, а не заполняются переносом значения (P7). Пропуск величины —
    ``None``; облачность и влажность приводятся из процентов в долю (FR-06).
    """
    _raise_on_error(payload)
    properties = payload.get("properties")
    if not isinstance(properties, Mapping):
        raise ProviderError("ответ MET Norway без блока properties: разбор невозможен")
    entries = properties.get("timeseries")
    if not isinstance(entries, list):
        raise ProviderError("ответ MET Norway без properties.timeseries: разбор невозможен")
    points: list[HourlyPoint] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ProviderError(f"срок №{index + 1} не объект JSON: {entry!r}")
        stamp = entry.get("time")
        if not isinstance(stamp, str):
            raise ProviderError(f"у срока №{index + 1} нет времени: {stamp!r}")
        data = entry.get("data")
        if not isinstance(data, Mapping):
            raise ProviderError(f"у срока {stamp} нет блока data: разбор невозможен")
        instant = data.get("instant")
        details = instant.get("details") if isinstance(instant, Mapping) else None
        if not isinstance(details, Mapping):
            raise ProviderError(f"у срока {stamp} нет data.instant.details: разбор невозможен")
        precip = precipitation_of(data)
        precip_type, snowfall = precipitation_details(precip)
        points.append(
            HourlyPoint(
                time_utc=parse_time(stamp),
                temp_c=_number(details.get("air_temperature"), "air_temperature"),
                wind_ms=_number(details.get("wind_speed"), "wind_speed"),
                cloud_fraction=_fraction(
                    _number(details.get("cloud_area_fraction"), "cloud_area_fraction"),
                    "cloud_area_fraction",
                ),
                precip_kg_m2=precip.amount_kg_m2,
                precip_type=precip_type,
                snowfall_kg_m2=snowfall,
                humidity_fraction=_fraction(
                    _number(details.get("relative_humidity"), "relative_humidity"),
                    "relative_humidity",
                ),
                pressure_hpa=_number(
                    details.get("air_pressure_at_sea_level"), "air_pressure_at_sea_level"
                ),
            )
        )
    return tuple(points)


class MetNoProvider:
    """Прогноз MET Norway по координатам точки (FR-03, FR-06, FR-07, FR-37).

    Источник только прогнозный: архив наблюдений MET Norway — отдельный сервис Frost (доступ
    по заявке), поэтому :meth:`fetch_archive` сообщает об этом ошибкой с подсказкой. Источник
    координатный: ``station_code`` записи (обязательное поле схемы 1.6) не используется — точка
    берётся из ``forecast`` записи или из точки запроса. Сеть — только через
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
        self._forecast_point = _coordinates(forecast_latitude, forecast_longitude)
        if not has_contact(user_agent):
            raise SeriesError(
                "MET Norway требует User-Agent с контактом (e-mail или ссылка): задайте "
                f"options.user_agent у источника, сейчас {user_agent!r} — источник вправе "
                "блокировать обращения без контакта (FR-35)"
            )
        place = ""
        if self._forecast_point is not None:
            place = f", {self._forecast_point[0]:.4f}/{self._forecast_point[1]:.4f}"
        #: Атрибуция источника для отчёта (FR-37): CC BY 4.0/NLOD требует ссылки на источник.
        entry = attribution(
            "MET Norway (api.met.no)",
            "CC BY 4.0/NLOD (ссылка на источник обязательна); прогноз Locationforecast 2.0, "
            "архив — отдельный сервис Frost",
            point=place,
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
        """Архив MET Norway не отдаёт: наблюдения — отдельный сервис Frost, по заявке (FR-03).

        Ошибка с подсказкой вместо пустого ряда: архив берётся у rp5 (основной источник
        наблюдений) или у резервного noaa-isd, а этот источник отвечает только за прогноз.
        """
        del point, t_from, t_to
        raise ProviderError(
            "MET Norway отдаёт только прогноз: архив наблюдений — сервис Frost (доступ по "
            "заявке), поэтому архив берётся у rp5 или noaa-isd (FR-03)"
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз на ``hours`` часов вперёд от текущего часа, в СИ и UTC (FR-06).

        Окно — от текущего часа включительно до ``start + hours`` включительно; шире 9 суток
        источник прогноз не отдаёт, поэтому более широкий запрос — ошибка, а не молча неполный
        ряд (проверено живым ответом: 91 срок ≈ 9 суток). Сроки берутся как отданы: в хвосте
        окна они идут через 6 часов, и промежуточные часы остаются разрывом ряда (P7) — это
        видно по покрытию, а не спрятано переносом значений.
        """
        if hours < 1:
            raise SeriesError(f"прогноз запрашивается минимум на час, получено {hours!r}")
        if hours > MAX_FORECAST_DAYS * 24:
            raise ProviderError(
                f"прогноз MET Norway ограничен {MAX_FORECAST_DAYS} сутками: запрошено "
                f"{hours} ч — окно шире предела API"
            )
        latitude, longitude = self._target(point)
        start = hour_key(self._now())
        end = start + HOUR * hours
        points = parse_timeseries(self._request(latitude, longitude))
        inside = tuple(item for item in points if start <= item.time_utc <= end)
        if not inside:
            raise NoDataError(
                f"MET Norway не отдал сроков прогноза {latitude:.4f}/{longitude:.4f} "
                f"за {start.isoformat()}…{end.isoformat()}"
            )
        return HourlySeries.from_points(
            inside,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.FORECAST,
        )

    def _target(self, point: ProviderPoint) -> tuple[float, float]:
        """Координаты запроса: точка вызова важнее записи провайдера (FR-03)."""
        if point.latitude is not None and point.longitude is not None:
            return point.latitude, point.longitude
        if self._forecast_point is not None:
            return self._forecast_point
        raise SeriesError(
            "прогноз met-no требует координаты: задайте их в записи провайдера (forecast) "
            "или в точке запроса (FR-03)"
        )

    def _request(self, latitude: float, longitude: float) -> Mapping[str, Any]:
        """Запросить прогноз по координатам и вернуть JSON как объект (FR-06)."""
        params: dict[str, str] = {"lat": f"{latitude:.5f}", "lon": f"{longitude:.5f}"}
        response = self._fetcher.request("GET", FORECAST_URL, params=params)
        try:
            payload = response.json()
        except ValueError as exc:
            body = " ".join(response.text.split())[:200]
            raise ProviderError(f"{FORECAST_URL}: ответ не JSON; начало ответа: {body!r}") from exc
        if not isinstance(payload, Mapping):
            raise ProviderError(f"{FORECAST_URL}: ответ не объект JSON: {type(payload).__name__}")
        return cast("Mapping[str, Any]", payload)


def create_met_no_provider(*args: Any, **params: Any) -> MetNoProvider:
    """Фабрика для реестра: взять из записи ``providers[]`` нужные источнику поля.

    Позиционных аргументов у фабрики нет (``*args`` принимается ради совместимости с
    :data:`~icewizard.providers.ProviderFactory`). Источник координатный: ``station_code``
    (обязательное поле схемы 1.6) не используется, точка прогноза берётся из ``forecast``
    записи. Контакт для ``User-Agent`` берётся из ``options.user_agent``; без него источник
    не собирается — MET Norway требует контакт в ``User-Agent`` (FR-35).
    """
    del args
    provider_id = params.get("id")
    if not provider_id:
        raise ProviderError("запись providers[] без id: источник met-no создать нельзя")
    return MetNoProvider(
        id=str(provider_id),
        forecast_latitude=params.get("forecast_latitude"),
        forecast_longitude=params.get("forecast_longitude"),
        settlement=_optional_str(params.get("settlement")),
        options=params.get("options"),
        timeout_s=float(params.get("timeout_s", DEFAULT_TIMEOUT_S)),
        retries=int(params.get("retries", DEFAULT_RETRIES)),
        user_agent=_optional_str(params.get("user_agent")) or DEFAULT_USER_AGENT,
    )


register_provider(PROVIDER_TYPE, create_met_no_provider)
