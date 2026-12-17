"""Проверки данных отчёта и его форматов (1.8.F шаг 7, FR-27…FR-38).

Отчёт — это последний шаг конвейера: он берёт строки ранжирования (ICE-42),
добавляет к ним паспорт локации, суточную траекторию толщины, снег, температуру
и ATDD по тому же ряду, что видела модель, и обязан назвать источники данных
(FR-37) и предупредить о природе расчёта (FR-38). Проверки идут на настоящих
состояниях интегратора: подмена входа выдуманными числами скрыла бы рассинхрон
ряда данных и ряда состояний.

Вторая половина файла проверяет рендереры (FR-30): консоль 1.10, ``md``, ``csv``
и ``json`` — по одному содержанию в четырёх видах. Отдельно проверяется, что
пропуск не становится нулём ни в одном из них (P7).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

import pytest
from icewizard import __version__
from icewizard.config import tz_database_available
from icewizard.models import PRESET_MODELS
from icewizard.models.base import IceState, PrecipType
from icewizard.providers import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import (
    EXCLUSION_NO_DATA,
    WARNING_MELT_24H,
    Ranking,
    RankingEntry,
    RankingInput,
    RankingNote,
    RankingParams,
    RankingStatus,
    RankingThresholds,
    rank_locations,
)
from icewizard.report import (
    CORRIDOR_NOTE,
    DASH,
    DEFAULT_FORMAT,
    DISCLAIMER,
    FILE_FORMATS,
    RENDERERS,
    SHORT_REASONS,
    DroppedLocation,
    LocationMeta,
    LocationReport,
    MeasurementRecord,
    ModelCorridor,
    Report,
    ReportError,
    as_local,
    build_location_report,
    build_report,
    cm_text,
    cm_value,
    day_columns,
    iso_moment,
    moment_pair,
    number_text,
    render,
    render_console,
    render_csv,
    render_json,
    render_markdown,
    report_dict,
    status_label,
    thresholds_line,
)
from icewizard.report.console import day_days, day_labels
from icewizard.report.csv_out import all_days, columns
from icewizard.report.markdown import day_table, map_links
from icewizard.report.ranking_chart import ranking_tables
from icewizard.snow import SnowParams
from icewizard.state import StateSeries, integrate
from icewizard.units import m_to_cm

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
ARCHIVE_HOURS = 72
FORECAST_HOURS = 48
GENERATED = datetime(2025, 1, 4, 6, tzinfo=UTC)
MOSCOW = "Europe/Moscow"

ATTRIBUTION = "rp5.ru, станция ВМО 27612 — данные ООО «Расписание Погоды»"
FORECAST_ATTRIBUTION = "Open-Meteo.com — CC BY 4.0 (ссылка на источник обязательна)"
INITIAL = "замер 2024-12-01 (8 см)"
POINT = "станция ВМО 27612"
#: Координаты и средняя глубина водоёма теста (FR-02): карточка печатает их
#: пунктами, а точка данных (:data:`POINT`) остаётся станцией источника (FR-03).
LAT = 56.20000
LON = 36.95000
DEPTH_M = 6.5
#: Адреса карт по координатам водоёма (FR-02) — те, на которые ведут подписи пункта.
#: Собраны здесь буквально, а не вызовом :func:`map_links`: иначе проверка ссылок
#: повторяла бы код ссылок и не заметила бы, что адрес уехал. Порядок величин у
#: сервисов разный: у Яндекса ``pt`` — долгота, потом широта; у OSM ``mlat``/``mlon``.
YANDEX_URL = f"https://yandex.ru/maps/?pt={LON:.5f},{LAT:.5f}&z=15&l=map"
OSM_URL = (
    f"https://www.openstreetmap.org/?mlat={LAT:.5f}&mlon={LON:.5f}"
    f"#map=15/{LAT:.5f}/{LON:.5f}"
)
#: Короткая подпись архива (ICE-91): та же лицензия, но без точки данных — точка у
#: каждого водоёма своя (FR-03), и её называет сводка отчёта, а не сама подпись.
SOURCE_SHORT = "rp5.ru — данные ООО «Расписание Погоды»"
#: Сводка источников локации так, как её собирает конвейер: архив и прогноз (ICE-91).
SOURCE_SUMMARY = f"{SOURCE_SHORT}; {FORECAST_ATTRIBUTION}"
#: Сводка источников отчёта: строка на источник, точки данных прогона — при ней (FR-37).
REPORT_SOURCES = (f"{SOURCE_SUMMARY} (точки данных: {POINT})",)


def _hour(
    index: int,
    temp_c: float | None,
    snowfall_kg_m2: float = 0.0,
    precip_kg_m2: float | None = None,
    precip_type: PrecipType | None = None,
    wind_ms: float = 3.0,
) -> HourlyPoint:
    """Час ряда от :data:`START` с шагом 1 ч: 3 м/с и половина неба, как в 1.8.D.

    Осадки часа задаются парой «масса и вид» (ICE-87): каждую можно не задавать
    вовсе — тогда час просто не участвует ни в сумме, ни в свёртке видов суток.
    Ветер задаётся числом: он нужен тем проверкам, что заводят снос снега (1.8.E п.10).
    """
    return HourlyPoint(
        time_utc=START + timedelta(hours=index),
        temp_c=temp_c,
        wind_ms=wind_ms,
        cloud_fraction=0.5,
        snowfall_kg_m2=snowfall_kg_m2 if snowfall_kg_m2 > 0.0 else None,
        precip_kg_m2=precip_kg_m2,
        precip_type=precip_type,
    )


@dataclass(frozen=True)
class _Case:
    """Локация теста: что подаётся в ранжирование и как она описана в отчёте."""

    location_id: str = "senezh"
    name: str = "Озеро Сенеж"
    h_ice_m: float = 0.10
    temp_c: float = -10.0
    temps: Sequence[float | None] | None = None
    snow_kg_m2: float = 0.0
    #: Ветер ряда, м/с: им проверяется снос снега (1.8.E п.10), а по умолчанию он тише
    #: порога сноса, и снег лежит как лежал.
    wind_ms: float = 3.0
    #: Ведётся ли снос ветром (``snow.wind_blow``): пара к ветру ряда — сильный ветер при
    #: выключенном сносе не трогает снег, и это разные случаи, а не один (P7).
    wind_blow: bool = False
    #: Осадки всех часов локации одной парой: масса и вид (ICE-87). ``None`` —
    #: источник осадков не даёт вовсе, и сутки отчёта остаются без суммы (P7).
    precip_kg_m2: float | None = None
    precip_type: PrecipType | None = None
    hours: int = ARCHIVE_HOURS + FORECAST_HOURS
    min_ice_m: float = 0.07
    comfortable_ice_m: float = 0.10
    snow_max_m: float = 0.05
    hazards: tuple[str, ...] = ()
    forecast_from_hour: int | None = ARCHIVE_HOURS
    timezone: str = MOSCOW
    provider_id: str = "rp5"
    point: str = POINT
    lat: float | None = LAT
    lon: float | None = LON
    depth_m: float | None = DEPTH_M
    initial_state: str = INITIAL
    #: Хроника полевых замеров локации так, как её собирает конвейер (1.6, 1.10):
    #: отчёт называет все замеры, а не только задавший старт (P7).
    measurements: tuple[MeasurementRecord, ...] = ()
    #: Окно отчёта: по нему строится ось суток картинки и столбцов выгрузки
    #: (ICE-77, ICE-94). ``None`` — окно не названо, и ось идёт непрерывным рядом
    #: суток разбивки.
    window: tuple[datetime, datetime] | None = None

    def series(self) -> HourlySeries:
        """Ряд локации: часы от :data:`START` с постоянной температурой и снегом."""
        values = list(self.temps) if self.temps is not None else [self.temp_c] * self.hours
        return HourlySeries.from_points(
            [
                _hour(
                    index,
                    temp,
                    self.snow_kg_m2,
                    self.precip_kg_m2,
                    self.precip_type,
                    wind_ms=self.wind_ms,
                )
                for index, temp in enumerate(values)
            ],
            source=ATTRIBUTION,
            kind=SeriesKind.MERGED,
            seams=(START + timedelta(hours=ARCHIVE_HOURS),),
        )

    def snow_params(self) -> SnowParams:
        """Параметры снега локации — те же, что у конвейера (1.8.E): снос включён по слову."""
        return SnowParams(wind_blow=self.wind_blow)

    def rank_input(self) -> RankingInput:
        """Прогон локации так, как его собирает конвейер: ряд → интегратор → пороги."""
        series = self.series()
        states = integrate(
            series.to_forcing(),
            model="energy",
            init_state=IceState(h_ice_m=self.h_ice_m),
            snow=self.snow_params(),
        )
        return RankingInput(
            location_id=self.location_id,
            name=self.name,
            series=series,
            states=states,
            thresholds=RankingThresholds(
                min_ice_m=self.min_ice_m,
                comfortable_ice_m=self.comfortable_ice_m,
                snow_max_m=self.snow_max_m,
            ),
            hazards=self.hazards,
            forecast_from=(
                None
                if self.forecast_from_hour is None
                else START + timedelta(hours=self.forecast_from_hour)
            ),
            timezone=self.timezone,
        )

    def meta(self) -> LocationMeta:
        """Паспорт локации: провайдер, точка, место, атрибуция и старт (FR-32, FR-37)."""
        return LocationMeta(
            location_id=self.location_id,
            name=self.name,
            timezone=self.timezone,
            provider_id=self.provider_id,
            provider_type="rp5",
            point=self.point,
            lat=self.lat,
            lon=self.lon,
            depth_m=self.depth_m,
            archive_attribution=ATTRIBUTION,
            forecast_attribution=FORECAST_ATTRIBUTION,
            source_summary=SOURCE_SUMMARY,
            initial_state=self.initial_state,
        )


def _presets(case: _Case) -> dict[str, StateSeries]:
    """Ряды пресетов по тому же ряду и тому же старту, что ядро теста (ICE-50).

    Конвейер делает ровно это: те же данные, то же начальное состояние, та же
    снеговая ветвь — меняется только модель. Разойдись входы, и «коридор»
    показывал бы разницу входов, а не разницу моделей.
    """
    series = case.series()
    return {
        name: integrate(
            series.to_forcing(),
            model=name,
            init_state=IceState(h_ice_m=case.h_ice_m),
            snow=case.snow_params(),
        )
        for name in PRESET_MODELS
    }


def _report(
    cases: Sequence[_Case],
    *,
    params: RankingParams | None = None,
    generated_at: datetime = GENERATED,
    corridor: bool = False,
) -> Report:
    """Полный шаг отчёта: ранжирование → подробности → сборка (шаги 6 и 7 конвейера).

    ``corridor=True`` добавляет к подробностям ряды пресетов — так же, как это
    делает конвейер (ICE-50); по умолчанию коридора нет, и большинство проверок
    остаётся про сам отчёт. Хроника замеров и окно отчёта берутся из самой
    локации проверки: конвейер передаёт их теми же аргументами (1.6, ICE-94).
    """
    inputs = [case.rank_input() for case in cases]
    ranking = rank_locations(inputs, params=params)
    by_id = {item.location_id: item for item in inputs}
    details = {}
    for entry in ranking.entries:
        case = next(case for case in cases if case.location_id == entry.location_id)
        item = by_id[case.location_id]
        details[case.location_id] = build_location_report(
            case.meta(),
            series=item.series,
            states=item.states,
            entry=entry,
            forecast_from=item.forecast_from,
            corridor_states=_presets(case) if corridor else None,
            measurements=case.measurements,
            report_start=None if case.window is None else case.window[0],
            report_end=None if case.window is None else case.window[1],
        )
    return build_report(
        generated_at=generated_at,
        model="energy",
        step_seconds=3600.0,
        ranking=ranking,
        thresholds=RankingThresholds(),
        details=details,
        model_params={"h_bulk_w_m2k": 2.0},
    )


def _single(case: _Case | None = None) -> Report:
    """Отчёт по одной локации — случай, который проверяет большинство тестов."""
    return _report([case or _Case()])


def _entry(location_id: str = "lake", rank: int | None = None) -> RankingEntry:
    """Готовая строка ранжирования: для проверок, где ряд не нужен вовсе."""
    return RankingEntry(
        location_id=location_id,
        name=f"Озеро {location_id}",
        status=RankingStatus.OK,
        h_ice_m=0.10,
        target_index=0,
        target_time=START,
        rank=rank,
    )


def _raw_report(thresholds: RankingThresholds, locations: tuple[LocationReport, ...]) -> Report:
    """Собрать отчёт напрямую, минуя ранжирование, — для проверки самой сборки."""
    return Report(
        generated_at=GENERATED,
        model="energy",
        step_seconds=3600.0,
        thresholds=thresholds,
        locations=locations,
    )


# --- Сборка отчёта (FR-27, 1.10) ----------------------------------------------


def test_report_keeps_ranking_order() -> None:
    """Порядок отчёта — порядок ранжирования: рейтинг по FR-26, затем строки без данных (1.10)."""
    report = _report(
        [
            _Case(location_id="blank", name="Озеро Пустое", hours=0),
            _Case(location_id="thick", name="Озеро Толстое", h_ice_m=0.20),
            _Case(location_id="mid", name="Озеро Среднее", h_ice_m=0.12),
        ]
    )
    assert [item.location_id for item in report.ranked] == ["thick", "mid"]
    assert [item.location_id for item in report.excluded] == ["blank"]
    assert [item.location_id for item in report.locations] == ["thick", "mid", "blank"]
    assert [item.entry.rank for item in report.ranked] == [1, 2]
    assert report.best is not None and report.best.location_id == "thick"
    assert report.ranked[1].rank_text == "2"
    assert report.excluded[0].rank_text == DASH


def test_details_follow_the_ranking_order() -> None:
    """Тело отчёта идёт в порядке рейтинга: сперва места подряд, затем строки без данных (1.10).

    По карточкам читатель сверяет отчёт с рейтингом, поэтому порядок у них общий: «1.»
    стоит первым, дальше по местам, а строки без данных — в конце и в порядке конфига.
    Один порядок на все каналы задаёт :class:`Report`, и вёрстка его не пересобирает
    (P2) — иначе на картинке места шли бы одним порядком, а в тексте другим.
    """
    report = _report(
        [
            _Case(location_id="blank", name="Озеро Пустое", hours=0),
            _Case(location_id="thick", name="Озеро Толстое", h_ice_m=0.20),
            _Case(location_id="mid", name="Озеро Среднее", h_ice_m=0.12),
        ]
    )
    headings = [line for line in render_markdown(report).splitlines() if line.startswith("### ")]
    assert headings == [
        "### 1. Озеро Толстое (`thick`)",
        "### 2. Озеро Среднее (`mid`)",
        "### Озеро Пустое (`blank`) — нет данных",
    ]
    # Тот же порядок, что у строк отчёта: тело не переставляет и не сортирует их само.
    assert headings == [
        f"### {item.rank_text}. {item.name} (`{item.location_id}`)"
        if item.entry.rank is not None
        else f"### {item.name} (`{item.location_id}`) — нет данных"
        for item in report.locations
    ]


def test_report_no_data_lines_are_named() -> None:
    """Раздел «НЕТ ДАННЫХ» называет локацию и повод целиком (FR-25, 1.10)."""
    report = _report([_Case(location_id="blank", name="Озеро X", hours=0)])
    entry = report.locations[0].entry
    assert entry.exclusion is not None
    line = report.no_data_lines[0]
    assert line == f"Озеро X — {entry.exclusion.text}"


def test_location_without_data_says_no_data_for_its_place() -> None:
    """В карточке у строки без места стоит «нет данных», а не номер (ICE-116).

    Номер обещал бы место в рейтинге, а его у такой строки нет: она стоит в
    отчёте ради повода, по которому считать нечего (FR-25), и подпись говорит
    об этом тем же словом, что и заголовок карточки.
    """
    report = _report([_Case(location_id="blank", name="Озеро X", hours=0)])
    assert "- **Место:** нет данных" in render_markdown(report)
    assert not report.locations[0].entry.is_ranked


def test_report_warning_lines_are_named() -> None:
    """Предупреждения FR-39 идут строками «имя: текст» (FR-32)."""
    report = _single(
        _Case(
            hours=24,
            forecast_from_hour=None,
            h_ice_m=0.085,
            min_ice_m=0.08,
            comfortable_ice_m=0.20,
            temp_c=-1.0,
        )
    )
    entry = report.locations[0].entry
    assert entry.status is RankingStatus.WARN
    assert report.warning_lines == (
        f"Озеро Сенеж: лёд {m_to_cm(entry.h_ice_m):.1f} см ниже комфорта 20.0 см",
    )


def test_markdown_keeps_warnings_in_cards_not_a_section() -> None:
    """Раздела «Предупреждения» в ``md`` нет: пометка стоит пунктом карточки (ICE-117).

    Сводка на прогон повторяла бы то, что уже сказано пунктами карточек, а читают
    пометку там, где стоят числа, которых она касается (решение владельца).
    Консоль свой сводный раздел сохраняет: карточек у неё нет, и в столбце
    «Статус» стоит только первая пометка короткой подписью.
    """
    report = _report(
        [
            _Case(location_id="spring", name="Озеро Родниковое", hazards=("родники",)),
            _Case(location_id="snowy", name="Озеро Снежное", snow_kg_m2=0.5),
        ]
    )
    assert report.warning_lines  # без пометок проверять было бы нечего
    text = render_markdown(report)
    assert "## Предупреждения" not in text
    assert "- **Предупреждение:**" in text
    assert "- **Риск-флаги:** родники" in text
    # Пометок не убыло и в машинном канале: их там столько же, сколько в сводке.
    payload = report_dict(report)
    assert sum(len(item["warnings"]) for item in payload["locations"]) == len(
        report.warning_lines
    )
    assert "Предупреждения:" in render_console(report).splitlines()


def test_report_dropped_lines_name_location_and_reason() -> None:
    """Локация без данных названа именем, идентификатором и причиной (FR-32, FR-35).

    Строки у неё нет — сверять причину не с чем, поэтому идентификатор идёт рядом с
    именем, как в сбое консоли (ICE-83). Раздела нет, если выпавших нет вовсе: пустой
    раздел читался бы как «кто-то пропал, но неизвестно кто» (P7).
    """
    gone = DroppedLocation("gone", "Озеро Пропавшее", "станция не отдала наблюдений")
    report = replace(_single(), dropped=(gone,))
    assert report.dropped_lines == ("Озеро Пропавшее (gone) — станция не отдала наблюдений",)
    text = render_markdown(report)
    assert "## НЕ ВОШЛИ В ОТЧЁТ" in text
    assert "- Озеро Пропавшее (gone) — станция не отдала наблюдений" in text
    assert report_dict(report)["dropped"] == [
        {
            "location_id": "gone",
            "name": "Озеро Пропавшее",
            "message": "станция не отдала наблюдений",
        }
    ]
    assert _single().dropped == ()
    assert "НЕ ВОШЛИ В ОТЧЁТ" not in render_markdown(_single())
    assert report_dict(_single())["dropped"] == []


def test_report_rejects_dropped_row_that_is_present() -> None:
    """Локация не бывает сразу строкой отчёта и выпавшей: ошибка сборки, а не печать (P7)."""
    report = _single()
    with pytest.raises(ReportError, match="среди выпавших"):
        replace(
            report,
            dropped=(DroppedLocation("senezh", "Озеро Сенеж", "источник молчит"),),
        )


def test_report_rejects_broken_order() -> None:
    """Нарушенный порядок строк — ошибка сборки, а не молчаливая печать (fail fast)."""
    thresholds = RankingThresholds()
    excluded = LocationReport(
        entry=_entry(location_id="a", rank=None), meta=LocationMeta(location_id="a", name="A")
    )
    ranked = LocationReport(
        entry=_entry(location_id="b", rank=1), meta=LocationMeta(location_id="b", name="B")
    )
    with pytest.raises(ReportError, match="после рейтинга"):
        _raw_report(thresholds, (excluded, ranked))
    with pytest.raises(ReportError, match="подряд с 1"):
        broken = LocationReport(entry=_entry(rank=2), meta=LocationMeta("b", "B"))
        _raw_report(thresholds, (broken,))


def test_build_report_requires_details_for_every_entry() -> None:
    """Локация без подробностей — ошибка сборки: строка не теряется молча (FR-32)."""
    entry = _entry(location_id="ghost")
    ranking = Ranking(ranked=(entry,))
    with pytest.raises(ReportError, match="ghost"):
        build_report(
            generated_at=GENERATED,
            model="energy",
            step_seconds=3600.0,
            ranking=ranking,
            thresholds=RankingThresholds(),
            details={},
        )


def test_build_report_requires_aware_time() -> None:
    """Момент расчёта обязан быть с зоной: наивное время — ошибка (NFR-8)."""
    with pytest.raises(ReportError, match="временной зоной"):
        build_report(
            generated_at=datetime(2025, 1, 4, 6),
            model="energy",
            step_seconds=3600.0,
            ranking=Ranking(),
            thresholds=RankingThresholds(),
            details={},
        )


def test_build_report_requires_matching_rows() -> None:
    """Ряд данных и ряд состояний обязаны совпадать по индексам (иначе числа чужие)."""
    case = _Case()
    item = case.rank_input()
    states = item.states
    with pytest.raises(ReportError, match="совпадать по индексам"):
        build_location_report(
            case.meta(),
            series=item.series.window(START, START + timedelta(hours=10)),
            states=states,
            entry=_entry(rank=1),
        )


# --- Сутки, качество ряда и тексты (FR-27, FR-32, FR-37) ----------------------


def test_daily_breakdown_covers_report_window() -> None:
    """Сутки отчёта — всё окно в поясе локации: их же показывает график (FR-27, ICE-73).

    Окно отчёта задано сутками UTC, а сутки разбивки календарные в поясе водоёма:
    крайние сутки попадают в окно частично, и это видно по числу часов.
    """
    case = _Case()
    states = case.rank_input().states
    item = _single(case).locations[0]
    start = item.entry.h_ice_start_m
    assert start is not None
    assert start == pytest.approx(states.points[ARCHIVE_HOURS - 1].h_ice_m)
    assert [row.day for row in item.daily] == [
        date(2025, 1, 1),
        date(2025, 1, 2),
        date(2025, 1, 3),
        date(2025, 1, 4),
        date(2025, 1, 5),
        date(2025, 1, 6),
    ]
    # Крайние сутки неполные: окно начинается и кончается по UTC, а сутки — по
    # московской полуночи (первый час ряда — 03:00 MSK, последний — 02:00 MSK).
    assert [row.hours for row in item.daily] == [21, 24, 24, 24, 24, 3]
    assert [row.gaps for row in item.daily] == [3, 0, 0, 0, 0, 21]
    target = {row.day: row for row in item.daily}
    for day, value in item.entry.h_ice_daily_m:
        assert target[day].h_ice_m == pytest.approx(value)
    first = target[date(2025, 1, 4)]
    second = target[date(2025, 1, 5)]
    assert first.dh_m is not None and second.dh_m is not None
    assert first.dh_m == pytest.approx(
        first.h_ice_m - target[date(2025, 1, 3)].h_ice_m
    )
    assert second.dh_m == pytest.approx(second.h_ice_m - first.h_ice_m)
    # Первым суткам окна прирост сравнивать не с чем: ряда до них нет (P7).
    assert item.daily[0].dh_m is None
    assert first.temp_min_c == pytest.approx(-10.0)
    assert first.temp_avg_c == pytest.approx(-10.0)
    assert first.temp_max_c == pytest.approx(-10.0)
    assert first.wind_ms == pytest.approx(3.0)
    assert first.cloud_fraction == pytest.approx(0.5)
    assert first.atdd_c_day == pytest.approx(0.0)
    assert first.m_snow_kg_m2 == pytest.approx(0.0)
    assert first.h_snow_m == pytest.approx(0.0)
    assert first.h_ice_m < second.h_ice_m


def test_daily_snow_level_takes_its_sign_from_the_place_of_the_layer() -> None:
    """Уровень снега суток берёт знак у места слоя, а не у мокрости: мокрый лежит выше (ICE-101).

    Знак отвечает на один вопрос — где лёд под слоем, — и ставит его место слоя из расчёта,
    а не вёрстка (P2). Мокрость знаком не выражается вовсе: снежура, утопившая лёд, лежит на
    льду и стоит выше нуля, а видно её по флагу суток (``slush``), а не по числу. Ниже нуля
    слой попадает в другом месте — из замера «льда нет» (1.6), где под слоем не лёд, а вода
    (это проверяет конвейер). Величина у обоих мест одна — толщина по плотности слоя, —
    поэтому в разбивку и выгрузки идёт знака не имеющая ``h_snow_m``: знак — приём картинки,
    а не поле отчёта (P1).
    """
    report = _single(_Case(snow_kg_m2=0.5))
    item = report.locations[0]
    slush = [row for row in item.daily if row.slush]
    assert slush  # в подставленном прогоне снег утопил лёд — такие сутки есть
    for row in item.daily:
        assert row.snow_level_m == pytest.approx(
            -row.h_snow_m if row.slush_in_water else row.h_snow_m
        )
    # Снежура этого прогона легла на лёд: лёд под нею есть, и знак у уровня положительный.
    assert not [row for row in slush if row.slush_in_water]
    for row in slush:
        assert row.slush_on_ice
        assert row.snow_level_m > 0.0
        assert row.snow_level_m == pytest.approx(row.h_snow_m)
    # Разбивка ``md`` печатает толщину суток, а не уровень: в столбце «Снег, см» знака нет.
    line = next(
        line
        for line in day_table(item.daily).splitlines()
        if line.startswith(f"| {slush[0].day.isoformat()} ")
    )
    cells = [cell.strip() for cell in line.strip("|").split("|")]
    assert cells[3] == cm_value(slush[0].h_snow_m)
    # Выгрузка несёт ту же толщину, а не уровень: знак — приём картинки, а не поле отчёта.
    payload = json.loads(render_json(report))["locations"][0]["daily"]
    day = next(row for row in payload if row["day"] == slush[0].day.isoformat())
    assert day["h_snow_m"] == pytest.approx(slush[0].h_snow_m)


def test_daily_blown_snow_sums_the_hours_the_wind_took() -> None:
    """Снос ветром суток — сумма часов, а его верх стоит над линией слоя (1.8.E п.10).

    В слое снесённого снега уже нет, и толщиной его не показать: сутки несут то, чего
    слой лишился, — сумму часов (``StatePoint.h_snow_blown_m``), как осадки, а не среднюю
    величину. Проверка сверяет её с тем же рядом состояний, что видит отчёт: сумма суток
    обязана равняться сумме часов, а не последнему часу суток (P2, 1.8.E п.10). Верх слоя
    без сноса (``snow_top_level_m``) стоит над линией ровно на эту высоту — по нему
    дорожка снега и рисует заливку, — а у суток без сноса совпадает с линией.
    """
    case = _Case(hours=ARCHIVE_HOURS, snow_kg_m2=0.2, wind_ms=12.0, wind_blow=True)
    item = _report([case]).locations[0]
    blown = [row for row in item.daily if row.h_snow_blown_m > 0.0]
    assert blown, "в ряду с сильным ветром и снегопадом снос есть"
    for row in item.daily:
        assert row.h_snow_blown_m >= 0.0
        assert row.snow_top_level_m == pytest.approx(row.snow_level_m + row.h_snow_blown_m)
        if row.h_snow_blown_m == 0.0:
            assert row.snow_top_level_m == pytest.approx(row.snow_level_m)
    states = integrate(
        case.series().to_forcing(),
        model="energy",
        init_state=IceState(h_ice_m=case.h_ice_m),
        snow=case.snow_params(),
    )
    assert sum(row.h_snow_blown_m for row in item.daily) == pytest.approx(
        sum(point.h_snow_blown_m for point in states.points)
    )
    # Снос забирает массу слоя: со сносом снега к концу ряда меньше, чем без него.
    kept = _report([replace(case, wind_blow=False)]).locations[0]
    assert all(row.h_snow_blown_m == 0.0 for row in kept.daily)
    assert item.daily[-1].h_snow_m < kept.daily[-1].h_snow_m


def test_daily_temperature_keeps_gaps_visible() -> None:
    """Часы без температуры не становятся нулём: сутки считаются по факту, а не по 0 °C (P7)."""
    temps: list[float | None] = (
        [-10.0] * ARCHIVE_HOURS + [None] * 6 + [-20.0] * (FORECAST_HOURS - 6)
    )
    item = _single(_Case(temps=temps)).locations[0]
    assert item.hours == ARCHIVE_HOURS + FORECAST_HOURS
    assert item.gap_hours == 0
    assert item.no_temp_hours == 6
    assert item.coverage == pytest.approx(1.0 - 6 / (ARCHIVE_HOURS + FORECAST_HOURS))
    # Часы без температуры приходятся на сутки окна 04.01 (МСК): три часа ещё -10 °C,
    # шесть часов без измерения, пятнадцать часов -20 °C.
    day = next(row for row in item.daily if row.day == date(2025, 1, 4))
    assert day.hours == 24
    assert day.gaps == 0
    assert day.temp_min_c == pytest.approx(-20.0)
    assert day.temp_max_c == pytest.approx(-10.0)
    # Подстановка нуля вместо шести пропусков дала бы среднюю -13.75 °C — её нет (P7).
    assert day.temp_avg_c == pytest.approx((-30.0 - 300.0) / 18.0)
    assert day.atdd_c_day == pytest.approx(0.0)
    assert item.data_text == "120 ч, покрытие 95%, без температуры 6 ч"


def test_days_without_temperature_are_not_report_days() -> None:
    """Сутки без единого часа с температурой в отчёт не входят: расчёта по ним не было (ICE-90).

    Так приходит хвост живого прогноза: последние часы запроса идут без значений, а
    окно кончается по UTC — поэтому сутки пояса водоёма состоят целиком из пустых
    часов. Шаг модели по ним пропущен, и лёд со снегом к концу суток остались бы
    перенесёнными с прошлых суток: отчёт показывал бы сутки прогноза, которых в ряду
    не было, а дорожки графика разошлись бы длиной. Сутки, где хоть один час с
    температурой есть, пропадать не должны — часы без неё внутри них остаются
    пропуском (P7), и часы пропуска называет строка «Данные».
    """
    temps: list[float | None] = [-10.0] * 114 + [None] * 6  # 05.01 21:00 МСК и дальше — без данных
    case = _Case(temps=temps)
    item = _report([case], corridor=True).locations[0]
    assert item.hours == ARCHIVE_HOURS + FORECAST_HOURS
    assert item.no_temp_hours == 6
    assert item.data_text == "120 ч, покрытие 95%, без температуры 6 ч"
    assert [row.day for row in item.daily] == [
        date(2025, 1, 1),
        date(2025, 1, 2),
        date(2025, 1, 3),
        date(2025, 1, 4),
        date(2025, 1, 5),
    ]
    assert date(2025, 1, 6) not in [row.day for row in item.daily]
    # Сутки, в которых расчёт шёл, остаются целиком, хотя часть часов без температуры.
    assert [row.hours for row in item.daily] == [21, 24, 24, 24, 24]
    assert item.daily[-1].temp_min_c == pytest.approx(-10.0)
    # Столбцы «+N» ранжирования — те же сутки, что у разбивки: вместе с сутками
    # отчёта пропадают и они, иначе таблица показывала бы сутки, которых нет в md.
    assert [row.day for row in item.corridor_daily] == [row.day for row in item.daily]
    assert [day for day, _ in item.entry.h_ice_daily_m] == [
        date(2025, 1, 4),
        date(2025, 1, 5),
    ]
    assert item.entry.ice_on(date(2025, 1, 6)) is None
    # Строка отчёта об этом говорит: пропавшие сутки не спрятаны (P7).
    assert "без температуры 6 ч" in item.data_text


def test_day_without_temperature_in_the_middle_is_skipped() -> None:
    """Сутки без расчёта пропадают из разбивки и в середине окна (ICE-90, P7).

    Состояние на пропущенных часах не меняется, поэтому прирост следующих суток
    считается от конца прошлых суток отчёта и остаётся приростом за сутки, а не за
    всё время пропуска.
    """
    temps: list[float | None] = [-10.0] * 69 + [None] * 24 + [-20.0] * (120 - 93)
    item = _single(_Case(temps=temps)).locations[0]
    days = {row.day: row for row in item.daily}
    assert date(2025, 1, 4) not in days  # 04.01 целиком без температуры: расчёта не было
    assert date(2025, 1, 5) in days
    assert days[date(2025, 1, 5)].dh_m == pytest.approx(
        days[date(2025, 1, 5)].h_ice_m - days[date(2025, 1, 3)].h_ice_m
    )


def test_daily_precipitation_sums_hours_and_folds_kinds() -> None:
    """Осадки суток — сумма часов и свёртка их видов (ICE-87, FR-27).

    Сумма, а не средняя: за сутки важно, сколько выпало. Вид суток складывается из
    видов часов тем же правилом, что вид часа — из сводок станции
    (:func:`combine_precip_types`): дождь рядом со снегом дают смешанные осадки.
    Сутки без измеренной массы остаются без суммы, а часы без вида не мешают массе:
    «не измеряли» и «не выпадало» — разные вещи (P7).
    """
    kinds: list[PrecipType | None] = (
        [PrecipType.RAIN] * 24
        + [PrecipType.SNOW] * 12
        + [PrecipType.RAIN] * 11
        + [PrecipType.NONE]
        + [None] * 24  # 03.01: масса измерена, вида источник не назвал
        + [None] * 24  # 04.01: осадков в ряду нет вовсе
        + [PrecipType.NONE] * 24  # 05.01: измеренный ноль
    )
    amounts: list[float | None] = (
        [0.05] * 24 + [0.1] * 23 + [0.0] + [0.15] * 24 + [None] * 24 + [0.0] * 24
    )
    assert len(kinds) == len(amounts) == 5 * 24
    points = [
        _hour(index, -10.0, precip_kg_m2=amount, precip_type=kind)
        for index, (amount, kind) in enumerate(zip(amounts, kinds, strict=True))
    ]
    series = HourlySeries.from_points(points, source=ATTRIBUTION, kind=SeriesKind.MERGED)
    states = integrate(
        series.to_forcing(), model="energy", init_state=IceState(h_ice_m=0.10), snow=SnowParams()
    )
    forecast_from = START + timedelta(hours=ARCHIVE_HOURS)
    entry = rank_locations(
        [
            RankingInput(
                location_id="senezh",
                name="Озеро Сенеж",
                series=series,
                states=states,
                forecast_from=forecast_from,
            )
        ]
    ).best
    assert entry is not None
    # Паспорт без пояса — сутки UTC, значит сутки окна и сутки разбивки совпадают.
    item = build_location_report(
        LocationMeta(location_id="senezh", name="Озеро Сенеж"),
        series=series,
        states=states,
        entry=entry,
        forecast_from=forecast_from,
    )
    rows = {row.day: row for row in item.daily}
    assert list(rows) == [date(2025, 1, day) for day in (1, 2, 3, 4, 5)]
    assert rows[date(2025, 1, 1)].precip_kg_m2 == pytest.approx(24 * 0.05)
    assert rows[date(2025, 1, 1)].precip_type is PrecipType.RAIN
    # Дождь и снег в одних сутках — смешанные осадки, а «сухо» вида не меняет.
    assert rows[date(2025, 1, 2)].precip_kg_m2 == pytest.approx(23 * 0.1)
    assert rows[date(2025, 1, 2)].precip_type is PrecipType.MIXED
    assert rows[date(2025, 1, 3)].precip_kg_m2 == pytest.approx(24 * 0.15)
    assert rows[date(2025, 1, 3)].precip_type is None  # вид не назван — и это не «не было»
    assert rows[date(2025, 1, 4)].precip_kg_m2 is None  # осадков в ряду не было вовсе
    assert rows[date(2025, 1, 4)].precip_type is None
    # Измеренный ноль отличим от пропуска: 0 мм и вид «без осадков» (P7).
    assert rows[date(2025, 1, 5)].precip_kg_m2 == pytest.approx(0.0)
    assert rows[date(2025, 1, 5)].precip_type is PrecipType.NONE


def test_json_carries_daily_precipitation() -> None:
    """``json`` выгружает осадки суток парой «сумма и вид»: числом и строкой (FR-30, ICE-87).

    Число суток — та же сумма, что высота столбика на графике, а вид — то же
    значение ``PrecipType``, что у часа ряда: машинный читатель не должен
    восстанавливать вид из температуры. Ряд без осадков даёт ``null`` — пропуск
    не превращается в ноль (P7).
    """
    measured = _report([_Case(precip_kg_m2=0.03, precip_type=PrecipType.SNOW)])
    payload = json.loads(render_json(measured))["locations"][0]
    days = {day["day"]: day for day in payload["daily"]}
    # Сутки пояса локации: крайние неполные, поэтому сумма считается по их часам.
    assert days["2025-01-02"]["precip_kg_m2"] == pytest.approx(24 * 0.03)
    assert days["2025-01-02"]["precip_type"] == "snow"
    assert days["2025-01-06"]["precip_kg_m2"] == pytest.approx(3 * 0.03)
    assert days["2025-01-04"]["precip_type"] == "snow"

    empty = _report([_Case(precip_kg_m2=None, precip_type=None)])
    blank = json.loads(render_json(empty))["locations"][0]["daily"]
    assert {day["precip_kg_m2"] for day in blank} == {None}
    assert {day["precip_type"] for day in blank} == {None}
    # Таблицы ``md``, консоли и ``csv`` не растут: те же величины показывает картинка.
    assert "Осадки" not in day_table(empty.locations[0].daily)


def test_report_shows_missing_hours() -> None:
    """Отсутствующие часы видны в качестве ряда: разрыв не заполняется (FR-10)."""
    points = [_hour(index, -10.0) for index in range(ARCHIVE_HOURS + FORECAST_HOURS)]
    del points[ARCHIVE_HOURS : ARCHIVE_HOURS + 6]  # шесть часов прогноза потеряны
    series = HourlySeries.from_points(points, source=ATTRIBUTION, kind=SeriesKind.MERGED)
    states = integrate(
        series.to_forcing(), model="energy", init_state=IceState(h_ice_m=0.10), snow=SnowParams()
    )
    forecast_from = START + timedelta(hours=ARCHIVE_HOURS)
    entry = rank_locations(
        [
            RankingInput(
                location_id="senezh",
                name="Озеро Сенеж",
                series=series,
                states=states,
                forecast_from=forecast_from,
            )
        ]
    ).best
    assert entry is not None
    item = build_location_report(
        LocationMeta(location_id="senezh", name="Озеро Сенеж"),
        series=series,
        states=states,
        entry=entry,
        forecast_from=forecast_from,
    )
    assert item.hours == ARCHIVE_HOURS + FORECAST_HOURS - 6
    assert item.gap_hours == 6
    assert item.no_temp_hours == 0
    assert item.coverage == pytest.approx(1.0 - 6 / (ARCHIVE_HOURS + FORECAST_HOURS))
    assert item.data_text == "114 ч, покрытие 95%, пропусков 6"
    # Пропали часы прогноза: неполные сутки видны в разбивке, а не спрятаны (P7).
    # Пояс здесь UTC (паспорт без зоны), поэтому сутки совпадают с сутками окна.
    assert [row.day for row in item.daily] == [
        date(2025, 1, 1),
        date(2025, 1, 2),
        date(2025, 1, 3),
        date(2025, 1, 4),
        date(2025, 1, 5),
    ]
    assert [row.hours for row in item.daily] == [24, 24, 24, 18, 24]
    assert [row.gaps for row in item.daily] == [0, 0, 0, 6, 0]
    known = {row.day: row.h_ice_m for row in item.daily}
    for day, value in entry.h_ice_daily_m:
        assert known[day] == pytest.approx(value)
    assert item.first_utc == START
    assert item.last_utc == START + timedelta(hours=ARCHIVE_HOURS + FORECAST_HOURS - 1)


def test_location_texts() -> None:
    """Строки паспорта локации: целевой момент, данные и стык архива с прогнозом (FR-32)."""
    item = _single().locations[0]
    # Целевой час — полдень ближайших суток (FR-24): стык стоит 04.01 в 03:00 МСК, это
    # ещё ночь, поэтому цель — полдень тех же суток, 04.01 12:00 МСК (09:00 UTC).
    assert item.target_text.startswith("2025-01-04 09:00 UTC")
    assert item.data_text == "120 ч, покрытие 100%"
    assert item.seam_text.startswith("стык архива и прогноза: 2025-01-04 00:00 UTC")


def test_location_without_data_has_no_moment() -> None:
    """Без данных целевого момента нет: отчёт пишет прочерк, а не выдуманный час (P7)."""
    item = _report([_Case(hours=0)]).excluded[0]
    assert item.target_text == f"целевого момента нет ({DASH})"
    assert item.entry.target_day is None
    assert status_label(item.entry) == f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})"


# --- Шапка отчёта (FR-32, FR-37) ----------------------------------------------


def test_report_summary_fields() -> None:
    """Шапка отчёта: модель, шаг, пояс, окно и источники сводкой (FR-32, FR-37)."""
    report = _report([_Case(), _Case(location_id="second", name="Озеро Второе", h_ice_m=0.15)])
    assert report.model == "energy"
    assert report.step_hours == pytest.approx(1.0)
    assert report.common_timezone() == MOSCOW
    window = report.window_text()
    assert window is not None
    assert window.startswith("2025-01-04 00:00 UTC")
    assert window.endswith("(2 сут)")
    # Источники — сводкой (ICE-91), а не парой строк «архив/прогноз»: у двух водоёмов
    # одного источника лицензия стоит один раз, а точки данных идут при ней.
    assert report.source_summary == REPORT_SOURCES
    assert report.model_params == {"h_bulk_w_m2k": 2.0}


def test_source_summary_groups_points_of_one_source() -> None:
    """Сводка: одна строка на источник, точки данных всех его локаций — в скобке (ICE-91).

    Иначе у десяти водоёмов одного источника имя и лицензия встали бы десять раз
    подряд, а точка данных (FR-03) у каждого водоёма своя — её и перечисляет сводка.
    """
    case = _Case()
    item = case.rank_input()
    report = _raw_report(
        RankingThresholds(),
        tuple(
            build_location_report(
                replace(case.meta(), location_id=where, name=f"Озеро {where}", point=point),
                series=item.series,
                states=item.states,
                entry=_entry(where, rank=rank),
                forecast_from=item.forecast_from,
            )
            for rank, (where, point) in enumerate(
                (("senezh", POINT), ("ivan", "пункт Иваньково")), start=1
            )
        ),
    )
    assert report.source_summary == (
        f"{SOURCE_SUMMARY} (точки данных: {POINT}; пункт Иваньково)",
    )
    assert report.source_summary[0].count(SOURCE_SHORT) == 1  # лицензия названа однажды


def test_source_summary_falls_back_to_full_attribution() -> None:
    """Источник без короткой подписи назван полной атрибуцией: отчёт не молчит (FR-37)."""
    case = _Case()
    item = case.rank_input()
    report = _raw_report(
        RankingThresholds(),
        (
            build_location_report(
                replace(case.meta(), source_summary=""),
                series=item.series,
                states=item.states,
                entry=_entry(rank=1),
                forecast_from=item.forecast_from,
            ),
        ),
    )
    assert report.source_summary == (
        f"{ATTRIBUTION}; {FORECAST_ATTRIBUTION} (точки данных: {POINT})",
    )


def test_report_summary_is_silent_about_differences() -> None:
    """Разные окна и пояса не сводятся к одному: шапка молчит, а не врёт (FR-32)."""
    report = _report([_Case(), _Case(location_id="second", hours=48)])
    assert report.window_text() is None
    assert _single(_Case(timezone="UTC")).common_timezone() == "UTC"
    mixed = _report([_Case(), _Case(location_id="second", timezone="UTC")])
    assert mixed.common_timezone() is None


def test_empty_attribution_is_not_reported() -> None:
    """Локация без атрибуции не добавляет пустую строку в сводку источников (FR-37)."""
    case = _Case()
    item = case.rank_input()
    report = _raw_report(
        RankingThresholds(),
        (
            build_location_report(
                LocationMeta(location_id="ice", name="Озеро Лесное", timezone="UTC"),
                series=item.series,
                states=item.states,
                entry=_entry(rank=1),
                forecast_from=item.forecast_from,
            ),
        ),
    )
    assert report.source_summary == ()
    assert report.window_text() is not None


# --- Подписи и числа (FR-27, FR-32, FR-38, P1) --------------------------------


def test_status_label_shows_short_reason() -> None:
    """Столбец «Статус»: ``OK`` без причин, ``WARN``/``EXCLUDED`` — с короткой причиной (1.10)."""
    assert status_label(_entry()) == "OK"
    warn = replace(
        _entry(),
        status=RankingStatus.WARN,
        warnings=(RankingNote(WARNING_MELT_24H, "идёт таяние"),),
    )
    assert status_label(warn) == f"WARN ({SHORT_REASONS[WARNING_MELT_24H]})"
    excluded = replace(
        _entry(),
        status=RankingStatus.EXCLUDED,
        exclusions=(RankingNote(EXCLUSION_NO_DATA, "данных за период нет"),),
    )
    assert status_label(excluded) == f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})"
    unknown = replace(excluded, exclusions=(RankingNote("new_filter", "новая причина"),))
    assert status_label(unknown) == "EXCLUDED (new_filter)"
    both = replace(excluded, warnings=(RankingNote(WARNING_MELT_24H, "идёт таяние"),))
    assert status_label(both) == f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})"


def test_cm_and_number_text() -> None:
    """Числа отчёта: сантиметры — в строке, СИ — в машинных форматах (P1, FR-30)."""
    assert cm_value(0.0842) == "8.4"
    assert cm_text(0.0842) == "8.4 см"
    assert number_text(0.0842) == "0.0842"
    assert number_text(3600.0) == "3600"
    assert thresholds_line(RankingThresholds()) == (
        "катание ≥ 7.0 см, комфорт ≥ 10.0 см, отсечка снега > 5.0 см"
    )


def test_moment_pair_falls_back_to_utc() -> None:
    """Момент без пояса или без базы зон печатается в UTC: время не выдумывается (FR-32, NFR-5)."""
    moment = START + timedelta(hours=5)
    assert moment_pair(moment, None) == "2025-01-01 05:00 UTC"
    assert moment_pair(moment, "") == "2025-01-01 05:00 UTC"
    assert moment_pair(moment, "UTC") == "2025-01-01 05:00 UTC"
    assert moment_pair(moment, "Not/AZone") == "2025-01-01 05:00 UTC"
    assert as_local(moment, "Not/AZone") is None
    assert iso_moment(moment) == "2025-01-01T05:00:00+00:00"


@pytest.mark.skipif(not tz_database_available(), reason="нет базы зон IANA (tzdata)")
def test_moment_pair_shows_local_time() -> None:
    """Момент печатается дважды — UTC и местное время точки с сокращением пояса (FR-32)."""
    moment = START + timedelta(hours=5)
    local = as_local(moment, MOSCOW)
    assert local is not None
    assert local[0].strftime("%Y-%m-%d %H:%M") == "2025-01-01 08:00"
    assert local[1] == "MSK"
    assert moment_pair(moment, MOSCOW) == "2025-01-01 05:00 UTC (2025-01-01 08:00 MSK)"


def test_day_columns_keep_target_and_fit_width() -> None:
    """Столбцов суток не больше семи, но целевые сутки в наборе остаются (FR-24, NFR-8)."""
    days = [date(2025, 1, 1) + timedelta(days=index) for index in range(30)]
    picked = day_columns(days, None)
    assert len(picked) <= 7
    assert picked[0] == 0 and picked[-1] == len(days) - 1
    with_target = day_columns(days, days[10])
    assert len(with_target) <= 7
    assert 10 in with_target
    assert day_columns(days, days[10]) == with_target
    assert day_columns(days[:5], None) == (0, 1, 2, 3, 4)
    assert day_columns(days, None, max_columns=2) == tuple(range(len(days)))
    assert day_columns([], None) == ()


# --- Форматы вывода (FR-27, FR-30, FR-32, FR-37, FR-38, P1, P7) ---------------


def test_console_report_has_header_table_and_footer() -> None:
    """Консоль 1.10: шапка прогона, таблица «Лёд сегодня» и суток, дисклеймер и источники."""
    report = _single()
    text = render_console(report)
    assert text.endswith("\n")
    lines = text.splitlines()

    head = lines[0]
    # Сборка стоит при имени продукта: по шапке видно, чем посчитан отчёт (FR-32).
    assert head.startswith(f"ice-wizard {__version__} | расчёт: 2025-01-04 06:00 UTC")
    assert f"модель: {report.model}" in head
    assert "шаг: 1 ч" in head
    assert head.endswith("шаг: 1 ч")  # целевого дня в шапке нет: цель всегда завтра (FR-24)
    assert lines[1].startswith(f"Пороги: {thresholds_line(report.thresholds)}")
    assert lines[1].endswith(f"окно: {report.window_text()}")
    assert lines[2] == f"Старт: {INITIAL}"
    # Источников в шапке нет: лицензия стоит в подвале, и там по одному разу (ICE-91).
    assert "Архив:" not in text and "Прогноз:" not in text

    days = day_days(report)
    # Сутки окна — в поясе локации: целевой момент — 02:00 MSK следующих суток.
    assert days == (date(2025, 1, 4), date(2025, 1, 5), date(2025, 1, 6))
    header = next(line for line in lines if "Водоём" in line)
    assert header.split() == ["#", "Водоём", "Лёд", "сегодня", *day_labels(days), "Снег", "Статус"]

    entry = report.ranked[0].entry
    start = entry.h_ice_start_m
    assert start is not None
    row = next(line for line in lines if "Озеро Сенеж" in line)
    assert row.startswith("1  ")
    assert row.endswith(status_label(entry))
    assert f"{cm_value(start)} см" in row  # «Лёд сегодня» — последний час архива (FR-27)
    assert f"{cm_text(entry.h_snow_m)}" in row
    # Столбцы суток несут толщину на их полдень, и цель — полдень целевых суток:
    # столбец целевых суток и есть число, по которому расставлены места (FR-24, FR-27).
    # От «Льда сегодня» (последний час архива) величина цели отличается.
    assert cm_value(entry.h_ice_m) != cm_value(start)
    assert entry.target_day in days
    for day in days:
        value = entry.ice_on(day)
        assert value is not None and cm_value(value) in row
    target_value = entry.ice_on(entry.target_day)
    assert target_value is not None
    assert cm_value(entry.h_ice_m) == cm_value(target_value)

    assert "ИСКЛЮЧЕНЫ:" not in text
    assert "НЕТ ДАННЫХ:" not in text
    assert "Предупреждения:" not in text
    # Подвал называет источник сводкой (ICE-91): одна подпись с точками данных прогона,
    # а не строка на каждый ряд — иначе лицензия повторялась бы у каждого водоёма.
    assert text.rstrip().endswith(
        f"Источники данных: {SOURCE_SUMMARY} (точки данных: {POINT})"
    )
    assert ATTRIBUTION not in text  # полной формы архива с точкой данных в отчёте нет
    assert DISCLAIMER in text


def test_console_names_reasons_and_dashes_missing_values() -> None:
    """Поводы названы целиком, а строка без данных — прочерки, а не нули (FR-25, P7)."""
    report = _report(
        [
            _Case(
                location_id="spring",
                name="Озеро Родниковое",
                h_ice_m=0.12,
                hazards=("родники",),
            ),
            _Case(location_id="snowy", name="Озеро Снежное", snow_kg_m2=0.5),
            _Case(location_id="blank", name="Озеро Пустое", hours=0),
        ]
    )
    text = render_console(report)
    lines = text.splitlines()
    assert "НЕТ ДАННЫХ:" in lines
    assert "  - Озеро Пустое — " in text
    assert "Предупреждения:" in lines
    assert "  - Озеро Родниковое: отмечены риск-флаги (hazards): родники" in lines
    # Непригодность к целевому моменту — пометка рядом с величинами, а не пропажа из
    # рейтинга (ICE-116): у снежной локации место есть, и повод назван там же.
    assert any(line.startswith("  - Озеро Снежное: ") for line in lines)
    snowy = next(item for item in report.locations if item.location_id == "snowy")
    assert snowy.rank_text != DASH

    blank = next(
        line for line in text.splitlines() if line.startswith(DASH) and "Озеро Пустое" in line
    )
    assert blank.endswith(f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})")
    assert not any(char.isdigit() for char in blank)  # ни одного нуля вместо пропуска


def test_console_table_is_aligned_by_content() -> None:
    """Столбцы выровнены по самой широкой ячейке: длинное название не сдвигает числа."""
    report = _report([_Case(), _Case(location_id="wide", name="Иваньковское водохранилище")])
    lines = render_console(report).splitlines()
    table = [line for line in lines if line.startswith(("# ", "1  ", "2  "))]
    assert len(table) == 3
    header, rows = table[0], table[1:]

    # Ячейка заголовка кончается там, где кончается столбец: у выровненных по
    # правому краю столбцов значения строки обязаны кончаться на той же позиции,
    # иначе ширина считалась бы по строке, а не по таблице.
    today_end = header.index("Лёд сегодня") + len("Лёд сегодня")
    plus_two_end = header.index("+2") + len("+2")
    snow_end = header.index("Снег") + len("Снег")
    for item, line in zip(report.ranked, rows, strict=True):
        start = item.entry.h_ice_start_m
        target = item.entry.ice_on(date(2025, 1, 5))
        assert start is not None and target is not None
        assert line[:today_end].endswith(f"{cm_value(start)} см")
        assert line[:plus_two_end].endswith(cm_value(target))
        assert line[:snow_end].endswith(cm_text(item.entry.h_snow_m))


def test_markdown_carries_details_and_sources() -> None:
    """``md``: то же, что в консоли, плюс параметры, сутки и сводка источников (FR-32, FR-37)."""
    report = _single()
    text = render_markdown(report)
    assert text.endswith("\n")
    assert text.startswith("# Бюллетень ледовой обстановки Ice Wizard (2025-01-04)\n")
    assert f"- **Модель:** {report.model}, шаг 1 ч" in text
    # Сборка — пункт шапки, а не число в заголовке: заголовок рисуется одной строкой (ICE-128).
    assert f"- **Сборка:** {__version__}\n" in text
    assert "- **Целевой день:**" not in text  # цель — полдень: день называть нечего (FR-24)
    assert f"- **Пороги:** {thresholds_line(report.thresholds)}" in text
    assert f"- **Начальное состояние:** {INITIAL}" in text
    assert "- **Параметры модели:** h_bulk_w_m2k = 2" in text
    # Рейтинг в `md` — картинка мест (ICE-80), а не таблица: таблицы мест в тексте
    # нет, а числа локации стоят в её карточке ниже.
    assert "## Рейтинг" not in text and "Лёд сегодня, см" not in text
    assert "## Водоёмы" in text
    assert "### 1. Озеро Сенеж (`senezh`)" in text
    # Сутки — окна целиком (архив и прогноз), шкала — пояс локации (ICE-73).
    assert f"#### Сутки окна ({MOSCOW})" in text
    assert "Сутки | Лёд, см" in text  # шапка суточной таблицы несёт единицы
    assert "T макс, °C" in text
    assert "| 2025-01-01" in text and "| 2025-01-05" in text and "| 2025-01-06" in text
    assert "24 из 24" in text

    entry = report.ranked[0].entry
    start = entry.h_ice_start_m
    assert start is not None
    assert f"- **Лёд сегодня:** {cm_text(start)}" in text
    # Точка данных у локации своя и стоит в её карточке (FR-03), а лицензия и условия
    # источника — одни на прогон: они в подвале, и там один раз (FR-37, ICE-91).
    assert f"- **Провайдер:** rp5, точка: {POINT}" in text
    assert "- **Атрибуция" not in text  # атрибуций у локаций нет — их заменила сводка
    assert ATTRIBUTION not in text  # полной формы архива с точкой данных в отчёте нет
    assert "**Источники данных (FR-37):**" in text
    assert f"- {SOURCE_SUMMARY} (точки данных: {POINT})" in text
    assert DISCLAIMER in text


def test_markdown_card_carries_coordinates_depth_and_the_target_moment() -> None:
    """Карточка ``md``: координаты и глубина водоёма, а с полуднем цели — и её величина.

    Координаты и средняя глубина (FR-02) стоят пунктами карточки: по ним видно, где
    водоём и по какой глубине считалось остывание воды, тогда как точка данных
    (``point``) говорит только, откуда взят ряд (FR-03, FR-37). Числа координат при
    этом не сами по себе: рядом с ними стоят ссылки на Яндекс.Карты и OpenStreetMap
    (FR-02) — по ним место и проверяют глазами, а видно это только в готовом ``md``.
    Момент цели и толщина в нём вернулись в карточку (ICE-106 их убирал, и они были
    задвоены разбивкой): карточка называет **момент** цели, а разбивка — сутки полднем
    (FR-24, P1).
    """
    report = _single()
    item = report.locations[0]
    entry = item.entry
    text = render_markdown(report)
    assert (
        f"- **Координаты:** {LAT:.5f}, {LON:.5f} — "
        f"[Яндекс.Карты]({YANDEX_URL}), [OpenStreetMap]({OSM_URL})" in text
    )
    assert f"- **Глубина:** {DEPTH_M:g} м" in text
    assert f"- **Целевой момент:** {item.target_text}" in text
    assert f"- **Лёд в целевом моменте:** {cm_text(entry.h_ice_m)}" in text
    # Сутки в разбивке представлены полднем, и цель — тоже полдень целевых суток:
    # столбец целевых суток и есть величина цели. Карточка её всё равно называет —
    # она зовёт момент цели, а не сутки разбивки (FR-24).
    day = next(row for row in item.daily if row.day == entry.target_day)
    assert cm_text(day.h_ice_m) == cm_text(entry.h_ice_m)


def test_map_links_keep_the_order_of_each_service() -> None:
    """Ссылки карт: у Яндекса в адресе долгота, потом широта, у OpenStreetMap — наоборот.

    Порядок величин сервисы задают сами: у Яндекса точка — ``pt=долгота,широта``,
    вместе с масштабом и слоем карты; у OpenStreetMap — метка ``mlat``/``mlon`` и
    центр ``#map=масштаб/широта/долгота``. Перепутанные местами, они дали бы ссылку
    на чужое место, а из карточки этого не видно: в ней стоит подпись, а не адрес,
    поэтому сборка адресов :func:`map_links` проверяется здесь отдельно.
    """
    links = map_links(LAT, LON)
    assert links == f"[Яндекс.Карты]({YANDEX_URL}), [OpenStreetMap]({OSM_URL})"


def test_markdown_card_is_silent_about_missing_coordinates_and_depth() -> None:
    """Паспорт без координат и глубины: пунктов нет, а не «нет данных» (ICE-106, P7).

    ``LocationMeta`` собирают и те, у кого записи конфига нет (картинки, тесты):
    выдуманная пара координат или глубина «0 м» сказали бы читателю о водоёме
    то, чего в паспорте не было, а прочерк здесь читался бы как пропуск в
    источнике. Пустое поле конфига — тот же случай, что пустой ``point`` (FR-32).
    """
    report = _report([_Case(lat=None, lon=None, depth_m=None)])
    text = render_markdown(report)
    assert "### 1. Озеро Сенеж (`senezh`)" in text
    assert "- **Координаты:**" not in text
    assert "- **Глубина:**" not in text


def test_markdown_links_chart_images() -> None:
    """``md`` ссылается на картинки-спутники относительными путями (ICE-73)."""
    report = _single()
    link = "img/ice-wizard-2025-01-04/senezh.png"
    text = render_markdown(report, images={"senezh": link})
    assert f"![График: Озеро Сенеж]({link})" in text
    # Без картинок ссылки нет вовсе: пустая картинка хуже её отсутствия (P7).
    assert "![" not in render_markdown(report)
    assert "![" not in render(report, format="csv")
    assert "![" not in render(report, format="json")


def test_markdown_rating_is_the_image_of_places() -> None:
    """«Рейтинг» в ``md`` — картинки мест по группам глубины, а не таблица (ICE-80, ICE-119).

    Рейтинг в файле печатается один раз — картинками; таблицы мест рядом с ними нет
    (её величины остались в карточке локации и у текстовых каналов). Таблиц столько,
    сколько групп по средней глубине: у каждой свой подраздел с именем группы, и
    ссылка адресуется ключом группы (``ranking-medium``, ICE-79) — у таблицы своего
    ``location_id`` нет. Картинки нет — нет и подраздела: пустая таблица сказала бы
    «мест нет» вместо «данных нет» (P7).
    """
    report = _single()
    tables = ranking_tables(report)
    assert len(tables) == 1  # у одной локации группа одна
    table = tables[0]
    stem = f"img/ice-wizard-{report.generated_at.date().isoformat()}"
    link = f"{stem}/{table.file_name}"
    text = render_markdown(report, images={table.key: link})
    assert "## Рейтинг" in text
    assert f"### {table.heading}" in text
    assert f"![Рейтинг: места водоёмов по суткам — {table.heading.lower()}]({link})" in text
    assert "Лёд сегодня, см" not in text  # таблицы мест в `md` больше нет
    # Ключ локации раздел не открывает: у картинки мест ключ группы, а не ``location_id``.
    own = render_markdown(report, images={"senezh": f"{stem}/senezh.png"})
    assert "## Рейтинг" not in own
    assert "## Рейтинг" not in render_markdown(report)
    assert text.index("## Рейтинг") < text.index("## Водоёмы")
    # Локация без картинки по-прежнему получает свой раздел, без ссылки (P7).
    assert "### 1. Озеро Сенеж (`senezh`)" in text


def test_rating_table_stays_in_text_channels() -> None:
    """Таблица рейтинга осталась там, где картинки нет: консоль, ``csv``, ``json`` (ICE-80).

    Рейтинг печатается дважды только там, где рядом с ним стоит картинка, — и там
    он теперь один, картинка мест. Машинные и текстовые каналы другое дело: их
    читает не глаз, а сверка, и таблица FR-27 остаётся у них единственной записью
    тех же величин.
    """
    report = _report([_Case(), _Case(location_id="second", name="Озеро Второе")])
    assert len(report.locations) == 2

    console = render_console(report)
    assert "Лёд сегодня" in console and "Снег" in console

    rows = list(csv.reader(io.StringIO(render_csv(report))))
    assert tuple(rows[0][:3]) == ("location_id", "name", "rank")
    assert len(rows) == 3  # шапка и строка на локацию

    payload = json.loads(render_json(report))
    assert {item["name"] for item in payload["locations"]} == {"Озеро Сенеж", "Озеро Второе"}


def test_csv_has_columns_and_si_values() -> None:
    """``csv``: строка на локацию, величины в СИ, сутки отдельными столбцами (FR-30, P1)."""
    report = _report([_Case(), _Case(location_id="blank", name="Озеро Пустое", hours=0)])
    text = render_csv(report)
    assert text.endswith("\n")
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0]
    assert tuple(header) == columns(report)
    assert header[:3] == ["location_id", "name", "rank"]
    # Столбцы суток покрывают всё окно отчёта — те же сутки, что в ``md`` и на графике.
    assert all_days(report)[0] == date(2025, 1, 1)
    assert all_days(report)[-1] == date(2025, 1, 6)
    assert header[-4:] == [
        "h_ice_2025-01-05",
        "dh_2025-01-05",
        "h_ice_2025-01-06",
        "dh_2025-01-06",
    ]
    assert len(rows) == 3  # заголовок и по строке на локацию
    assert all(len(row) == len(header) for row in rows)

    item = report.ranked[0]
    start, entry = item.entry.h_ice_start_m, item.entry
    assert start is not None
    day = next(row for row in item.daily if row.day == date(2025, 1, 4))
    assert day.dh_m is not None
    good = dict(zip(header, rows[1], strict=True))
    assert good["location_id"] == "senezh" and good["name"] == "Озеро Сенеж"
    assert good["rank"] == "1" and good["status"] == "OK"
    assert good["timezone"] == MOSCOW and good["point"] == "станция ВМО 27612"
    assert good["target_time_utc"] == "2025-01-04T09:00:00+00:00"
    assert good["forecast_from_utc"] == "2025-01-04T00:00:00+00:00"
    assert good["h_ice_start_m"] == number_text(start)
    assert good["h_ice_m"] == number_text(entry.h_ice_m)
    assert good["coverage"] == "1"
    assert good["data_hours"] == str(ARCHIVE_HOURS + FORECAST_HOURS)
    assert good["data_gap_hours"] == "0" and good["data_no_temp_hours"] == "0"
    assert good["archive_attribution"] == ATTRIBUTION
    assert good["forecast_attribution"] == FORECAST_ATTRIBUTION
    assert good["h_ice_2025-01-04"] == number_text(day.h_ice_m)
    assert good["dh_2025-01-04"] == number_text(day.dh_m)

    blank = dict(zip(header, rows[2], strict=True))
    assert blank["location_id"] == "blank" and blank["rank"] == ""
    assert blank["status"] == f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})"
    assert blank["exclusions"] == EXCLUSION_NO_DATA
    assert blank["target_time_utc"] == "" and blank["h_ice_start_m"] == ""
    assert blank["h_ice_m"] == "" and blank["dh_24h_m"] == "" and blank["h_snow_m"] == ""
    assert blank["atdd_c_day"] == "" and blank["frost_hours"] == ""
    assert blank["data_hours"] == "0" and blank["coverage"] == "0"
    # Сутки без ряда тоже пусты: прочерк в человеческом формате, пустая ячейка здесь.
    assert blank["h_ice_2025-01-04"] == "" and blank["dh_2025-01-05"] == ""


def test_formats_keep_missing_values_empty() -> None:
    """Начала окна нет — «Лёд сегодня» отсутствует, а не равен нулю (FR-27, P7)."""
    report = _single(_Case(forecast_from_hour=None))
    item = report.locations[0]
    assert item.entry.h_ice_start_m is None
    assert item.daily[0].dh_m is None  # прирост первых суток не с чем сравнивать
    assert item.daily[1].dh_m is not None

    console = render_console(report)
    row = next(line for line in console.splitlines() if "Озеро Сенеж" in line)
    assert f" {DASH} " in row  # «Лёд сегодня» — прочерк, а не 0.0 см

    header = columns(report)
    csv_rows = list(csv.reader(io.StringIO(render_csv(report))))
    cells = dict(zip(header, csv_rows[1], strict=True))
    assert cells["h_ice_start_m"] == ""
    assert cells["dh_2025-01-01"] == ""
    assert cells["h_ice_2025-01-01"] != ""  # толщина суток известна
    assert cells["dh_2025-01-02"] != ""

    payload = json.loads(render_json(report))["locations"][0]
    assert payload["h_ice_start_m"] is None
    assert payload["daily"][0]["dh_m"] is None
    assert payload["daily"][0]["h_ice_m"] is not None


def test_json_carries_structure_and_nulls() -> None:
    """``json``: шапка, локации и сутки структурой; отсутствующее — ``null`` (FR-30, P7)."""
    report = _report([_Case(), _Case(location_id="blank", name="Озеро Пустое", hours=0)])
    text = render_json(report)
    assert text.endswith("\n")
    assert "Озеро Сенеж" in text  # кириллица не экранируется (NFR-5)
    payload = json.loads(text)
    assert payload["model"] == "energy"
    assert payload["step_hours"] == pytest.approx(1.0)
    assert "target_day" not in payload  # целевой день не называется: назван момент (FR-24)
    assert payload["thresholds"] == {
        "min_ice_m": pytest.approx(0.07),
        "comfortable_ice_m": pytest.approx(0.10),
        "snow_max_m": pytest.approx(0.05),
    }
    assert payload["model_params"] == {"h_bulk_w_m2k": 2.0}
    assert payload["window"] == report.window_text()
    assert payload["generated_at_utc"] == "2025-01-04T06:00:00+00:00"
    assert payload["disclaimer"] == DISCLAIMER
    # Лицензия и условия — на верхнем уровне, сводкой прогона (ICE-91): в карточке
    # локации их нет, там остаётся точка данных (``provider.point``).
    assert payload["sources"] == list(REPORT_SOURCES)
    assert payload == report_dict(report)

    first, blank = payload["locations"]
    item = report.ranked[0]
    assert first["location_id"] == "senezh" and first["rank"] == 1
    assert first["is_ranked"] is True
    assert first["status"] == "OK" and first["status_label"] == "OK"
    assert first["h_ice_m"] == pytest.approx(item.entry.h_ice_m)
    assert first["h_ice_start_m"] == pytest.approx(item.entry.h_ice_start_m)
    assert first["hazards"] == [] and first["exclusions"] == []
    assert first["provider"] == {
        "id": "rp5",
        "type": "rp5",
        "point": POINT,
        "timezone": MOSCOW,
    }
    assert first["initial_state"] == INITIAL
    assert "attributions" not in first  # лицензия — в ``sources`` отчёта (ICE-91)
    assert first["forecast_note"] == ""  # прогноз в окне был — оговорки FR-16 нет
    assert first["data"]["hours"] == ARCHIVE_HOURS + FORECAST_HOURS
    assert first["data"]["no_temp_hours"] == 0
    assert first["data"]["coverage"] == pytest.approx(1.0)
    assert first["data"]["seams"] == ["2025-01-04T00:00:00+00:00"]
    days = {day["day"]: day for day in first["daily"]}
    assert list(days) == [
        "2025-01-01",
        "2025-01-02",
        "2025-01-03",
        "2025-01-04",
        "2025-01-05",
        "2025-01-06",
    ]
    # Крайние сутки окна неполные (окно задано по UTC, сутки — по МСК), и это видно.
    assert days["2025-01-01"]["hours"] == 21 and days["2025-01-01"]["dh_m"] is None
    assert days["2025-01-06"]["hours"] == 3
    assert days["2025-01-05"]["hours"] == 24 and days["2025-01-05"]["gaps"] == 0
    assert days["2025-01-05"]["temp_min_c"] == pytest.approx(-10.0)
    assert days["2025-01-05"]["temp_max_c"] == pytest.approx(-10.0)
    assert days["2025-01-05"]["wind_ms"] == pytest.approx(3.0)
    assert days["2025-01-05"]["cloud_fraction"] == pytest.approx(0.5)
    # Сутки цели — сутки её полудня (04.01 по МСК), а не крайние сутки окна: окно
    # кончается позже цели, и сутки за ней целевыми не становятся (FR-24, P1). Толщина
    # суток в разбивке — тоже полдень, поэтому столбец целевых суток и есть цель.
    assert item.entry.target_day == date(2025, 1, 4)
    assert days["2025-01-04"]["h_ice_m"] == pytest.approx(item.entry.h_ice_m)

    assert blank["rank"] is None and blank["is_ranked"] is False
    assert blank["status"] == "EXCLUDED"
    assert blank["status_label"] == f"EXCLUDED ({SHORT_REASONS[EXCLUSION_NO_DATA]})"
    assert blank["exclusions"][0]["code"] == EXCLUSION_NO_DATA
    assert blank["h_ice_m"] is None and blank["dh_24h_m"] is None
    assert blank["h_ice_start_m"] is None and blank["frost_hours"] is None
    assert blank["coverage"] == 0 and blank["data"]["hours"] == 0
    assert blank["data"]["first_utc"] is None and blank["daily"] == []


def test_render_dispatch_and_unknown_format() -> None:
    """``render`` отдаёт текст по имени формата; чужой формат — ошибка настроек (FR-30, FR-35)."""
    report = _single()
    assert DEFAULT_FORMAT == "md"
    assert FILE_FORMATS == frozenset({"md", "csv", "json", "pdf"})
    # ``pdf`` — единственный формат без текстового рендера: он отдаёт байты и проверяется
    # как файл в ``tests/test_report_pdf.py`` (файлу нужен системный шрифт с кириллицей, Q17).
    assert RENDERERS.keys() == FILE_FORMATS - {"pdf"}
    assert render(report) == render_markdown(report)
    assert render(report, format="md") == render_markdown(report)
    assert render(report, format="console") == render_console(report)
    assert render(report, format="csv") == render_csv(report)
    assert render(report, format="json") == render_json(report)
    with pytest.raises(ReportError, match="неизвестный формат отчёта 'html'"):
        render(report, format="html")
    with pytest.raises(ReportError, match="console, csv, json, md, pdf"):
        render(report, format="")


def test_report_without_locations_keeps_disclaimer() -> None:
    """Отчёт без локаций всё равно несёт дисклеймер и источники (FR-37, FR-38)."""
    report = _raw_report(RankingThresholds(), ())
    assert report.locations == ()
    assert report.ranked == () and report.excluded == ()

    console = render_console(report)
    assert "Водоём" in console and "Старт:" not in console
    assert DISCLAIMER in console

    markdown = render_markdown(report)
    # Раздела рейтинга нет: таблицы в `md` больше нет, а картинка мест не рисуется
    # без суток (ICE-80, P7) — отчёт без локаций не выдумывает пустую таблицу.
    assert "## Рейтинг" not in markdown and "## Водоёмы" not in markdown
    assert DISCLAIMER in markdown

    assert all_days(report) == ()
    rows = list(csv.reader(io.StringIO(render_csv(report))))
    assert len(rows) == 1 and tuple(rows[0]) == columns(report)

    payload = json.loads(render_json(report))
    assert payload["locations"] == [] and payload["disclaimer"] == DISCLAIMER


# --- Коридор эмпирических методов (ICE-50, решение Q7) -------------------------


def test_corridor_takes_preset_thickness_at_target_moment() -> None:
    """Коридор — толщина пресетов в том же целевом часе, что у строки рейтинга (ICE-50)."""
    report = _report([_Case()], corridor=True)
    item = report.locations[0]
    corridor = item.corridor
    assert corridor is not None
    assert tuple(name for name, _ in corridor.values) == PRESET_MODELS

    presets = _presets(_Case())
    for name, value in corridor.values:
        assert value == pytest.approx(presets[name].points[item.entry.target_index].h_ice_m)
    assert corridor.low_m == pytest.approx(min(value for _, value in corridor.values))
    assert corridor.high_m == pytest.approx(max(value for _, value in corridor.values))
    assert corridor.spread_m == pytest.approx(corridor.high_m - corridor.low_m)


def test_corridor_needs_target_moment_and_matching_rows() -> None:
    """Нет целевого момента — нет коридора; чужой ряд пресета — ошибка сборки (P7)."""
    blank = _report([_Case(hours=0)], corridor=True).excluded[0]
    assert blank.corridor is None
    assert blank.corridor_text == ""

    case = _Case()
    item = case.rank_input()
    entry = rank_locations([item]).best
    assert entry is not None
    presets = _presets(case)
    stefan = presets["stefan"]
    presets["stefan"] = StateSeries(
        model=stefan.model, step_seconds=stefan.step_seconds, points=stefan.points[:-1]
    )
    with pytest.raises(ReportError, match="пресета stefan"):
        build_location_report(
            case.meta(),
            series=item.series,
            states=item.states,
            entry=entry,
            corridor_states=presets,
        )


def test_corridor_absent_without_preset_rows() -> None:
    """Коридор собирается только из посчитанных рядов: пустого набора мало (P7)."""
    case = _Case()
    item = case.rank_input()
    entry = rank_locations([item]).best
    assert entry is not None
    meta = case.meta()
    plain = build_location_report(meta, series=item.series, states=item.states, entry=entry)
    assert plain.corridor is None

    empty: dict[str, StateSeries] = {}
    hollow = build_location_report(
        meta, series=item.series, states=item.states, entry=entry, corridor_states=empty
    )
    assert hollow.corridor is None


def test_corridor_texts() -> None:
    """Диапазон и состав коридора строкой: внутри СИ, в тексте — сантиметры (P1)."""
    corridor = ModelCorridor(values=(("stefan", 0.042), ("ashton", 0.068), ("ajne", 0.051)))
    assert corridor.range_text == "4.2…6.8 см"
    assert corridor.models_text == "stefan 4.2 см, ashton 6.8 см, ajne 5.1 см"
    assert corridor.spread_m == pytest.approx(0.026)

    same = ModelCorridor(values=(("stefan", 0.05),))
    assert same.range_text == "5.0 см"

    counted = _report([_Case()], corridor=True).locations[0]
    assert counted.corridor is not None
    text = f"{counted.corridor.range_text} ({counted.corridor.models_text})"
    assert counted.corridor_text == text


def test_markdown_shows_corridor_and_note() -> None:
    """``md``: коридор в карточке локации, оговорка — один раз в подвале (ICE-50)."""
    report = _report([_Case()], corridor=True)
    item = report.locations[0]
    text = render_markdown(report)
    assert f"- **Коридор эмпирических методов:** {item.corridor_text}" in text
    assert item.corridor_text != ""
    assert text.count(CORRIDOR_NOTE) == 1

    silent = render_markdown(_single())
    assert "Коридор" not in silent
    assert CORRIDOR_NOTE not in silent


def test_json_carries_corridor_and_null_without_it() -> None:
    """``json``: коридор структурой, а там, где его нет, — ``null`` (ICE-50, FR-30)."""
    payload = json.loads(render_json(_report([_Case()], corridor=True)))
    corridor = payload["locations"][0]["corridor"]
    assert corridor is not None
    assert set(corridor["models"]) == set(PRESET_MODELS)
    assert corridor["low_m"] <= corridor["high_m"]
    assert corridor["spread_m"] == pytest.approx(corridor["high_m"] - corridor["low_m"])
    assert corridor["note"] == CORRIDOR_NOTE

    assert json.loads(render_json(_single()))["locations"][0]["corridor"] is None


def test_console_keeps_rating_format_without_corridor() -> None:
    """Консоль остаётся форматом 1.10: коридор живёт в ``md`` и ``json`` (ICE-50, Q7)."""
    report = _report([_Case()], corridor=True)
    assert report.locations[0].corridor is not None
    assert "Коридор" not in render_console(report)


# --- Полевые замеры и ось суток (1.6, 1.10, ICE-94) ---------------------------


def _record(
    *,
    moment: datetime = START,
    snow_depth_m: float = 0.03,
    ice_thickness_m: float | None = 0.11,
    slush: bool = False,
    slush_depth_m: float = 0.0,
    applied_at: datetime | None = None,
    starts: bool = False,
    ice_reset: bool = False,
    snow_reset: bool = False,
) -> MeasurementRecord:
    """Полевой замер для проверок: конвейер собирает такие же по конфигу (1.6, 1.10)."""
    return MeasurementRecord(
        moment=moment,
        snow_depth_m=snow_depth_m,
        slush_depth_m=slush_depth_m,
        ice_thickness_m=ice_thickness_m,
        slush=slush,
        applied_at=applied_at,
        starts=starts,
        ice_reset=ice_reset,
        snow_reset=snow_reset,
    )


def test_measurement_text_names_values_while_effect_stays_apart() -> None:
    """Строка замера несёт одни данные, а след в расчёте живёт отдельно (1.6, 1.10, P7).

    «Лёд не измерен» — не ноль, а именно «не измерен» (P7): измерение толщины
    требует лунки, и владелец её не всегда пробивает. След замера (завёл ряд,
    вернул лёд к измеренной толщине, остался вне часов расчёта) — это работа
    расчёта, а не наблюдение: списка замеров он не засоряет и остаётся своим
    свойством ``effect_text``, которое берёт машинный канал (``json``).
    """
    unmeasured = _record(snow_depth_m=0.04, ice_thickness_m=None)
    assert unmeasured.values_text == "снег 4.0 см, лёд не измерен"
    assert unmeasured.applied is False
    assert "в расчёт не вошёл" in unmeasured.effect_text
    assert unmeasured.text(MOSCOW) == "2025-01-01 03:00 MSK — снег 4.0 см, лёд не измерен"

    starter = _record(applied_at=START, starts=True)
    assert starter.applied is True
    assert starter.values_text == "снег 3.0 см, лёд 11.0 см"
    assert starter.effect_text == "от него заведён расчёт (начало ряда)"
    assert starter.text(MOSCOW).endswith("— снег 3.0 см, лёд 11.0 см")

    late = _record(applied_at=START + timedelta(hours=3), ice_reset=True, snow_reset=True)
    assert "лёд заведён заново от измеренной толщины" in late.effect_text
    assert "снег заведён по замеру" in late.effect_text
    assert "в ряду встал с 2025-01-01T03:00:00+00:00" in late.effect_text
    assert "заведён" not in late.text(MOSCOW)

    idle = _record(snow_depth_m=0.0, ice_thickness_m=None, applied_at=START)
    assert "заводить оказалось нечего" in idle.effect_text


def test_measurement_without_ice_names_the_slush() -> None:
    """Замер «льда нет» (``ice_thickness_m: 0``): под снегом вода — снежура (1.6, 1.8.E п.9).

    Ноль льда — измерение, а не пропуск: владелец вышел на водоём и увидел воду под
    снегом. Такой замер возвращает лёд к нулю, поэтому след в расчёте говорит
    «лёд обнулён», а не «заведён» (P7), а величины — «льда нет, снежура N см»:
    словом о воде читателю видно, что лёд был не измерен нулём, а именно отсутствовал.
    """
    open_water = _record(snow_depth_m=0.02, ice_thickness_m=0.0, applied_at=START, ice_reset=True)
    assert open_water.values_text == "льда нет, снежура 2.0 см"
    assert "лёд обнулён по замеру: льда нет, снег лёг в воду (1.8.E п.9)" in open_water.effect_text

    bare_water = _record(snow_depth_m=0.0, ice_thickness_m=0.0, applied_at=START, ice_reset=True)
    assert bare_water.values_text == "льда нет, снега нет"

    # Замер «льда нет» вправе завести ряд: заводить его от нуля незачем, но это
    # единственное наблюдение, и началом ряда он быть не перестаёт (1.8.A).
    starter = _record(snow_depth_m=0.02, ice_thickness_m=0.0, applied_at=START, starts=True)
    assert starter.applied is True
    assert starter.effect_text == "от него заведён расчёт (начало ряда)"


def test_measurement_slush_names_the_wet_layer() -> None:
    """``slush`` в замере: слой пропитан водой — снежура, а место называет лёд (1.6, п.9).

    Владелец видит мокрый снег своими глазами, поэтому отчёт говорит «снежура» и там,
    где лёд под слоем есть: по слову видно состояние слоя, по льду — его место (лёд
    есть — снежура на льду, «льда нет» — в воде). След в расчёте тоже не молчит: слой
    заведён пропитанным, и в этом причина (P7).
    """
    on_ice = _record(slush=True, applied_at=START, snow_reset=True)
    assert on_ice.values_text == "снежура 3.0 см, лёд 11.0 см"
    assert on_ice.slush_layer is True
    assert on_ice.slush_in_water is False
    assert "снежура заведена по замеру: слой пропитан водой (1.8.E п.9)" in on_ice.effect_text

    unmeasured = _record(slush=True, snow_depth_m=0.04, ice_thickness_m=None)
    assert unmeasured.values_text == "снежура 4.0 см, лёд не измерен"

    # «Льда нет» — та же снежура, но без поля: место слоя называет вода (P7).
    in_water = _record(
        slush=True, ice_thickness_m=0.0, applied_at=START, ice_reset=True, snow_reset=True
    )
    assert in_water.values_text == "льда нет, снежура 3.0 см"
    assert in_water.slush_in_water is True
    assert in_water.effect_text.endswith("снежура заведена по замеру")

    # Пустой слой снежурой не бывает: пропитывать нечего (п.9).
    empty = _record(slush=True, snow_depth_m=0.0, applied_at=START, snow_reset=True)
    assert empty.values_text == "снег 0.0 см, лёд 11.0 см"
    assert empty.slush_layer is False
    assert empty.effect_text.endswith("снег заведён по замеру")


def test_measurement_names_the_soaked_bottom_of_the_layer() -> None:
    """Замер с названной толщиной низа несёт оба числа: сколько мокрого и сколько всего (ICE-132).

    Толщина снега в замере — толщина всего слоя, поэтому мокрые сантиметры без
    отдельного слова читались бы за весь снег: отчёт называет оба числа, а «всего»
    стоит там, чтобы их не спутали (P7, P2). Толщины довольно и без флага: владелец
    написал, сколько мокрого, и этого хватает, чтобы слой был снежурой (1.6).
    Низ, пропитанный на волосок (заливка впритык, 1.8.E п.9), отдельным числом не
    называется: в точности отчёта он печатался бы нулём — «мокрого нет» о слое,
    заливка которого на дорожке есть (P1, P7).
    """
    partial = _record(snow_depth_m=0.08, slush_depth_m=0.03, applied_at=START, snow_reset=True)
    assert partial.values_text == "снежура 3.0 см, всего снега 8.0 см, лёд 11.0 см"
    assert partial.text(MOSCOW).endswith("— снежура 3.0 см, всего снега 8.0 см, лёд 11.0 см")
    assert partial.slush is False  # толщины довольно: флага владелец не писал
    assert partial.slush_layer is True
    assert partial.slush_partial is True
    assert partial.effect_text == (
        "снежура заведена по замеру: низ слоя пропитан на 3.0 см из 8.0 см (1.8.E п.9)"
    )

    # Названы оба поля — они не спорят: толщина уточняет флаг, а не отменяет его.
    both = _record(snow_depth_m=0.08, slush=True, slush_depth_m=0.03)
    assert both.values_text == "снежура 3.0 см, всего снега 8.0 см, лёд 11.0 см"

    # Низ, который в точности отчёта печатается нулём, о себе молчит: слой назван
    # снежурой целиком — по числу видно, что отдельного мокрого слоя в нём нет.
    shallow = _record(snow_depth_m=0.08, slush_depth_m=0.0004)
    assert shallow.values_text == "снежура 8.0 см, лёд 11.0 см"
    assert shallow.slush_layer is True
    assert shallow.slush_partial is False
    # Низ, равный в этой точности толщине слоя, — то же самое: отдельное число сказало
    # бы «весь снег мокрый» дважды, а «всего снега» рядом с ним — ещё раз.
    whole = _record(snow_depth_m=0.08, slush_depth_m=0.08)
    assert whole.values_text == "снежура 8.0 см, лёд 11.0 см"
    assert whole.slush_partial is False

    # Замер без лунки — те же два числа и «лёд не измерен»: не измерено — не ноль (P7).
    unmeasured = _record(snow_depth_m=0.08, ice_thickness_m=None, slush_depth_m=0.03)
    assert unmeasured.values_text == "снежура 3.0 см, всего снега 8.0 см, лёд не измерен"

    # Слой в воде пропитан целиком, и место называет вода: низ тут ничего не добавляет.
    # Из конфига такая пара не приходит (её отбивает конфиг), но запись живёт сама по себе.
    in_water = _record(
        snow_depth_m=0.08,
        ice_thickness_m=0.0,
        slush_depth_m=0.03,
        applied_at=START,
        ice_reset=True,
        snow_reset=True,
    )
    assert in_water.values_text == "льда нет, снежура 8.0 см"
    assert in_water.effect_text.endswith("снежура заведена по замеру")

    # Машине толщина едет полем, а не только словом: по нему видно, сколько мокрого (FR-30).
    payload = json.loads(render_json(_report([_Case(measurements=(partial,))])))["locations"][0]
    assert payload["measurements"][0]["slush_depth_m"] == pytest.approx(0.03)
    assert payload["measurements"][0]["slush"] is False


def test_measurements_appear_in_every_format() -> None:
    """Хроника замеров выгружается всеми каналами: пунктом, строкой, столбцом, полями (1.6).

    Замеров у локации бывает несколько, и отчёт называет все (P7): по хронике
    видно, чем ряд подтверждён и чего в нём не хватает. Каждый канал показывает
    её своим способом, но одними и теми же данными — момент и измеренные величины
    (FR-30, P2), — а след в расчёте запись не несёт: его словами выгружает один
    ``json`` (поле ``effect``).
    """
    starter = _record(applied_at=START, starts=True)
    skipped = _record(
        moment=START + timedelta(days=2), snow_depth_m=0.05, ice_thickness_m=None, slush=True
    )
    report = _report([_Case(measurements=(starter, skipped))])
    item = report.locations[0]
    assert item.measurements == (starter, skipped)
    assert item.measurements_text == "; ".join(
        record.text(item.meta.timezone) for record in (starter, skipped)
    )

    console = render_console(report).splitlines()
    assert "Замеры:" in console
    assert f"  - Озеро Сенеж: {item.measurements_text}" in console

    markdown = render_markdown(report)
    # Хроника — один пункт «Замеры» со списком подпунктов (1.6, 1.10): у локации
    # замеров бывает несколько, и слово «Замер» на каждой записи повторяло бы себя.
    assert markdown.count("- **Замер") == 1
    assert "- **Замеры:**\n" in markdown
    for record in (starter, skipped):
        assert f"  - {record.text(item.meta.timezone)}" in markdown
    # Запись называет одни данные: следа в расчёте нет ни в md, ни в консоли, ни в csv.
    assert starter.effect_text not in markdown
    assert starter.effect_text not in "\n".join(console)
    assert skipped.effect_text not in item.measurements_text

    csv_rows = list(csv.reader(io.StringIO(render_csv(report))))
    cells = dict(zip(columns(report), csv_rows[1], strict=True))
    assert cells["measurements"] == item.measurements_text

    payload = json.loads(render_json(report))["locations"][0]
    assert [row["moment_utc"] for row in payload["measurements"]] == [
        "2025-01-01T00:00:00+00:00",
        "2025-01-03T00:00:00+00:00",
    ]
    assert payload["measurements"][0]["starts"] is True
    assert payload["measurements"][0]["applied"] is True
    assert payload["measurements"][0]["applied_at_utc"] == "2025-01-01T00:00:00+00:00"
    assert payload["measurements"][1]["ice_thickness_m"] is None
    assert payload["measurements"][1]["applied"] is False
    assert "в расчёт не вошёл" in payload["measurements"][1]["effect"]
    # Снежура едет и полем: машине она нужна так же, как человеку слово (1.8.E п.9).
    assert payload["measurements"][0]["slush"] is False
    assert payload["measurements"][1]["slush"] is True

    # Замеров нет — нет и раздела, и столбца: пустая строка сказала бы «не было» (P7).
    clean = _single()
    assert clean.locations[0].measurements == ()
    assert clean.measurement_lines == ()
    assert "Замеры:" not in render_console(clean)
    assert json.loads(render_json(clean))["locations"][0]["measurements"] == []


def test_axis_days_cover_the_report_window() -> None:
    """Ось суток — всё окно отчёта, а не только сутки ряда: у локаций окна она одна (ICE-94).

    Ряд локации короче окна (сутки выпали или ряд начался позже окна, как у старта
    по замеру): до ICE-94 ось картинки обрывалась на последних сутках разбивки, и
    графики водоёмов одного прогона шли разной шкалой — сравнивать их по
    горизонтали было нельзя. Сутки без данных остаются на оси пустыми столбцами
    (P7). Окно не названо — ось идёт непрерывным рядом суток разбивки.
    """
    window = (START, START + timedelta(days=6))
    full = _report([_Case(window=window)]).locations[0]
    short = _report([_Case(hours=48, window=window)]).locations[0]
    assert [row.day for row in short.daily] == [
        date(2025, 1, 1),
        date(2025, 1, 2),
        date(2025, 1, 3),
    ]
    assert full.axis_days() == short.axis_days()
    assert full.axis_days() == tuple(date(2025, 1, day) for day in range(1, 8))
    assert all_days(_report([_Case(hours=48, window=window)])) == full.axis_days()
    assert _single().locations[0].axis_days() == tuple(date(2025, 1, day) for day in range(1, 7))
    # Окно отчёта названо и в ``json``: машинный читатель выравнивает сутки по нему.
    payload = json.loads(render_json(_report([_Case(window=window)])))["locations"][0]
    assert payload["report_start_utc"] == "2025-01-01T00:00:00+00:00"
    assert payload["report_end_utc"] == "2025-01-07T00:00:00+00:00"
    assert json.loads(render_json(_single()))["locations"][0]["report_start_utc"] is None


def test_report_window_must_cover_the_days_of_the_breakdown() -> None:
    """Сутки разбивки вне окна отчёта — ошибка сборки, а не молчаливая обрезка (ICE-94).

    Ось картинки идёт по окну: сутки за окном сделали бы её длиннее остальных, а
    молча их отбросить значит потерять найденное (P7) — поэтому сборка падает.
    """
    case = _Case()
    detail = case.rank_input()
    entry = rank_locations([detail]).entries[0]
    with pytest.raises(ReportError, match="вне окна отчёта"):
        build_location_report(
            case.meta(),
            series=detail.series,
            states=detail.states,
            entry=entry,
            report_start=START + timedelta(days=2),
            report_end=START + timedelta(days=5),
        )
