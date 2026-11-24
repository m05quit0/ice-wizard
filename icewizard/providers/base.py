"""Провайдеры погодных данных: единый интерфейс и единый ряд (FR-06, FR-07, FR-10).

Все источники (rp5.ru, NOAA ISD, Open-Meteo, MET Norway, АИСОРИ) приводятся к
одному представлению: часовой ряд со временем в **UTC** и величинами в **СИ**
(:class:`HourlyPoint`). Всё, что относится к формату источника — локальное время,
дюймы и °F, проценты облачности, 10-минутные сводки, — нормализуется внутри
провайдера; ядро расчёта о провайдерах ничего не знает и в сеть не ходит (P2).

Пропуск измерения — это ``None``, а не ноль (P7). Ряд из архива и прогноза
склеивается по FR-10: архив важнее прогноза, разрывы не заполняются молча
(их видно через :attr:`HourlySeries.gap_hours`), а часы стыка помечены множеством
:attr:`HourlySeries.seams`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Protocol, runtime_checkable

from ..models.base import Forcing
from ..models.base import PrecipType as PrecipType

#: Шаг внутреннего ряда — один час (FR-06).
HOUR = timedelta(hours=1)


class SeriesError(ValueError):
    """Данные не соответствуют внутреннему формату СИ + UTC.

    Сюда попадают: время без зоны, два значения на один час, величина вне
    допустимого диапазона (облачность не доля, высота снега в см), незаданная
    точка запроса — всё, что стоит ловить на границе ввода (FR-05, FR-06).
    """


class ProviderError(RuntimeError):
    """Провайдер не смог отдать данные (сеть, формат источника, лимиты) — FR-35, код 3."""


class NoDataError(ProviderError):
    """Источник ответил, но данных за запрошенный период нет."""


#: :class:`PrecipType` определён в ядре (:mod:`icewizard.models.base`) — это часть контракта
#: входа ядра, а не формат источника; здесь он переиспользуется, и сюда же вынесено правило
#: объединения видов осадков часа, общее для архивных источников.


def combine_precip_types(kinds: Iterable[PrecipType]) -> PrecipType:
    """Вид осадков по нескольким подписям: дождь и снег вместе — смешанные осадки.

    Правило общее для архивных источников (rp5 и NOAA ISD): за час в архиве бывает несколько
    сводок станции, и вид часа складывается из их видов — «дождь» рядом со «снегом» даёт
    смешанные осадки, «осадков не было» ничего не добавляет, а рядом с известным видом
    оказывается неназванный (град) — вид часа становится неизвестным (P7).
    """
    seen = {kind for kind in kinds if kind is not PrecipType.NONE}
    if not seen:
        return PrecipType.NONE
    rain_and_snow = seen & {PrecipType.RAIN, PrecipType.SNOW}
    if PrecipType.MIXED in seen or rain_and_snow == {PrecipType.RAIN, PrecipType.SNOW}:
        # Смешанные осадки рядом с дождём или снегом остаются смешанными, а вот град
        # рядом с ними вида не образует: это уже «осадки неизвестного вида» (P7).
        other = seen - {PrecipType.MIXED, PrecipType.RAIN, PrecipType.SNOW}
        return PrecipType.UNKNOWN if other else PrecipType.MIXED
    if len(seen) == 1:
        return seen.pop()
    return PrecipType.UNKNOWN


class SeriesKind(str, Enum):
    """Происхождение ряда: архив наблюдений, прогноз или склейка (FR-10)."""

    ARCHIVE = "archive"
    FORECAST = "forecast"
    MERGED = "merged"


def to_utc(value: datetime) -> datetime:
    """Привести момент к UTC; время без зоны — ошибка (FR-06: внутри системы только UTC)."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise SeriesError(
            "время без зоны: нужен tz-aware datetime (ISO-8601 с зоной IANA), "
            "внутренний ряд ведётся в UTC (FR-06)"
        )
    return value.astimezone(timezone.utc)


def hour_key(value: datetime) -> datetime:
    """Ключ часа: момент, приведённый к UTC и усечённый до начала часа."""
    return to_utc(value).replace(minute=0, second=0, microsecond=0)


def _check_range(value: float | None, low: float, high: float, name: str, hint: str) -> None:
    if value is None:
        return
    if not low <= value <= high:
        raise SeriesError(f"{name} = {value!r} вне диапазона {low}…{high}: {hint}")


def _check_non_negative(value: float | None, name: str, hint: str) -> None:
    if value is None:
        return
    if value < 0.0:
        raise SeriesError(f"{name} = {value!r} отрицательно: {hint}")


