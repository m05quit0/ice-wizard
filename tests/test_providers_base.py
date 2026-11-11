"""Проверки единого ряда провайдеров: СИ + UTC, разрывы, стыки, покрытие (FR-06, FR-10).

Ряд — граница ввода системы, поэтому проверяется жёстко: время обязано быть
tz-aware и приводится к UTC, величины — только в СИ, пропуски не подменяются
нулём (P7), склейка архива и прогноза решается в пользу архива, а разрывы и
стыки видны флагами, а не «молчаливым» заполнением (FR-10).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from iceradar.models.base import Forcing
from iceradar.providers import (
    PROVIDER_REGISTRY,
    HourlyPoint,
    HourlySeries,
    PrecipType,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    UnknownProviderError,
    WeatherProvider,
    create_provider,
    merge_series,
)
from iceradar.state import integrate

UTC = timezone.utc
MOSCOW = timezone(timedelta(hours=3))
START = datetime(2024, 12, 1, tzinfo=UTC)


def _hour(index: int, temp_c: float | None = -10.0) -> HourlyPoint:
    """Час ряда от START с шагом 1 ч (по умолчанию морозный)."""
    return HourlyPoint(time_utc=START + timedelta(hours=index), temp_c=temp_c, wind_ms=3.0)


def _series(
    count: int, *, source: str = "тест", kind: SeriesKind = SeriesKind.ARCHIVE
) -> HourlySeries:
    """Ряд из ``count`` морозных часов подряд."""
    return HourlySeries.from_points(
        [_hour(index) for index in range(count)], source=source, kind=kind
    )


def test_naive_datetime_is_rejected() -> None:
    """Время без зоны — ошибка: внутри системы только UTC (FR-06)."""
    with pytest.raises(SeriesError, match="без зоны"):
        HourlyPoint(time_utc=datetime(2024, 12, 1, 12, 0))


def test_local_time_is_normalized_to_utc() -> None:
    """Локальное время источника приводится к UTC, момент сохраняется."""
    point = HourlyPoint(time_utc=datetime(2024, 12, 1, 12, 0, tzinfo=MOSCOW))
    assert point.time_utc == datetime(2024, 12, 1, 9, 0, tzinfo=UTC)
    assert point.time_utc.tzinfo is UTC


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cloud_fraction", 60.0),
        ("cloud_fraction", -0.1),
        ("humidity_fraction", 85.0),
        ("wind_ms", -1.0),
        ("precip_kg_m2", -0.2),
        ("snowfall_kg_m2", -1.0),
        ("snow_depth_m", -0.01),
        ("shortwave_w_m2", -5.0),
    ],
)
def test_out_of_range_values_are_rejected(field: str, value: float) -> None:
    """Величины вне диапазона СИ отсекаются на границе ввода (ловушка единиц)."""
    out_of_range: dict[str, Any] = {field: value}
    with pytest.raises(SeriesError, match=field):
        HourlyPoint(time_utc=START, **out_of_range)


def test_gap_is_none_not_zero() -> None:
    """Пропуск — это ``None``, а не ноль: час без температуры непригоден (P7)."""
    point = HourlyPoint(time_utc=START)
    assert point.temp_c is None
    assert not point.has_temp
    assert point.to_forcing().temp_c is None


def test_precipitation_flag_uses_type_and_mass() -> None:
    """Осадки определяются и по типу, и по массе (FR-07, FR-20)."""
    assert HourlyPoint(time_utc=START, precip_type=PrecipType.SNOW).precipitation_flag
    assert HourlyPoint(time_utc=START, precip_kg_m2=0.4).precipitation_flag
    dry = HourlyPoint(time_utc=START, precip_type=PrecipType.NONE, precip_kg_m2=0.0)
    assert not dry.precipitation_flag
    assert not HourlyPoint(time_utc=START).precipitation_flag


def test_forcing_carries_snow_data() -> None:
    """В ядро уходят данные снега: тип осадков и высота покрова (FR-19…FR-22)."""
    point = HourlyPoint(
        time_utc=START,
        temp_c=-3.0,
        precip_kg_m2=1.2,
        precip_type=PrecipType.SNOW,
        snowfall_kg_m2=1.2,
        snow_depth_m=0.14,
    )
    forcing = point.to_forcing()
    assert forcing.precip_type is PrecipType.SNOW
    assert forcing.snowfall_kg_m2 == pytest.approx(1.2)
    assert forcing.snow_depth_m == pytest.approx(0.14)
    missing = HourlyPoint(time_utc=START, temp_c=-3.0).to_forcing()
    assert missing.precip_type is None
    assert missing.snow_depth_m is None


def test_series_is_sorted_and_items_become_utc() -> None:
    """Ряд сортируется по времени независимо от порядка точек у источника."""
    points = [
        HourlyPoint(time_utc=START + timedelta(hours=2), temp_c=-5.0),
        HourlyPoint(time_utc=START, temp_c=-15.0),
        HourlyPoint(time_utc=START + timedelta(hours=1), temp_c=-10.0),
    ]
    series = HourlySeries.from_points(points, source="тест")
    assert [point.temp_c for point in series.points] == [-15.0, -10.0, -5.0]
    assert series.first_utc == START
    assert series.last_utc == START + timedelta(hours=2)
    assert series.hours == 3
    assert series.span_hours == 3
    assert series.missing_hours == 0


def test_two_values_for_same_hour_are_rejected() -> None:
    """Два значения на один час — ошибка данных, а не «последний победил»."""
    with pytest.raises(SeriesError, match="два значения"):
        HourlySeries.from_points([_hour(0), _hour(0, temp_c=-11.0)], source="тест")


def test_missing_hours_and_coverage() -> None:
    """Разрыв уменьшает покрытие и виден в ``gap_hours`` (FR-11)."""
    series = HourlySeries.from_points([_hour(0), _hour(1), _hour(3)], source="тест")
    assert series.span_hours == 4
    assert series.missing_hours == 1
    assert series.no_temp_hours == 0
    assert series.unusable_hours == 1
    assert series.coverage == pytest.approx(0.75)
    assert series.coverage_ok(0.7)
    assert not series.coverage_ok(0.9)
    assert series.gap_hours == (START + timedelta(hours=2),)


def test_hour_without_temperature_counts_as_gap() -> None:
    """Час без температуры — такой же разрыв, как отсутствующий час (P7)."""
    series = HourlySeries.from_points([_hour(0), _hour(1, temp_c=None), _hour(2)], source="тест")
    assert series.hours == 3
    assert series.missing_hours == 0
    assert series.no_temp_hours == 1
    assert series.coverage == pytest.approx(2.0 / 3.0)
    assert series.gap_hours == (START + timedelta(hours=1),)


def test_empty_series_reports_no_data() -> None:
    """Пустой ряд: покрытие 0.0, часов нет, сводка это сообщает."""
    series = HourlySeries.from_points([], source="тест", kind=SeriesKind.FORECAST)
    assert series.is_empty
    assert series.span_hours == 0
    assert series.coverage == 0.0
    assert series.first_utc is None
    assert series.expected_hours == ()
    assert series.gap_hours == ()
    assert "данных нет" in series.summary


def test_point_at_and_window() -> None:
    """Выборка часа и интервала сохраняет атрибуцию источника."""
    series = _series(10, source="rp5")
    assert series.point_at(START + timedelta(hours=3, minutes=20)) is not None
    assert series.point_at(START - timedelta(hours=1)) is None
    window = series.window(START + timedelta(hours=2), START + timedelta(hours=4))
    assert window.hours == 3
    assert window.source == "rp5"
    assert window.first_utc == START + timedelta(hours=2)
    with pytest.raises(SeriesError, match="раньше начала"):
        series.window(START + timedelta(hours=5), START)


def _archive(count: int, temp_c: float = -20.0) -> HourlySeries:
    """Архив наблюдений: ``count`` часов подряд от START."""
    return HourlySeries.from_points(
        [HourlyPoint(time_utc=START + timedelta(hours=i), temp_c=temp_c) for i in range(count)],
        source="rp5",
        kind=SeriesKind.ARCHIVE,
    )


def _forecast(offsets: list[int], temp_c: float = -5.0) -> HourlySeries:
    """Прогноз в указанные часы от START."""
    return HourlySeries.from_points(
        [HourlyPoint(time_utc=START + timedelta(hours=i), temp_c=temp_c) for i in offsets],
        source="met-no",
        kind=SeriesKind.FORECAST,
    )


def test_merge_prefers_archive_on_overlap() -> None:
    """Перекрытие решается в пользу наблюдений: часы архива прогноз не перебивает (FR-10)."""
    merged = merge_series(_archive(4), _forecast([2, 3, 4, 5]))
    assert merged.kind is SeriesKind.MERGED
    assert merged.source == "rp5 + met-no"
    assert merged.span_hours == 6
    assert [point.temp_c for point in merged.points] == [-20.0] * 4 + [-5.0] * 2
    assert merged.seams == frozenset({START + timedelta(hours=4)})
    assert merged.seam_count == 1
    assert merged.coverage == pytest.approx(1.0)


def test_merge_marks_gap_instead_of_filling_it() -> None:
    """Разрыв между архивом и прогнозом не заполняется: часы помечены разрывом (FR-10)."""
    merged = merge_series(_archive(4), _forecast([6, 7], temp_c=-3.0))
    assert merged.hours == 6
    assert merged.span_hours == 8
    assert merged.gap_hours == (START + timedelta(hours=4), START + timedelta(hours=5))
    assert merged.coverage == pytest.approx(0.75)
    assert merged.seams == frozenset({START + timedelta(hours=6)})


def test_merge_marks_seam_before_archive_start() -> None:
    """Прогноз может покрывать часы до архива; стык помечается на переходе к архиву."""
    merged = merge_series(_archive(3), _forecast([-3, -2, -1], temp_c=-8.0))
    assert merged.first_utc == START - timedelta(hours=3)
    assert merged.span_hours == 6
    assert merged.missing_hours == 0
    assert [point.temp_c for point in merged.points] == [-8.0] * 3 + [-20.0] * 3
    assert merged.seams == frozenset({START - timedelta(hours=1)})


def test_merge_with_empty_side_keeps_the_other() -> None:
    """Пустая сторона не мешает: ряд остаётся, но помечен как склейка (FR-10)."""
    empty = HourlySeries.from_points([], source="met-no", kind=SeriesKind.FORECAST)
    merged = merge_series(_archive(3), empty)
    assert merged.hours == 3
    assert merged.kind is SeriesKind.MERGED
    assert merged.source == "rp5 + met-no"
    both_empty = merge_series(empty, empty)
    assert both_empty.is_empty
    assert both_empty.seams == frozenset()


def test_provider_point_requires_identifier() -> None:
    """Точка без станции, пункта и координат бессмысленна (FR-03)."""
    with pytest.raises(SeriesError, match="точка не задана"):
        ProviderPoint()
    assert ProviderPoint(station_code="27612").station_code == "27612"
    assert ProviderPoint(latitude=55.75583, longitude=37.61778).latitude == pytest.approx(55.75583)


def test_provider_point_validates_coordinates() -> None:
    """Координаты вне диапазона — ошибка конфига (FR-05)."""
    with pytest.raises(SeriesError, match="latitude"):
        ProviderPoint(latitude=95.0, longitude=37.0)
    with pytest.raises(SeriesError, match="longitude"):
        ProviderPoint(latitude=55.0, longitude=200.0)


def test_provider_point_label_is_readable() -> None:
    """Подпись точки — для атрибуции в отчёте (FR-37)."""
    point = ProviderPoint(station_code="27612", settlement="Москва (ВДНХ)",
                          latitude=55.75583, longitude=37.61778)
    assert "Москва (ВДНХ)" in point.label
    assert "ВМО 27612" in point.label
    assert "55.7558" in point.label


class _FakeProvider:
    """Тестовый источник: проверяет, что протокол FR-06 реализуется и реестр работает."""

    def __init__(self, id: str, station_code: str | None = None) -> None:
        self.id = id
        self.type = "fake"
        self.attribution = "тестовый источник (CC0)"
        self.station_code = station_code

    def fetch_archive(
        self, point: ProviderPoint, t_from: datetime, t_to: datetime
    ) -> HourlySeries:
        hours = int((t_to - t_from).total_seconds() // 3600) + 1
        return HourlySeries.from_points(
            [HourlyPoint(time_utc=t_from + timedelta(hours=i), temp_c=-12.0) for i in range(hours)],
            source=self.attribution,
            kind=SeriesKind.ARCHIVE,
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        return HourlySeries.from_points(
            [
                HourlyPoint(time_utc=START + timedelta(hours=10 + i), temp_c=-4.0)
                for i in range(hours)
            ],
            source=self.attribution,
            kind=SeriesKind.FORECAST,
        )


def test_unknown_provider_type_is_reported() -> None:
    """Неизвестный ``providers[].type`` — ошибка с подсказкой (FR-03, FR-05)."""
    with pytest.raises(UnknownProviderError, match="неизвестный тип провайдера"):
        create_provider("такого-нет")


def test_provider_registry_creates_by_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """Реестр выбирает источник по строке типа, без ветвлений в вызывающем коде (NFR-10)."""
    monkeypatch.setitem(PROVIDER_REGISTRY, "fake", _FakeProvider)
    provider = create_provider("fake", id="fake-1", station_code="27612")
    assert provider.id == "fake-1"
    assert provider.attribution
    assert isinstance(provider, WeatherProvider)

    archive = provider.fetch_archive(
        ProviderPoint(station_code="27612"), START, START + timedelta(hours=2)
    )
    assert archive.kind is SeriesKind.ARCHIVE
    assert archive.hours == 3
    forecast = provider.fetch_forecast(ProviderPoint(settlement="Москва"), 2)
    assert forecast.kind is SeriesKind.FORECAST
    assert forecast.hours == 2

    merged = merge_series(archive, forecast)
    assert merged.kind is SeriesKind.MERGED
    assert merged.source == "тестовый источник (CC0) + тестовый источник (CC0)"


def test_series_bridges_to_integrator() -> None:
    """Ряд отдаётся в ядро как :class:`Forcing` и даёт рост льда (FR-12)."""
    series = _series(24, source="rp5")
    forcing = series.to_forcing()
    assert len(forcing) == 24
    assert all(isinstance(item, Forcing) for item in forcing)
    assert series.summary.startswith("rp5")
    result = integrate(forcing, model="energy")
    assert result.steps == 24
    assert result.coverage == pytest.approx(1.0)
    assert result.h_ice_m > 0.0