@dataclass(frozen=True)
class HourlyPoint:
    """Метеоданные одного часа: время в UTC, величины в СИ (FR-06, FR-07).

    Обязательно только время: любая величина может быть ``None`` — это пропуск
    измерения, а не ноль (P7). Облачность — доля 0…1, осадки — кг/м²
    (1 кг/м² ≡ 1 мм слоя воды), ветер — м/с, высота снега — м.
    """

    time_utc: datetime
    temp_c: float | None = None
    wind_ms: float | None = None
    cloud_fraction: float | None = None
    precip_kg_m2: float | None = None
    precip_type: PrecipType | None = None
    snow_depth_m: float | None = None
    snowfall_kg_m2: float | None = None
    # Опциональные величины (FR-07): используются, если источник их даёт.
    humidity_fraction: float | None = None
    pressure_hpa: float | None = None
    shortwave_w_m2: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "time_utc", to_utc(self.time_utc))
        _check_range(
            self.cloud_fraction, 0.0, 1.0, "cloud_fraction",
            "облачность — доля 0…1, а не проценты (FR-06)",
        )
        _check_range(
            self.humidity_fraction, 0.0, 1.0, "humidity_fraction",
            "влажность — доля 0…1, а не проценты (FR-06)",
        )
        _check_non_negative(self.wind_ms, "wind_ms", "ветер — м/с, а не км/ч или mph")
        _check_non_negative(self.precip_kg_m2, "precip_kg_m2", "осадки — кг/м² (≡ мм)")
        _check_non_negative(self.snowfall_kg_m2, "snowfall_kg_m2", "снег — кг/м²")
        _check_non_negative(self.snow_depth_m, "snow_depth_m", "высота снега — м, а не см")
        _check_non_negative(self.shortwave_w_m2, "shortwave_w_m2", "радиация — Вт/м²")

    @property
    def has_temp(self) -> bool:
        """Есть ли ключевая величина часа — без ``temp_c`` шаг модели помечается пропуском."""
        return self.temp_c is not None

    @property
    def precipitation_flag(self) -> bool:
        """Были ли осадки в этот час (по типу или по массе)."""
        if self.precip_type is not None and self.precip_type is not PrecipType.NONE:
            return True
        return self.precip_kg_m2 is not None and self.precip_kg_m2 > 0.0

    def to_forcing(self) -> Forcing:
        """Преобразовать час ряда в :class:`~icewizard.models.base.Forcing` для ядра (FR-12).

        В ядро идёт только то, что нужно моделям: метеовеличины часа и всё, что
        относится к снегу, — тип осадков (``precip_type``) и измеренная высота
        покрова (``snow_depth_m``, у rp5 — ``sss``), из которых модель снега считает
        массу слоя (FR-19…FR-22).
        """
        return Forcing(
            temp_c=self.temp_c,
            wind_ms=self.wind_ms,
            cloud_fraction=self.cloud_fraction,
            shortwave_w_m2=self.shortwave_w_m2,
            snowfall_kg_m2=self.snowfall_kg_m2,
            precip_kg_m2=self.precip_kg_m2,
            precip_type=self.precip_type,
            snow_depth_m=self.snow_depth_m,
        )


def _normalize_points(points: Iterable[HourlyPoint]) -> tuple[HourlyPoint, ...]:
    """Отсортировать часы и запретить дубликаты (два значения на один час — ошибка данных)."""
    ordered = sorted(points, key=lambda point: point.time_utc)
    seen: set[datetime] = set()
    for point in ordered:
        key = hour_key(point.time_utc)
        if key in seen:
            raise SeriesError(
                f"два значения на один час {key.isoformat()}: ряд одного источника "
                "не должен дублировать часы (FR-06)"
            )
        seen.add(key)
    return tuple(ordered)


@dataclass(frozen=True)
class HourlySeries:
    """Непрерывный по смыслу часовой ряд в СИ с временем в UTC (FR-06, FR-10).

    ``source`` — атрибуция источника для отчёта (FR-37), ``source_short`` — та же
    атрибуция без точки данных: её печатает сводка отчёта, один раз на источник
    (ICE-91), потому что точка у каждого водоёма своя (FR-03) и в общей подписи
    повторялась бы столько раз, сколько водоёмов в прогоне. ``kind`` — архив это,
    прогноз или склейка, ``seams`` — часы стыка архива и прогноза. Ряд не
    заполняет пропуски: отсутствующие часы и часы без температуры видны через
    :attr:`gap_hours` и уменьшают :attr:`coverage`.
    """

    points: tuple[HourlyPoint, ...] = ()
    source: str = "неизвестный источник"
    #: Имя источника, лицензия и условия — без точки данных (FR-37, ICE-91).
    #: Пусто — источник короткой подписи не дал: сводка отчёта печатает полную.
    source_short: str = ""
    kind: SeriesKind = SeriesKind.ARCHIVE
    seams: frozenset[datetime] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "points", _normalize_points(self.points))
        object.__setattr__(self, "seams", frozenset(hour_key(item) for item in self.seams))

    @classmethod
    def from_points(
        cls,
        points: Iterable[HourlyPoint],
        *,
        source: str,
        kind: SeriesKind = SeriesKind.ARCHIVE,
        seams: Iterable[datetime] = (),
        source_short: str = "",
    ) -> HourlySeries:
        """Собрать ряд из точек: ``source`` и ``kind`` обязательны (атрибуция, FR-37).

        ``source_short`` — та же атрибуция без точки данных: источник передаёт её
        из :class:`~icewizard.providers.attribution.Attribution` (ICE-91).
        """
        return cls(
            points=tuple(points),
            source=source,
            source_short=source_short,
            kind=kind,
            seams=frozenset(seams),
        )

    @property
    def hours(self) -> int:
        """Сколько часов реально есть в ряду."""
        return len(self.points)

    @property
    def is_empty(self) -> bool:
        """Пустой ряд (данных нет вовсе)."""
        return not self.points

    @property
    def first_utc(self) -> datetime | None:
        """Первый час ряда, UTC."""
        return self.points[0].time_utc if self.points else None

    @property
    def last_utc(self) -> datetime | None:
        """Последний час ряда, UTC."""
        return self.points[-1].time_utc if self.points else None

    @property
    def span_hours(self) -> int:
        """Длина интервала ряда в часах, включая отсутствующие часы."""
        if not self.points:
            return 0
        first, last = self.points[0].time_utc, self.points[-1].time_utc
        return int((last - first) / HOUR) + 1

    @property
    def expected_hours(self) -> tuple[datetime, ...]:
        """Все часы интервала ряда (сетка с шагом 1 ч) — включая пропущенные."""
        if not self.points:
            return ()
        first = self.points[0].time_utc
        return tuple(first + HOUR * step for step in range(self.span_hours))

    @property
    def missing_hours(self) -> int:
        """Сколько часов интервала отсутствует в ряду (разрыв)."""
        return self.span_hours - len(self.points)

    @property
    def no_temp_hours(self) -> int:
        """Сколько часов есть, но без температуры (шаг модели будет пропущен, P7)."""
        return sum(1 for point in self.points if not point.has_temp)

    @property
    def unusable_hours(self) -> int:
        """Часы, непригодные для расчёта: отсутствующие плюс без температуры."""
        return self.missing_hours + self.no_temp_hours

    @property
    def coverage(self) -> float:
        """Доля часов интервала, пригодных для расчёта (``data.min_coverage``)."""
        if self.span_hours == 0:
            return 0.0
        return 1.0 - self.unusable_hours / self.span_hours

    def coverage_ok(self, min_coverage: float) -> bool:
        """Хватает ли данных для доверия к ряду (FR-11, ``data.min_coverage``)."""
        return self.coverage >= min_coverage

    @property
    def gap_hours(self) -> tuple[datetime, ...]:
        """Часы разрыва: отсутствующие в ряду или без температуры (FR-10, P7)."""
        have = {point.time_utc for point in self.points if point.has_temp}
        return tuple(item for item in self.expected_hours if item not in have)

    @property
    def seam_count(self) -> int:
        """Сколько часов ряда пришло из прогноза на стыке с архивом (FR-10)."""
        return len(self.seams)

    @property
    def summary(self) -> str:
        """Короткая сводка для лога и отчёта (атрибуция + объём + покрытие)."""
        if self.is_empty:
            return f"{self.source} ({self.kind.value}): данных нет"
        return (
            f"{self.source} ({self.kind.value}): {self.hours} ч, "
            f"покрытие {self.coverage:.1%}, стыков {self.seam_count}"
        )

    def point_at(self, moment: datetime) -> HourlyPoint | None:
        """Час ряда по моменту времени (с точностью до часа, UTC), ``None`` — нет такого часа."""
        key = hour_key(moment)
        for point in self.points:
            if point.time_utc == key:
                return point
            if point.time_utc > key:
                break
        return None

    def window(self, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Часть ряда за интервал ``[t_from, t_to]`` включительно (атрибуция сохраняется)."""
        start, end = hour_key(t_from), hour_key(t_to)
        if end < start:
            raise SeriesError(
                f"конец интервала {end.isoformat()} раньше начала {start.isoformat()}"
            )
        points = tuple(point for point in self.points if start <= point.time_utc <= end)
        seams = frozenset(item for item in self.seams if start <= item <= end)
        return HourlySeries(
            points=points,
            source=self.source,
            source_short=self.source_short,
            kind=self.kind,
            seams=seams,
        )

    def to_forcing(self) -> tuple[Forcing, ...]:
        """Весь ряд как вход ядра расчёта (:func:`icewizard.state.integrate`, FR-12)."""
        return tuple(point.to_forcing() for point in self.points)


def merge_series(archive: HourlySeries, forecast: HourlySeries) -> HourlySeries:
    """Склеить архив и прогноз в один часовой ряд по правилу FR-10.

    Архив важнее прогноза: часы, которые есть в архиве, берутся из архива даже
    тогда, когда прогноз их тоже покрывает (перекрытие решается в пользу
    наблюдений). Прогноз дополняет ряд там, где архива нет. Разрывы не
    заполняются молча: часы, которых нет ни в архиве, ни в прогнозе, остаются
    отсутствующими и видны через :attr:`HourlySeries.gap_hours`. Часы перехода
    ряда «прогноз → архив» и «архив → прогноз» помечаются стыком — ``seam``
    (FR-10), поэтому их не больше двух: прогноз не может быть «размазан» по архиву.
    """
    source = f"{archive.source} + {forecast.source}"
    # Короткая подпись склейки — из подписей слагаемых, без пустых частей (ICE-91):
    # источниками склейка уже не называется, но и «имя без имени» здесь не годится.
    source_short = " + ".join(
        item for item in (archive.source_short, forecast.source_short) if item
    )
    if archive.is_empty or forecast.is_empty:
        donor = forecast if archive.is_empty else archive
        return HourlySeries(
            points=donor.points,
            source=source,
            source_short=source_short,
            kind=SeriesKind.MERGED,
            seams=donor.seams,
        )

    archive_hours = {point.time_utc for point in archive.points}
    forecast_only = tuple(point for point in forecast.points if point.time_utc not in archive_hours)
    archive_start, archive_end = archive.points[0].time_utc, archive.points[-1].time_utc
    earlier = [point.time_utc for point in forecast_only if point.time_utc < archive_start]
    later = [point.time_utc for point in forecast_only if point.time_utc > archive_end]
    seams = {max(earlier)} if earlier else set()
    if later:
        seams.add(min(later))
    return HourlySeries(
        points=archive.points + forecast_only,
        source=source,
        source_short=source_short,
        kind=SeriesKind.MERGED,
        seams=frozenset(seams),
    )


@dataclass(frozen=True)
class ProviderPoint:
    """Точка запроса данных: станция архива и/или координаты (FR-03).

    Архив привязан к метеостанции (``station_code``), прогноз — к населённому
    пункту (``settlement``) или к координатам; это могут быть разные точки, и в
    конфиге они задаются раздельно, поэтому не смешиваются и здесь.
    """

    station_code: str | None = None
    settlement: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    def __post_init__(self) -> None:
        _check_range(self.latitude, -90.0, 90.0, "latitude", "широта — градусы −90…90 (FR-05)")
        _check_range(self.longitude, -180.0, 180.0, "longitude", "долгота — градусы −180…180")
        has_coordinates = self.latitude is not None and self.longitude is not None
        if self.station_code is None and self.settlement is None and not has_coordinates:
            raise SeriesError(
                "точка не задана: нужен station_code, settlement или обе координаты (FR-03)"
            )

    @property
    def label(self) -> str:
        """Читаемое имя точки для отчёта и лога."""
        parts: list[str] = []
        if self.settlement is not None:
            parts.append(self.settlement)
        if self.station_code is not None:
            parts.append(f"ВМО {self.station_code}")
        if self.latitude is not None and self.longitude is not None:
            parts.append(f"{self.latitude:.4f}, {self.longitude:.4f}")
        return ", ".join(parts)


@runtime_checkable
class WeatherProvider(Protocol):
    """Единый интерфейс источника погодных данных (FR-06).

    Реализация обязана: отдать ряд в СИ и UTC, сама агрегировать своё разрешение
    (10-минутные сводки rp5 → час), не подменять пропуски нулями (P7) и сохранить
    атрибуцию источника в :attr:`HourlySeries.source` (FR-37). Ошибки сети,
    лимитов и разбора источника — :class:`ProviderError` (FR-35, код возврата 3).
    """

    id: str
    """Идентификатор из конфига (``providers[].id``)."""

    type: str
    """Тип источника из реестра провайдеров (``providers[].type``)."""

    attribution: str
    """Строка атрибуции для отчёта: имя источника, лицензия и ссылка (FR-37).

    Точка данных в неё входит у источников, чей ряд её несёт (:attr:`HourlySeries.source`):
    отчёт печатает её в карточке водоёма, а лицензию — сводкой без точки, и в ряд
    источник кладёт её же как :attr:`HourlySeries.source_short` (ICE-91).
    """

    def fetch_archive(
        self, point: ProviderPoint, t_from: datetime, t_to: datetime
    ) -> HourlySeries:
        """Архив фактических наблюдений за интервал ``[t_from, t_to]`` в СИ и UTC."""
        ...

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз на ``hours`` часов вперёд от текущего момента, в СИ и UTC."""
        ...
