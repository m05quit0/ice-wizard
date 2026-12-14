"""Проверки картинок мест: PNG, строки, клетки, ломаная и перенос величин (ICE-79, Q19).

Картинки мест отвечают на вопрос, которого нет в тексте отчёта: как локации
меняются местами со временем. Проверяются они теми же двумя способами, что график
водоёма: формат — числами (настоящий ``png``, ``IHDR`` и CRC, повторный рендер байт
в байт — NFR-8), а вёрстка — сценой примитивов. Вёрстку здесь и можно проверять
числами: она ничего не считает (P2), а берёт сутки отчёта и порядок локаций.

Поэтому проверки читают :class:`~icewizard.report.ranking_chart.RankingChart`:
места по суткам, числа в клетке строки своего места (ICE-99), вершины ломаной в
центрах этих же клеток, перенесённые величины серым числом, свой цвет ломаной у
каждой строки (ICE-85), заливку клетки по причине непригодности её суток (ICE-104) —
голубая «можно», розовая тонкий лёд, жёлтая снег глубже отсечки — с более тёмной
ступенью того же тона в субботу и воскресенье (ICE-105) и два
списка имён — рейтинги первой и последней колонок
(ICE-100). Данные — подставленные: ряд, состояния, ранжирование и
отчёт собираются теми же функциями, что в конвейере, поэтому картинка получается
из того же отчёта, что и в прогоне. Подписей под таблицей у картинки нет (ICE-121):
лист несёт заголовок, подзаголовок и саму таблицу, а высота его кончается полем
:data:`~icewizard.report.ranking_chart.BOTTOM_PAD`.

Таблиц в отчёте три (ICE-119) — по группам средней глубины водоёма, — поэтому
проверки берут таблицу своей группы (:func:`_table`), а набор по умолчанию держит все
локации в одной группе: правила вёрстки проверяются на тех же числах, что и до ICE-119,
а разбивка и её группы — отдельными проверками.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pytest
from icewizard.models.base import IceState
from icewizard.providers.base import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import (
    RankingInput,
    RankingParams,
    RankingThresholds,
    rank_locations,
)
from icewizard.report import (
    LocationMeta,
    LocationReport,
    Report,
    build_location_report,
    build_report,
    cm_value,
    font,
)
from icewizard.report.chart import (
    FORECAST_BAND,
    INK,
    MUTED,
    SEAM,
    SNOW_BLOCKED_CELL,
    SUITABLE_CELL,
    TABLE_GRID,
    UNSUITABLE_CELL,
    WEEKEND_SNOW_BLOCKED_CELL,
    WEEKEND_SUITABLE_CELL,
    WEEKEND_UNSUITABLE_CELL,
)
from icewizard.report.palette import (
    CONTRAST_TO_WHITE_MIN,
    DELTA_E_MIN,
    DISTINCT_LINES,
    contrast_to_white,
    delta_e,
    line_color,
    line_colors,
)
from icewizard.report.png import PNG_SIGNATURE, read_png
from icewizard.report.ranking_chart import (
    BOTTOM_PAD,
    CELL_BLOCK_ICE,
    CELL_BLOCK_SNOW,
    DEEP_KEY,
    DEPTH_GROUP_TITLES,
    HALF_HEIGHT,
    LABEL_GAP,
    MAX_DAYS,
    MEDIUM_KEY,
    MEDIUM_MAX_M,
    RANKING_IMAGE_PREFIX,
    SHALLOW_KEY,
    SHALLOW_MAX_M,
    SHEET_MARGIN_SHARE,
    TABLE_WIDTH_SHARE,
    TITLE,
    TITLE_GROUP_SEPARATOR,
    TITLE_SIZE,
    UNKNOWN_KEY,
    RankingChart,
    RankingRow,
    RankingTable,
    depth_group,
    ranking_png,
    ranking_tables,
)
from icewizard.report.raster import WHITE, Color, Line, Rect, Text
from icewizard.report.texts import CHART_NOTE
from icewizard.snow import SnowParams
from icewizard.state import integrate

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
MOSCOW = "Europe/Moscow"
ARCHIVE_HOURS = 72
FORECAST_HOURS = 72
HOURS = ARCHIVE_HOURS + FORECAST_HOURS
#: Момент расчёта: сутки 03.01 по московскому времени — сутки расчёта в шапке.
GENERATED = datetime(2025, 1, 3, 6, tzinfo=UTC)
#: Сутки 05.01 в поясе локации: UTC 04.01 21:00 … 05.01 20:00 (МСК = UTC+3).
DAY_5_HOURS = range(93, 117)
#: Сутки 01.01 в поясе локации: UTC 01.01 00:00 … 20:00 (окно началось в 03:00 МСК).
DAY_1_HOURS = range(0, 21)
#: Окно, которое обрывается на сутках 05.01: дальше у локации данных нет вовсе.
SHORT_HOURS = 117
DAY_3 = date(2025, 1, 3)
DAY_5 = date(2025, 1, 5)
LAST_DAY = date(2025, 1, 7)
ATTRIBUTION = "rp5.ru, станция ВМО 27612 — данные ООО «Расписание Погоды»"
FORECAST_ATTRIBUTION = "Open-Meteo.com — CC BY 4.0 (ссылка на источник обязательна)"
POINT = "станция ВМО 27612"
#: Короткая подпись архива (ICE-91) — та же лицензия без точки данных: точка у каждого
#: водоёма своя (FR-03), её называет сводка отчёта, а не сама подпись источника.
SOURCE_SHORT = "rp5.ru — данные ООО «Расписание Погоды»"
#: Сводка источников локации так, как её собирает конвейер: архив и прогноз (ICE-91).
SOURCE_SUMMARY = f"{SOURCE_SHORT}; {FORECAST_ATTRIBUTION}"
#: Средняя глубина локаций набора, м (FR-02): все они одной группы, поэтому таблица в
#: наборе одна, а правила вёрстки проверяются теми же числами, что и до ICE-119.
DEPTH_M = 6.5


@dataclass(frozen=True)
class _Case:
    """Локация проверки: чем она отличается в ряду и как описана в отчёте (FR-32).

    ``min_ice_m`` — порог локации из конфига (ICE-34): им проверяется строка вне
    рейтинга целевого момента. Исключение должно быть предсказуемым, а не
    следствием физики: иначе проверка «строка вне рейтинга всё равно нарисована
    своей ломаной» сломалась бы от смены модели.
    """

    location_id: str
    name: str
    temp_c: float = -10.0
    h_ice_m: float = 0.10
    min_ice_m: float = 0.07
    drop: range | None = None
    hours: int = HOURS
    snow: bool = False
    forecast: bool = True
    depth_m: float | None = DEPTH_M
    """Средняя глубина водоёма, м (FR-02): по ней локация попадает в свою таблицу (ICE-119)."""

    point: str = POINT
    """Точка данных локации (FR-03): подвал таблицы называет точки данных своих локаций."""


def _point(index: int, case: _Case) -> HourlyPoint:
    """Час подставленного ряда: мороз с суточным ходом, ветер, облачность, снег."""
    return HourlyPoint(
        time_utc=START + timedelta(hours=index),
        temp_c=round(case.temp_c + 3.0 * math.sin(index / 24 * 2 * math.pi), 1),
        wind_ms=float(3 + index % 5),
        cloud_fraction=round((index % 10) / 10, 2),
        snowfall_kg_m2=0.5 if case.snow and index % 37 == 0 else None,
    )


def _location(case: _Case) -> RankingInput:
    """Прогон локации так, как его собирает конвейер: ряд, состояния и пороги (FR-06).

    Часы выбрасываются из ряда, а не подменяются нулём: дыра в данных обязана
    остаться дырой и дойти до картинки пропуском, а не нулём (P7).
    """
    points = [
        _point(index, case)
        for index in range(case.hours)
        if case.drop is None or index not in case.drop
    ]
    forecast_from = START + timedelta(hours=ARCHIVE_HOURS) if case.forecast else None
    series = HourlySeries.from_points(
        points,
        source=ATTRIBUTION,
        kind=SeriesKind.MERGED,
        seams=() if forecast_from is None else (forecast_from,),
    )
    states = integrate(
        series.to_forcing(),
        model="energy",
        init_state=IceState(h_ice_m=case.h_ice_m),
        snow=SnowParams(),
    )
    return RankingInput(
        location_id=case.location_id,
        name=case.name,
        series=series,
        states=states,
        thresholds=RankingThresholds(
            min_ice_m=case.min_ice_m, comfortable_ice_m=0.10, snow_max_m=0.05
        ),
        forecast_from=forecast_from,
        timezone=MOSCOW,
    )


def _meta(item: RankingInput, case: _Case) -> LocationMeta:
    """Паспорт локации: имя, пояс и средняя глубина (FR-02), сводка источника (FR-32).

    Одни и те же поля читают и таблицы мест, и карточка локации: глубина решает, в чью группу
    попадёт водоём (ICE-119), а сводку источника печатает подвал отчёта.
    """
    return LocationMeta(
        location_id=item.location_id,
        name=item.name,
        timezone=item.timezone,
        provider_id="rp5",
        provider_type="rp5",
        point=case.point,
        depth_m=case.depth_m,
        archive_attribution=ATTRIBUTION,
        forecast_attribution=FORECAST_ATTRIBUTION,
        source_summary=SOURCE_SUMMARY,
        initial_state="замер 2024-12-01 (9 см)",
    )


def _report(
    cases: Sequence[_Case],
    *,
    generated_at: datetime = GENERATED,
    window: tuple[datetime, datetime] | None = None,
) -> Report:
    """Отчёт целиком: ранжирование, карточки локаций и сборка (шаги 6 и 7, FR-26).

    Порог покрытия снижен намеренно: у локации с пропущенными сутками покрытие
    ниже умолчания, а проверке нужна её строка и её место, а не причина
    исключения. Само ранжирование — то же, что в конвейере (ICE-42): подменять
    порядок выдуманным значило бы проверять не ту картинку. ``window`` — окно
    отчёта, по которому строится ось суток (ICE-94): столбцы картинки берутся из
    него, а не из суток с данными.
    """
    inputs = [_location(case) for case in cases]
    ranking = rank_locations(inputs, params=RankingParams(min_coverage=0.5))
    by_id = {item.location_id: item for item in inputs}
    cases_by_id = {case.location_id: case for case in cases}
    details = {
        entry.location_id: build_location_report(
            _meta(by_id[entry.location_id], cases_by_id[entry.location_id]),
            series=by_id[entry.location_id].series,
            states=by_id[entry.location_id].states,
            entry=entry,
            thresholds=by_id[entry.location_id].thresholds,
            forecast_from=by_id[entry.location_id].forecast_from,
            report_start=None if window is None else window[0],
            report_end=None if window is None else window[1],
        )
        for entry in ranking.entries
    }
    return build_report(
        generated_at=generated_at,
        model="energy",
        step_seconds=3600.0,
        ranking=ranking,
        thresholds=RankingThresholds(),
        details=details,
    )


def _cases() -> tuple[_Case, ...]:
    """Локации проверки: разные морозы, дыра в сутках, обрыв ряда и строка вне рейтинга.

    Морозы разные не для красоты: место в клетке считается по толщине этих суток,
    поэтому у локаций разной толщины место со временем меняется — именно это и
    рисует ломаная (Q19).
    """
    return (
        _Case("senezh", "Озеро Сенеж", temp_c=-8.0, h_ice_m=0.14),
        _Case("beloe", "Озеро Белое", temp_c=-15.0, h_ice_m=0.10, snow=True),
        _Case("tihvino", "Озеро Тихвино", temp_c=-10.0, h_ice_m=0.12, drop=DAY_5_HOURS),
        _Case("dalnee", "Озеро Дальнее", temp_c=-9.0, h_ice_m=0.11, drop=DAY_1_HOURS),
        _Case("krivoe", "Озеро Кривое", temp_c=-11.0, h_ice_m=0.09, hours=SHORT_HOURS),
        _Case("glubokoe", "Озеро Глубокое", temp_c=-7.0, h_ice_m=0.13, min_ice_m=0.5),
    )


def _table(report: Report | None = None) -> RankingTable:
    """Таблица мест отчёта: её отсутствие — уже ошибка, а не случай проверки (P7).

    У набора по умолчанию таблица одна: все его локации — одной группы глубины.
    """
    tables = ranking_tables(_report(_cases()) if report is None else report)
    assert len(tables) == 1
    return tables[0]


def _chart(report: Report | None = None) -> RankingChart:
    """Сцена таблицы мест: сцену отдаёт таблица группы, вёрстку она не меняет (ICE-119)."""
    return _table(report).chart


def _row(chart: RankingChart, location_id: str) -> RankingRow:
    """Строка локации: по ней видны места, клетки и ломаная этой локации (Q19)."""
    for row in chart.rows:
        if row.location_id == location_id:
            return row
    raise AssertionError(f"строки локации {location_id!r} на картинке нет")


def _item(report: Report, location_id: str) -> LocationReport:
    """Карточка локации в отчёте: по ней сверяются величины клеток (P2)."""
    for item in report.locations:
        if item.location_id == location_id:
            return item
    raise AssertionError(f"карточки локации {location_id!r} в отчёте нет")


def _text_at(chart: RankingChart, x: float, y: float) -> Text:
    """Подпись, отцентрованная в точке: числа клеток стоят каждое в своей половине."""
    found = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Text)
        and prim.align == "center"
        and prim.valign == "middle"
        and (prim.x, prim.y) == (x, y)
    ]
    assert len(found) == 1, f"в точке ({x}, {y}) подписей: {len(found)}"
    return found[0]


def _chunks(data: bytes) -> tuple[bytes, ...]:
    """Имена чанков PNG: по ним видно, что постороннего в файле нет.

    Формат даёт ноль возможностей для ссылок и скриптов, но проверяется это
    структурой, а не поиском подстроки: у сжатого потока байты любые.
    """
    tags: list[bytes] = []
    position = len(PNG_SIGNATURE)
    while position + 12 <= len(data):
        (length,) = struct.unpack(">I", data[position : position + 4])
        tags.append(data[position + 4 : position + 8])
        position += 12 + length
    return tuple(tags)


# --- Формат файла: настоящий PNG (ICE-79, NFR-8) -------------------------------


def test_ranking_png_is_real_png() -> None:
    """Картинка — настоящий ``png``: подпись, ``IHDR`` с размером сцены и живые пиксели."""
    chart = _chart()
    data = ranking_png(_table())
    assert data.startswith(PNG_SIGNATURE)
    assert _chunks(data)[0] == b"IHDR" and _chunks(data)[-1] == b"IEND"
    assert set(_chunks(data)) <= {b"IHDR", b"tEXt", b"IDAT", b"IEND"}
    width, height, pixels = read_png(data)
    assert (width, height) == (chart.width, chart.height)
    assert len(pixels) == width * height * 3
    drawn = sum(
        1 for index in range(0, len(pixels), 3) if pixels[index : index + 3] != bytes(WHITE)
    )
    assert 0 < drawn < width * height  # лист не пустой и не залит под ноль


def test_ranking_png_is_deterministic() -> None:
    """Один вход — один выход: та же таблица даёт байт в байт ту же картинку (NFR-8)."""
    table = _table()
    assert ranking_png(table) == ranking_png(table)


def test_report_without_days_has_no_ranking_tables() -> None:
    """Отчёт без суток таблиц не получает: без суток таблица сказала бы «мест нет» (P7)."""
    empty = Report(
        generated_at=GENERATED,
        model="energy",
        step_seconds=3600.0,
        thresholds=RankingThresholds(),
        locations=(),
    )
    assert ranking_tables(empty) == ()
    blank = _report([_Case("senezh", "Озеро Сенеж", hours=0)])
    assert blank.locations and blank.locations[0].daily == ()
    assert ranking_tables(blank) == ()


def test_table_addresses_are_built_from_its_group() -> None:
    """Имя файла и ключ ссылки собраны из группы: своего ``location_id`` у таблицы нет (ICE-79)."""
    table = _table()
    assert table.group == MEDIUM_KEY
    assert table.key == f"{RANKING_IMAGE_PREFIX}-{MEDIUM_KEY}" == "ranking-medium"
    assert table.file_name == "ranking-medium.png"
    # Ключ не может совпасть с ``location_id``: тогда ссылка ``md`` увела бы не туда.
    assert table.key == table.file_name.removesuffix(".png")



# --- Разбивка на таблицы по средней глубине (ICE-119) --------------------------


def _groups(report: Report) -> dict[str, RankingTable]:
    """Таблицы отчёта по ключам групп: по ним видно, кто в какой таблице оказался."""
    return {table.group: table for table in ranking_tables(report)}


def _places_of(table: RankingTable, index: int) -> list[int]:
    """Места строк таблицы в столбце ``index``: прочерк («места нет») в список не идёт (P7)."""
    places = (row.place[index] for row in table.chart.rows)
    return [place for place in places if place is not None]


def _mixed_depth_report() -> Report:
    """Отчёт из четырёх водоёмов: по одному мелкому и глубокому, два средних (ICE-119)."""
    return _report(
        (
            _Case("melkoe", "Озеро Мелкое", temp_c=-8.0, h_ice_m=0.14, depth_m=4.0),
            _Case("srednee", "Озеро Среднее", temp_c=-15.0, h_ice_m=0.10, depth_m=6.0),
            _Case("krupnoe", "Озеро Крупное", temp_c=-9.0, h_ice_m=0.11, depth_m=15.0),
            _Case("glubokoe", "Озеро Глубокое", temp_c=-7.0, h_ice_m=0.13, depth_m=40.0),
        )
    )


def test_depth_group_boundaries_are_five_and_fifteen() -> None:
    """Границы групп — 5 и 15 м: 5 м ещё неглубокое, а 15 м ещё среднее (ICE-119).

    Водоём без глубины в паспорте не угадывается в чужую группу: у него своя, и она честно
    названа (P7) — в прогоне такого не бывает (`locations[].depth_m` обязателен, 1.6).
    """
    assert depth_group(0.0) == depth_group(SHALLOW_MAX_M) == SHALLOW_KEY
    assert depth_group(SHALLOW_MAX_M + 0.1) == depth_group(MEDIUM_MAX_M) == MEDIUM_KEY
    assert depth_group(MEDIUM_MAX_M + 0.1) == DEEP_KEY
    assert depth_group(None) == UNKNOWN_KEY
    assert set(DEPTH_GROUP_TITLES) == {SHALLOW_KEY, MEDIUM_KEY, DEEP_KEY, UNKNOWN_KEY}


def test_tables_are_split_by_mean_depth() -> None:
    """Таблица мест рисуется на каждую группу глубины, и место в ней своё (ICE-119).

    Место в клетке считается по величинам этих суток, а величины — у локаций своей
    группы: таблица из двух строк знает места 1 и 2, а не 2 и 3. Порядок таблиц — от
    мелких к глубоким: так их и читают, от мели к глубине.
    """
    report = _mixed_depth_report()
    assert [table.group for table in ranking_tables(report)] == [SHALLOW_KEY, MEDIUM_KEY, DEEP_KEY]
    groups = _groups(report)
    assert [row.name for row in groups[SHALLOW_KEY].chart.rows] == ["Озеро Мелкое"]
    assert {row.name for row in groups[MEDIUM_KEY].chart.rows} == {
        "Озеро Среднее",
        "Озеро Крупное",
    }
    assert [row.name for row in groups[DEEP_KEY].chart.rows] == ["Озеро Глубокое"]
    medium = groups[MEDIUM_KEY]
    assert sorted(_places_of(medium, medium.chart.start_index)) == [1, 2]
    for group in (SHALLOW_KEY, DEEP_KEY):
        assert _places_of(groups[group], groups[group].chart.start_index) == [1]




def test_tables_share_the_same_day_axis_and_sheet() -> None:
    """Ось суток и мера листа у всех таблиц одни: столбцы стоят столбец в столбец (ICE-94, ICE-120).

    Колонка имён, столбцы суток и поля у таблиц общие: мера листа одна на отчёт
    (:func:`_layout`), иначе таблицы одного прогона вышли бы разного роста при одном
    шрифте — в ``md`` рядом, а в ``pdf`` с разным масштабом вписывания в лист.
    """
    charts = [table.chart for table in ranking_tables(_mixed_depth_report())]
    assert len(charts) > 1
    first = charts[0]
    for chart in charts:
        assert chart.days == first.days
        assert chart.x_right - chart.x_left == first.x_right - first.x_left
        assert chart.width == first.width
        assert chart.day_width == first.day_width
        assert chart.x_left == first.x_left
        assert chart.margin == pytest.approx(first.margin)


def test_table_takes_eighty_percent_of_the_sheet() -> None:
    """Таблица с колонками имён занимает 80% ширины листа, поля — по десятой части (ICE-120).

    Считается по одной таблице отчёта: у набора по умолчанию она одна, поэтому имена
    таблицы и есть самые длинные имена отчёта — оба края блока доходят до своих полей.
    """
    chart = _chart()
    # Лист — целые пиксели, поэтому 80% и поле сходятся с долями ширины в пределах
    # полупикселя: таблица занимает ровно 80%, а остаток делится полями поровну.
    assert chart.table_width == pytest.approx(chart.width * TABLE_WIDTH_SHARE, abs=0.5)
    assert chart.margin == pytest.approx(chart.width * SHEET_MARGIN_SHARE, abs=0.5)
    assert chart.width - chart.table_width == pytest.approx(2 * chart.margin)
    right_width = max(font.text_width(text) for text in chart.right_labels)
    left_width = max(
        font.text_width(prim.text)
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.align == "right"
    )
    # Блок начинается колонкой имён и кончается списком имён: левое имя — у левого поля,
    # правое — у правого, а столбцы суток стоят между ними.
    assert chart.x_left - LABEL_GAP - left_width == pytest.approx(chart.margin)
    assert chart.right_labels_x + right_width == pytest.approx(chart.width - chart.margin)


def test_sheet_is_measured_by_the_longest_name_of_the_report() -> None:
    """Лист у таблиц один и меряется по самому длинному имени всего отчёта (ICE-120).

    Своя колонка имён у каждой таблицы сдвинула бы её столбцы суток: таблицы одного
    прогона читают столбец в столбец (ICE-94), поэтому колонка у них общая — по самому
    длинному имени отчёта, а короткие имена группы просто не доходят до её края.
    """
    report = _report(
        (
            _Case("melkoe", "Озеро Мелкое", depth_m=4.0),
            _Case("glubokoe", "Озеро Очень Длинное Название Глубокое", depth_m=40.0),
        )
    )
    tables = ranking_tables(report)
    assert [table.group for table in tables] == [SHALLOW_KEY, DEEP_KEY]
    short, long = tables  # порядок таблиц — от мелких к глубоким: короткое имя, длинное
    assert long.chart.width == short.chart.width
    assert long.chart.x_left == short.chart.x_left
    assert long.chart.margin == pytest.approx(short.chart.margin)

    def left_width(table: RankingTable) -> float:
        """Ширина самого длинного имени таблицы: по нему и видно, занят ли край блока."""
        return max(
            font.text_width(prim.text)
            for prim in table.chart.primitives
            if isinstance(prim, Text) and prim.align == "right"
        )

    assert left_width(long) > left_width(short)
    assert long.chart.left_labels_x - left_width(long) == pytest.approx(long.chart.margin)
    # Короткое имя до края колонки не доходит, но таблица стоит тем же листом: лист
    # меряется по всему отчёту, а не по своей группе.
    assert short.chart.left_labels_x - left_width(short) > short.chart.margin


def test_signature_lines_fit_the_table_block() -> None:
    """Подзаголовок стоит блоком таблицы и длиннее его не бывает (ICE-120).

    Подпись листа начинается тем же полем, что и колонка имён, и переносится по ширине
    таблицы: строка, уехавшая за блок, читалась бы как поле листа, а не как подпись.
    Строк этих три (окно, модель, списки), и все они — над таблицей: подписей под ней
    у картинки нет (ICE-121).
    """
    chart = _chart()
    lines = chart.subtitle
    assert lines
    assert all(font.text_width(line) <= chart.table_width for line in lines)
    xs = {
        prim.x
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.text in set(lines)
    }
    assert xs
    for x in xs:
        assert x == pytest.approx(chart.margin)


def test_title_fits_the_table_block() -> None:
    """Заголовок картинки уложен в блок: имя и группа читаются целиком (ICE-120).

    Заголовок набран кеглем :data:`TITLE_SIZE`, и имя группы (ICE-119) удлинило его вдвое:
    в одну строку блока он не входит, а до ICE-120 ещё и обрезался краем листа — каждая
    таблица на своём слове. Теперь группа стоит своей строкой, и обе строки кончаются до
    правого края блока (P7: картинка называет себя сама, и обрезанное имя не назвало бы).
    """
    chart = _chart()
    assert len(chart.title_lines) > 1  # имя картинки вместе с группой в строку не влезает
    assert chart.title_lines[0] == TITLE
    for line in chart.title_lines:
        assert font.missing_chars(line) == ()
        assert font.text_width(line, TITLE_SIZE) <= chart.table_width
    drawn = tuple(
        prim.text
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.size == TITLE_SIZE
    )
    assert drawn == chart.title_lines
    # Строки заголовка стоят друг под другом с шагом кегля, а подзаголовок — ниже них.
    tops = [
        prim.y
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.size == TITLE_SIZE
    ]
    assert tops == sorted(tops)
    assert len(set(tops)) == len(chart.title_lines)


def test_report_cards_keep_places_across_groups() -> None:
    """Карточки отчёта места не делят: сквозной рейтинг остаётся сквозным (ICE-119).

    Внутригрупповые места — только у картинок. Консоль, карточки локаций, ``csv`` и
    ``json`` держат рейтинг всего прогона (FR-26): иначе один и тот же водоём носил бы
    два разных места в одном отчёте, а место в карточке не совпало бы с местом в шапке.
    """
    report = _mixed_depth_report()
    assert [item.rank_text for item in report.locations] == ["1", "2", "3", "4"]
    places = sorted(
        place
        for table in ranking_tables(report)
        for place in _places_of(table, table.chart.start_index)
    )
    assert places == [1, 1, 1, 2]  # первый есть в каждой таблице, второго — только один


def test_table_names_its_group_in_heading_and_picture() -> None:
    """Группа названа и в подписи раздела, и в заголовке картинки: картинку шлют отдельно (P1)."""
    for table in ranking_tables(_mixed_depth_report()):
        assert table.heading == DEPTH_GROUP_TITLES[table.group]
        # Заголовок назван одной строкой и нарисован строками блока (ICE-120): имя картинки
        # с группой в одну строку не влезает, поэтому группа стоит своей строкой.
        assert table.chart.title == f"{TITLE}{TITLE_GROUP_SEPARATOR}{table.heading.upper()}"
        assert table.heading.upper() in " ".join(table.chart.title_lines)
        assert TITLE in table.chart.title_lines


def test_table_without_depth_is_honestly_named() -> None:
    """Паспорт без средней глубины не угадывается: таблица зовётся «Глубина не задана» (P7)."""
    report = _report(
        (
            _Case("senezh", "Озеро Сенеж", depth_m=None),
            _Case("melkoe", "Озеро Мелкое", temp_c=-15.0, h_ice_m=0.10, depth_m=4.0),
        )
    )
    groups = _groups(report)
    assert sorted(groups) == sorted([SHALLOW_KEY, UNKNOWN_KEY])
    assert [row.name for row in groups[UNKNOWN_KEY].chart.rows] == ["Озеро Сенеж"]


def test_group_without_days_has_no_table() -> None:
    """Группа без суток таблицы не получает: места без величин не рисуют (P7).

    У глубокого водоёма суток нет вовсе, поэтому таблица его группы не рисуется:
    пустая сказала бы «мест нет», хотя места есть — просто не в этой группе.
    """
    report = _report(
        (
            _Case("melkoe", "Озеро Мелкое", depth_m=4.0),
            _Case("glubokoe", "Озеро Глубокое", depth_m=40.0, hours=0),
        )
    )
    assert [table.group for table in ranking_tables(report)] == [SHALLOW_KEY]


def test_table_carries_nothing_under_it() -> None:
    """Под таблицей у картинки ничего нет: пояснения сняты ради высоты листа (ICE-121).

    Владелец: «Убери текстовые пояснения снизу на картинках под таблицами рейтинга.
    Пояснения не нужны, хочется добиться визуальной компактности прогнозов». До ICE-121
    под таблицей стоял подвал: что значит строка, клетка и ломаная, расшифровка заливки
    и ступени выходного, сводка источников своей группы и оговорка :data:`CHART_NOTE`.
    Теперь лист кончается полем :data:`BOTTOM_PAD` ниже последней строки, а оговорку и
    источники печатает отчёт (FR-37, FR-38): картинка отвечает за места по суткам, и
    ничего лишнего на ней не стоит. Что на листе осталось — это заголовок картинки с
    именем группы, подзаголовок (окно, модель, момент расчёта, число локаций) и таблица.
    """
    chart = _chart()
    under = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.y > chart.rows_bottom
    ]
    assert under == []  # ниже последней строки не нарисовано ни строки текста
    assert chart.height - chart.rows_bottom == pytest.approx(BOTTOM_PAD)
    words = " ".join(chart.labels)
    assert "ИСТОЧНИК" not in words
    assert CHART_NOTE not in words


# --- Вёрстка: строки, клетки, ломаная и перенос (ICE-79, Q19) ------------------


def test_rows_go_by_place_of_the_first_column() -> None:
    """Строки стоят по местам первой колонки, и список слева — её рейтинг (ICE-100, ICE-85).

    Первая колонка оси — начало окна: в ней ломаная начинается в своей строке, а
    подписи слева идут сверху вниз по её местам, поэтому номер перед именем был бы
    повторением порядка. Локация вне рейтинга целевого момента (у «Озера Глубокого»
    порог льда из конфига выше любого её льда) стоит в таблице наравне со всеми:
    картинка показывает всё окно прогноза, а не целевой момент, и место в этих сутках
    у неё есть (ICE-85).
    """
    chart = _chart()
    assert chart.days[chart.start_index] == chart.days[0] == date(2025, 1, 1)
    assert chart.days[chart.today_index or 0] == DAY_3
    starts = [row.place[chart.start_index] for row in chart.rows]
    known = sorted(place for place in starts if place is not None)
    assert known == list(range(1, len(known) + 1))  # сплошной ряд без дыр и повторов
    assert starts[: len(known)] == known  # места идут сверху вниз по возрастанию
    # Номер перед именем не печатается: место в списке и есть место этих суток, а у
    # строки без места в первой колонке стоит прочерк (ICE-100, P7).
    assert [row.label(chart.start_index) for row in chart.rows] == [
        row.name if row.place[chart.start_index] is not None else f"— {row.name}"
        for row in chart.rows
    ]
    # В первой колонке клетка строки — клетка той локации, которую строка называет:
    # в остальных столбцах имя у места другое, и кто там стоит, показывает ломаная
    # (ICE-99).
    for index, row in enumerate(chart.rows):
        assert row.cell_row(chart.start_index) == (
            None if row.place[chart.start_index] is None else index
        )
    # Строка вне рейтинга — в общем ряду мест, а не с прочерком: на картинке нет
    # понятия «исключён из рейтинга» (ICE-85).
    assert _row(chart, "glubokoe").place[chart.start_index] is not None
    # Подписи строк стоят в своих строках, а выровнены по правому краю — к таблице:
    # список читается как продолжение её первой колонки (ICE-100).
    for index, row in enumerate(chart.rows):
        label = next(
            text
            for text in chart.primitives
            if isinstance(text, Text)
            and text.text == row.label(chart.start_index)
            and text.align == "right"
        )
        assert label.x == pytest.approx(chart.left_labels_x)
        assert label.y == pytest.approx(chart.row_center(index))


def test_the_list_on_the_right_is_the_ranking_of_the_last_column() -> None:
    """Список справа — рейтинг последней колонки: имена сверху вниз по местам (ICE-100).

    Подписи справа стоят в строках своих мест, поэтому список читается как рейтинг
    последних суток окна: первое имя — место 1. Значит, по картинке видно и с чего
    окно началось (список слева), и чем кончилось (список справа). Локация без места
    в последней колонке в список не попадает: места у неё там нет, и номер
    придумывать нечего (P7).
    """
    chart = _chart()
    assert chart.days[chart.end_index] == chart.days[-1] == LAST_DAY
    ordered = sorted(
        (row.place[chart.end_index], row.name)
        for row in chart.rows
        if row.place[chart.end_index] is not None
    )
    assert chart.right_labels == tuple(name for _, name in ordered)
    assert len(chart.right_labels) == len(chart.rows)  # короткий ряд несёт место дальше (Q19)
    for place, name in enumerate(chart.right_labels, start=1):
        text = next(
            prim
            for prim in chart.primitives
            if isinstance(prim, Text)
            and prim.text == name
            and prim.align == "left"
            and prim.x == pytest.approx(chart.right_labels_x)
        )
        assert text.y == pytest.approx(chart.place_center(place))
    # Места за окно меняются, иначе два списка совпали бы и проверять было бы нечего.
    assert [row for row in chart.rows if row.place[chart.start_index] != row.place[chart.end_index]]


def test_places_change_over_days_and_stay_unique() -> None:
    """Ломаная показывает перестановки, а места в каждые сутки — ``1…N`` без повторов (Q19).

    Места считаются по всем локациям отчёта (ICE-85), поэтому проверка идёт по всем
    строкам: если бы порядок локаций не менялся, ломаная была бы рядом прямых линий,
    и проверять в ней было бы нечего. Проверка требует, чтобы хотя бы одна локация
    сменила место, и чтобы в каждые сутки места занимали ровно первые N номеров.
    """
    chart = _chart()
    rows = list(chart.rows)
    # К концу окна место есть у каждой строки: величина туда переносится (Q19).
    assert all(row.place[chart.end_index] is not None for row in rows)
    moved = [row for row in rows if len(set(row.place)) > 1]
    assert moved, "места ни разу не поменялись: ломаная ничего не показывает"
    for index in range(len(chart.days)):
        places = [row.place[index] for row in rows]
        known = sorted(place for place in places if place is not None)
        assert known == list(range(1, len(known) + 1))
        # Место в клетке есть тогда и только тогда, когда есть величина этих суток.
        for row in rows:
            assert (row.place[index] is None) == (row.ice_m[index] is None)


def test_place_line_has_vertices_in_cell_centers() -> None:
    """Вершины ломаной — центры клеток, и у каждой строки они своего цвета (Q19, P2, ICE-85).

    Вершина стоит в центре клетки, а не в её углу: так линия проходит между двумя
    числами (снег сверху, лёд снизу). Точка и отрезки до соседей обязаны попасть в
    сцену: вёрстка ничего не считает, и, значит, её можно проверить числами (P2).
    Цвет — принадлежность строки, а не общая краска: по нему и находится её ломаная
    (ICE-85).
    """
    chart = _chart()
    expected: list[tuple[float, float]] = []
    for row in chart.rows:
        points = chart.place_line(row)
        assert points == tuple(
            (chart.day_center(index), chart.place_center(place))
            for index, place in enumerate(row.place)
            if place is not None
        )
        expected.extend(points)
        vertices = sorted(
            (rect.x0 + 1.5, rect.y0 + 1.5)
            for rect in chart.primitives
            if isinstance(rect, Rect) and rect.color == row.color
        )
        assert vertices == sorted(points)
        segments = [
            prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == row.color
        ]
        assert len(segments) == max(0, len(points) - 1)
        assert all(segment.width == 2 for segment in segments)
    # Вершины в одни и те же сутки не совпадают: две локации не делят одно место.
    assert len(set(expected)) == len(expected)
    assert expected


def test_each_column_is_the_ranking_of_its_own_day() -> None:
    """Столбец — рейтинг своих суток, а числа едут по таблице вместе с ломаной (FR-26, ICE-99).

    Место считается по величинам этих суток, поэтому сверху вниз лёд не растёт —
    как и в рейтинге отчёта за эти сутки, — а клетка строки места принадлежит той
    локации, которая это место заняла. Строка картинки — место, а не локация:
    числа одной локации стоят в разных строках разных столбцов, но всегда там, где
    проходит её ломаная, иначе подпись и линия говорили бы разное.
    """
    chart = _chart()
    for index in range(len(chart.days)):
        by_place = {row.place[index]: row for row in chart.rows if row.place[index] is not None}
        ice: list[float] = []
        for place in range(1, len(by_place) + 1):
            value = by_place[place].ice_m[index]
            assert value is not None  # место есть только у локации с величиной этих суток
            ice.append(value)
        assert ice == sorted(ice, reverse=True)  # рейтинг FR-26, но по своим суткам
    # Локация, менявшая место, обязана переехать и клетками: строка клетки — место,
    # а не строка таблицы раз и навсегда.
    moved = [row for row in chart.rows if len({p for p in row.place if p is not None}) > 1]
    assert moved, "места ни разу не поменялись: клетки столбцов совпали бы со строками локаций"
    for row in moved:
        days = [index for index, place in enumerate(row.place) if place is not None]
        assert len({row.cell_row(index) for index in days}) > 1
        for index in days:
            row_index = row.cell_row(index)
            assert row_index is not None
            snow = _text_at(chart, chart.day_center(index), chart.half_center(row_index, 0))
            ice_text = _text_at(chart, chart.day_center(index), chart.half_center(row_index, 1))
            assert snow.text == row.snow_text(index)
            assert ice_text.text == row.ice_text(index)


def test_location_out_of_ranking_has_its_own_line() -> None:
    """Локация вне рейтинга целевого момента нарисована своей ломаной (ICE-85).

    Решение владельца: понятия «исключён из рейтинга» на картинке нет — исключение
    касается конкретных суток, а картинка показывает всё окно прогноза. Поэтому у
    локации вне рейтинга есть и места по суткам, и ломаная, и её величины в клетках.
    """
    chart = _chart()
    row = _row(chart, "glubokoe")
    assert row.place[chart.start_index] is not None
    assert chart.place_line(row)
    assert row.ice_text(chart.start_index) != ""  # величины свои, они и стоят в клетке
    assert row.color == line_color(chart.rows.index(row))


def test_each_row_has_its_own_color() -> None:
    """Цвет ломаной роздан по номеру строки и повторяется от прогона к прогону (ICE-85).

    Строка картинки — «место в списке»: одна и та же позиция обязана получать один и
    тот же цвет, поэтому палитра не пересобирается, а достраивается
    (:func:`icewizard.report.palette.line_colors`). Вершин и отрезков у каждой строки
    ровно столько, сколько их мест, — цветом строки видно, чья это линия.
    """
    chart = _chart()
    colors = [row.color for row in chart.rows]
    assert colors == list(line_colors(len(chart.rows)))
    assert len(set(colors)) == len(colors)
    # Цвет позиции не зависит от числа строк: палитра достраивается (ICE-85).
    assert list(line_colors(DISTINCT_LINES))[: len(colors)] == colors
    assert [row.color for row in _chart().rows] == colors  # повторная сборка — те же цвета (NFR-8)



def test_cell_texts_stand_in_their_halves() -> None:
    """В клетке два числа: снег в верхней половине, лёд в нижней, оба из отчёта (P2, Q19).

    Величины берутся из суток отчёта как есть: картинка ничего не пересчитывает, и
    число на ней обязано совпасть с числом в отчёте за те же сутки. Порядок — снег
    над льдом, как они лежат в природе (ICE-81). Клетка — место этих суток: её
    строку даёт место локации, и там же стоит вершина её ломаной (ICE-99).
    """
    report = _report(_cases())
    chart = _chart(report)
    row = _row(chart, "beloe")
    item = _item(report, "beloe")
    day = next(entry for entry in item.daily if entry.day == date(2025, 1, 4))
    index = chart.days.index(date(2025, 1, 4))
    place = row.place[index]
    assert place is not None
    row_index = row.cell_row(index)
    assert row_index is not None and row_index == place - 1
    assert chart.row_center(row_index) == pytest.approx(chart.place_center(place))
    snow = _text_at(chart, chart.day_center(index), chart.half_center(row_index, 0))
    ice = _text_at(chart, chart.day_center(index), chart.half_center(row_index, 1))
    assert ice.text == cm_value(day.h_ice_m)
    assert snow.text == cm_value(day.h_snow_m)
    assert ice.color == INK and snow.color == INK
    # Числа друг над другом внутри клетки: нижняя половина ровно на половину ниже.
    assert ice.y - snow.y == pytest.approx(chart.half_height)
    assert chart.cell_height == pytest.approx(2 * chart.half_height)
    # Строка текста в половине клетки не достаёт до вершины ломаной в её центре.
    assert chart.half_height / 2 > font.LINE / 2


def test_half_and_place_parameters_are_checked() -> None:
    """Половина клетки и место вне своих пределов — понятная ошибка, а не молчание (P7)."""
    chart = _chart()
    with pytest.raises(ValueError, match="половин в клетке две"):
        chart.half_center(0, 2)
    with pytest.raises(ValueError, match="места считаются с единицы"):
        chart.place_center(0)


def test_day_without_data_is_carried_and_muted() -> None:
    """Сутки без данных берут величину предыдущих и показываются серым (Q19, P7).

    Перенос — уговор картинки, а не ноль вместо пропуска: число остаётся прежним, а
    цвет говорит, что это не замер этих суток; о переносе сказано и в подвале.
    Клетка при этом едет вместе с местом этих суток (ICE-99): перенесённая величина
    получает место, посчитанное по ней же, а не остаётся в строке прошлых суток.
    """
    chart = _chart()
    row = _row(chart, "tihvino")
    index = chart.days.index(DAY_5)
    assert not row.is_carried(index - 1)
    assert row.is_carried(index)
    assert row.ice_m[index] == row.ice_m[index - 1]
    assert row.snow_m[index] == row.snow_m[index - 1]
    carried_index = row.cell_row(index)
    own_index = row.cell_row(index - 1)
    assert carried_index is not None and own_index is not None
    carried = _text_at(chart, chart.day_center(index), chart.half_center(carried_index, 0))
    own = _text_at(chart, chart.day_center(index - 1), chart.half_center(own_index, 0))
    assert carried.text == own.text
    assert carried.color == MUTED and own.color == INK
    # Перенесённое число не подменяет место: сутки с величиной место имеют (FR-26).
    assert row.place[index] is not None


def test_days_before_first_data_are_empty() -> None:
    """До первых данных клетка пуста, ломаная начинается позже: подставлять нечего (P7)."""
    chart = _chart()
    row = _row(chart, "dalnee")
    assert row.ice_m[0] is None and row.snow_m[0] is None and row.place[0] is None
    assert not row.is_carried(0)  # это не перенос: переносить было нечего
    assert row.ice_text(0) == "" and row.snow_text(0) == ""
    points = chart.place_line(row)
    assert points[0][0] == pytest.approx(chart.day_center(1))
    assert all(row.place[index] is not None for index in range(1, len(chart.days)))
    assert chart.place_line(_row(chart, "senezh"))[0][0] == pytest.approx(chart.day_center(0))


def test_days_after_the_run_are_carried_to_the_edge() -> None:
    """После конца ряда локации величина идёт дальше перенесённой: ломаная не рвётся (Q19)."""
    chart = _chart()
    row = _row(chart, "krivoe")
    last = len(chart.days) - 1
    assert chart.days[last] == LAST_DAY
    assert row.place[last] is not None  # у короткого ряда место тоже есть
    assert row.is_carried(last) and row.is_carried(last - 1)
    assert row.ice_m[last] == row.ice_m[chart.days.index(DAY_5)]
    assert chart.place_line(row)[-1][0] == pytest.approx(chart.day_center(last))


def test_axis_covers_the_report_window() -> None:
    """Столбцы картинки мест — всё окно отчёта: короткий ряд их не сжимает (ICE-94).

    Окно длиннее самого длинного ряда в отчёте. До ICE-94 столбцы кончались на
    последних сутках с данными, и у водоёмов одного прогона была разная шкала
    времени: места в клетках одних суток стояли под разными датами. Сутки за
    концом ряда берут величину предыдущих (Q19), но место на оси за ними есть.
    """
    window = (START, START + timedelta(days=8))
    chart = _chart(_report(_cases(), window=window))
    assert chart.days[0] == date(2025, 1, 1)
    assert chart.days[-1] == date(2025, 1, 9)
    last = len(chart.days) - 1
    row = _row(chart, "krivoe")
    assert row.is_carried(last) and row.place[last] is not None


def test_header_names_days_and_marks_the_run() -> None:
    """Шапка подписывает каждые сутки, а сутки расчёта — чернилами и пунктиром (FR-30)."""
    chart = _chart()
    captions = {f"{day.day:02d}.{day.month:02d}": index for index, day in enumerate(chart.days)}
    drawn = {
        prim.text: prim
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.align == "center" and prim.text in captions
    }
    assert set(drawn) == set(captions)
    for text, prim in drawn.items():
        index = captions[text]
        assert prim.x == pytest.approx(chart.day_center(index))
        assert prim.color == (INK if index == chart.today_index else MUTED)
    seams = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == SEAM and prim.dash
    ]
    assert len(seams) == 1
    assert seams[0].x0 == pytest.approx(chart.x_of(chart.today_index or 0))
    assert seams[0].dash == 5
    # Дата расчёта отмечена пунктиром вдвое толще решётки: на печати он виден, а
    # решётка под ним не превращается в частокол (FR-30).
    assert seams[0].width == 2
    assert all(
        prim.width == 1
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == TABLE_GRID
    )



# --- Ось, списки имён, подписи картинки и шрифт (FR-27, FR-37, FR-38, NFR-9) ---


def test_long_window_is_thinned_and_the_subtitle_says_so() -> None:
    """Длинное окно показывает не все сутки — и об этом сказано подзаголовком (FR-27).

    Лента за сезон не читается: столбцы пришлись бы уже чисел. Поэтому ось
    прорежена, но число суток окна и число показанных столбцов названы оба — иначе
    читатель решил бы, что суток в окне было меньше (P7). Говорит об этом один
    подзаголовок (ICE-121): подвала, где та же оговорка стояла второй раз, у картинки
    больше нет.
    """
    report = _report(
        [_Case("senezh", "Озеро Сенеж", hours=24 * 45)],
        generated_at=START + timedelta(days=20),
    )
    chart = _chart(report)
    whole = [row.day for row in _item(report, "senezh").daily]
    assert len(whole) > MAX_DAYS  # окно длиннее, чем помещается столбцов
    assert MAX_DAYS // 2 < len(chart.days) <= MAX_DAYS
    assert chart.days[0] == whole[0] and chart.days[-1] == whole[-1]
    gaps = {
        later - earlier for earlier, later in zip(chart.days, chart.days[1:], strict=False)
    }
    assert gaps == {timedelta(days=1), timedelta(days=2)}  # именно не подряд
    assert all(day in whole for day in chart.days)  # выдуманных суток на оси нет
    assert chart.today_index is not None
    assert chart.days[chart.today_index] == (START + timedelta(days=20)).date()
    subtitle = " ".join(chart.subtitle)
    assert f"СУТОК: {len(whole)}" in subtitle
    assert f"ПОКАЗАНО СТОЛБЦОВ: {len(chart.days)}" in subtitle


def test_short_window_shows_every_day_without_a_note() -> None:
    """Короткое окно показывает все сутки: о прореживании и столбцах молчат (P7)."""
    chart = _chart()
    assert len(chart.days) == len(_item(_report(_cases()), "senezh").daily) == 7
    assert "ПОКАЗАНО СТОЛБЦОВ" not in " ".join(chart.subtitle)


def test_history_run_has_no_today_column_or_seam() -> None:
    """Прогон за прошлое: суток расчёта в окне нет — ни пунктира, ни чужой даты (P7).

    Списки имён названы сутками оси, а не «сегодня»: первой колонкой окна и
    последней (ICE-100). Подписать «сегодня» вчерашние сутки было бы неправдой, а
    пунктир на чужом столбце — обманом: суток расчёта в окне прогона за прошлое нет
    вовсе, и картинка об этом молчит.
    """
    past = _chart(_report(_cases(), generated_at=datetime(2025, 2, 20, 6, tzinfo=UTC)))
    assert past.today_index is None
    assert past.start_index == 0 and past.end_index == len(past.days) - 1
    assert past.days[past.start_index] == date(2025, 1, 1)
    assert past.days[past.end_index] == LAST_DAY
    assert not [pri for pri in past.primitives if isinstance(pri, Line) and pri.color == SEAM]
    assert "СЛЕВА — МЕСТА НА 01.01.2025, СПРАВА — НА 07.01.2025" in " ".join(past.subtitle)
    # Конец окна назван списком из шести имён: строка вне рейтинга — тоже строка окна
    # (ICE-85), и место у неё к концу окна есть (Q19).
    assert len(past.right_labels) == len(past.rows) == 6

    early = _chart(_report(_cases(), generated_at=datetime(2024, 12, 20, 6, tzinfo=UTC)))
    assert early.today_index is None
    assert early.start_index == 0 and early.end_index == len(early.days) - 1
    assert early.days[early.start_index] == date(2025, 1, 1)
    assert "СЛЕВА — МЕСТА НА 01.01.2025, СПРАВА — НА 07.01.2025" in " ".join(early.subtitle)


#: То́на клетки: три ответа про её сутки — можно кататься, лёд тоньше порога локации,
#: снег глубже её отсечки (ICE-104), — и у каждого своя ступень для выходных (ICE-105).
#: Семейство тона отвечает за состояние клетки, ступень внутри семейства — за день недели,
#: и первым в семействе идёт будний тон, вторым — выходной.
SUITABLE_TONES = (SUITABLE_CELL, WEEKEND_SUITABLE_CELL)
UNSUITABLE_TONES = (UNSUITABLE_CELL, WEEKEND_UNSUITABLE_CELL)
SNOW_BLOCKED_TONES = (SNOW_BLOCKED_CELL, WEEKEND_SNOW_BLOCKED_CELL)
CELL_FAMILIES = (SUITABLE_TONES, UNSUITABLE_TONES, SNOW_BLOCKED_TONES)
CELL_TONES = SUITABLE_TONES + UNSUITABLE_TONES + SNOW_BLOCKED_TONES


def _tones_of(block: str | None) -> tuple[Color, ...]:
    """Семейство тонов клетки по причине её непригодности (ICE-104).

    ``None`` — годна, :data:`CELL_BLOCK_SNOW` — снег глубже отсечки, а прочее — тонкий лёд
    (или его нет): иных причин у клетки нет, и каждая читается своим семейством тонов.
    """
    if block is None:
        return SUITABLE_TONES
    if block == CELL_BLOCK_SNOW:
        return SNOW_BLOCKED_TONES
    return UNSUITABLE_TONES


def test_grid_frames_the_table() -> None:
    """Решётка идёт по границам столбцов и клеток и видна на заливке (FR-26, FR-30, ICE-105).

    Решётка таблицы — не сетка графика: её линии лежат на заливке клетки, а не на белой
    бумаге, и прежний тон линий графика сливался с нею (ΔE 6.3 до пригодной клетки против
    порога :data:`~icewizard.report.palette.DELTA_E_MIN` 20). Краска у всей решётки одна:
    у таблицы нет дорожек и осей, поэтому рамка — та же линия клетки, только крайняя, а
    верх таблицы — горизонталь над шапкой.
    """
    chart = _chart()
    vertical = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == TABLE_GRID and prim.x0 == prim.x1
    ]
    assert sorted(prim.x0 for prim in vertical) == [
        pytest.approx(chart.x_of(index)) for index in range(len(chart.days) + 1)
    ]
    assert all(
        prim.y0 == pytest.approx(chart.header_top) and prim.y1 == pytest.approx(chart.rows_bottom)
        for prim in vertical
    ), "вертикаль решётки идёт через шапку: от верха таблицы до её низа"
    horizontal = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == TABLE_GRID and prim.y0 == prim.y1
    ]
    assert sorted(prim.y0 for prim in horizontal) == [pytest.approx(chart.header_top)] + [
        pytest.approx(chart.rows_top + index * chart.cell_height)
        for index in range(len(chart.rows) + 1)
    ]
    assert all(
        prim.x0 == pytest.approx(chart.x_left) and prim.x1 == pytest.approx(chart.x_right)
        for prim in horizontal
    )
    # «Сливается с фоном» — это расстояние до заливки: решётку читают границей клетки, и
    # меряет это палитра (ICE-87), а не глаз. Чужой линией решётка тоже не читается: до
    # ближайшего цвета ломаной — не меньше порога.
    assert contrast_to_white(TABLE_GRID) >= CONTRAST_TO_WHITE_MIN
    for tone in CELL_TONES:
        assert delta_e(TABLE_GRID, tone) >= DELTA_E_MIN, f"решётка сливается с заливкой {tone}"
    worst = min(delta_e(TABLE_GRID, color) for color in line_colors(DISTINCT_LINES))
    assert worst >= DELTA_E_MIN, f"решётка читается цветом чужой ломаной: ΔE {worst:.1f}"


def _fill_at(chart: RankingChart, row: RankingRow, index: int) -> Rect:
    """Заливка клетки этих суток: по ней читается пригодность суток (ICE-104)."""
    row_index = row.cell_row(index)
    assert row_index is not None
    found = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Rect)
        and prim.x0 == pytest.approx(chart.x_of(index))
        and prim.y0 == pytest.approx(chart.rows_top + row_index * chart.cell_height)
    ]
    assert len(found) == 1, (
        f"у клетки {row.location_id} суток {chart.days[index]} заливок: {len(found)}"
    )
    return found[0]


def test_cell_is_filled_by_the_suitability_of_its_day() -> None:
    """Клетка залита по причине непригодности своих суток (ICE-104).

    Причин две, и тон клетки отвечает про каждую: голубая — можно кататься, розовая — лёд
    тоньше порога локации или его нет, жёлтая — снег на льду глубже отсечки. Пригодность
    считается по порогам той локации, чьи числа в клетке стоят, — и по тем же признакам, что
    отсекают локацию из рейтинга (FR-25). В наборе проверки лёд «Озера Глубокое» (15–24 см)
    не дотягивает до её порога 50 см, и все её клетки розовые, хотя такой же лёд у остальных
    по общим порогам пригоден: заливка отвечает про локацию этих чисел, а не про водоём
    вообще. И отвечает она за каждые сутки отдельно: у «Озера Дальнее» первые сутки без
    данных — клетки нет вовсе, и заливать нечего (P7), а клетка, перенёсшая величину с
    прошлых суток, залита по той самой величине, что в ней стоит (Q19).

    Заливка накрывает ровно свою клетку и лежит первой — под решёткой, ломаной, числами и
    датами (ICE-99): тон задаёт фон, а нарисованное на нём остаётся на виду. Ступень
    выходного здесь не проверяется: за неё отвечает своя проверка (ICE-105), а эта читает
    семейство тона — состояние клетки.
    """
    chart = _chart()
    fills = [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color in CELL_TONES
    ]
    cells = [
        (row, index)
        for row in chart.rows
        for index in range(len(chart.days))
        if row.cell_row(index) is not None
    ]
    assert len(fills) == len(cells)  # заливка есть у каждой клетки и только у клетки
    for row, index in cells:
        fill = _fill_at(chart, row, index)
        assert fill.x1 - fill.x0 == pytest.approx(chart.day_width)
        assert fill.y1 - fill.y0 == pytest.approx(chart.cell_height)
        family = _tones_of(row.cell_block(index))
        assert fill.color in family
    # Направление правила: решает порог самой локации, а не общий порог прогона.
    assert all(
        _fill_at(chart, _row(chart, "glubokoe"), index).color in UNSUITABLE_TONES
        for index in range(len(chart.days))
    )
    assert all(
        _fill_at(chart, _row(chart, "senezh"), index).color in SUITABLE_TONES
        for index in range(len(chart.days))
    )
    # Клетки без данных нет — и заливки на её месте тоже; у суток с данными есть.
    dalnee = _row(chart, "dalnee")
    assert dalnee.cell_row(0) is None
    assert _fill_at(chart, dalnee, 1).color in SUITABLE_TONES
    painted = [index for index, prim in enumerate(chart.primitives) if prim in fills]
    inked = [
        index
        for index, prim in enumerate(chart.primitives)
        if isinstance(prim, Line) or (isinstance(prim, Text) and prim.align == "center")
    ]
    assert painted and max(painted) < min(inked)


def test_weekend_columns_are_shaded_darker() -> None:
    """Клетки субботы и воскресенья залиты глубже — как столбцы выходных на графике (ICE-105).

    Выходные читают по всей таблице, а не по подписи даты: подписи ``ДД.ММ`` стоят в
    каждой шапке, и без ступени два дня недели из семи по таблице не найти — тот же довод,
    каким выходные подсвечены на графике водоёма. Ступень идёт тем же семейством тонов, что
    и у будней, поэтому ответ клетки не теряется: в выходные есть и голубые клетки, и
    розовые, и жёлтые, и между собой они расходятся не меньше порога палитры. День
    недели берётся у самих суток столбца: у столбца одна дата и на шапку, и на числа.
    """
    chart = _chart()
    weekend = [index for index, day in enumerate(chart.days) if day.weekday() >= 5]
    assert weekend, "в наборе проверки нет выходных — ступень не на чем проверить"
    for row in chart.rows:
        for index, day in enumerate(chart.days):
            if row.cell_row(index) is None:
                continue
            tone = _fill_at(chart, row, index).color
            family = _tones_of(row.cell_block(index))
            expected = family[1] if day.weekday() >= 5 else family[0]
            assert tone == expected, f"сутки {day} в клетке {row.location_id}: {tone}"
    # Ступень — то же состояние, а не третье: она мельче порога палитры и глубже будней.
    for weekday_tone, weekend_tone in (
        (SUITABLE_CELL, WEEKEND_SUITABLE_CELL),
        (UNSUITABLE_CELL, WEEKEND_UNSUITABLE_CELL),
        (SNOW_BLOCKED_CELL, WEEKEND_SNOW_BLOCKED_CELL),
    ):
        assert contrast_to_white(weekend_tone) > contrast_to_white(weekday_tone)
        assert delta_e(weekday_tone, weekend_tone) < DELTA_E_MIN
    # В выходные подсветка пригодности остаётся на месте: «нельзя» и «можно» там есть, и
    # расходятся они между собой не меньше, чем в будни.
    glubokoe = _row(chart, "glubokoe")
    senezh = _row(chart, "senezh")
    for index in weekend:
        assert _fill_at(chart, glubokoe, index).color == WEEKEND_UNSUITABLE_CELL
        assert _fill_at(chart, senezh, index).color == WEEKEND_SUITABLE_CELL
    assert delta_e(WEEKEND_SUITABLE_CELL, WEEKEND_UNSUITABLE_CELL) >= DELTA_E_MIN
    assert delta_e(WEEKEND_SUITABLE_CELL, WEEKEND_SNOW_BLOCKED_CELL) >= DELTA_E_MIN
    assert delta_e(WEEKEND_UNSUITABLE_CELL, WEEKEND_SNOW_BLOCKED_CELL) >= DELTA_E_MIN


def test_cell_fills_differ_between_themselves_and_leave_the_ink_readable() -> None:
    """То́на клеток расходятся между собой, а нарисованное читается поверх них (ICE-87).

    Заливка — ответ картинки на вопрос, можно ли кататься в эти сутки и чем именно сутки не
    годны, и носитель ответа один: цвет. Отвечать за три состояния он может, только если сами
    состояния различимы: между семействами ΔE не меньше 20.7 при пороге
    :data:`~icewizard.report.palette.DELTA_E_MIN` 20 (в будни: голубая с розовой 21.0, голубая
    с жёлтой 48.0, розовая с жёлтой 52.1). Запретные тона глубже голубого — запрет
    читается первым, — а все заливки светлее чернил клетки и отстоят от каждого цвета палитры
    ломаных: числа и линии на заливке не пропадают (ΔE к чернилам 84.8, 78.5 и 95.1, к
    ближайшему цвету ломаной 49.9, 42.4 и 42.5). Ступень выходного (ICE-105) ответ не
    добавляет, а повторяет его глубже: заливка любого семейства от заливки другого отстоит не
    меньше порога и в выходные (худшая пара — будни «нельзя» и выходной «можно», ΔE 20.7), а
    сама ступень мельче порога — иначе выходной читался бы третьим состоянием. Выходные
    заливки тоже светлее чернил и не спорят с ломаными (ΔE 80.6, 74.7 и 94.2 к чернилам,
    44.9, 38.0 и 38.3 к ближайшей ломаной).
    """
    for index, left in enumerate(CELL_FAMILIES):
        for right in CELL_FAMILIES[index + 1 :]:
            for tone in left:
                for other in right:
                    apart = delta_e(tone, other)
                    assert apart >= DELTA_E_MIN, (
                        f"клетки {tone} и {other} не различить: ΔE {apart:.1f}"
                    )
    for forbidden in (UNSUITABLE_CELL, SNOW_BLOCKED_CELL):
        assert contrast_to_white(forbidden) > contrast_to_white(SUITABLE_CELL) > 1.0
    for name, fill in (
        ("голубая", SUITABLE_CELL),
        ("розовая", UNSUITABLE_CELL),
        ("жёлтая", SNOW_BLOCKED_CELL),
        ("голубая выходного", WEEKEND_SUITABLE_CELL),
        ("розовая выходного", WEEKEND_UNSUITABLE_CELL),
        ("жёлтая выходного", WEEKEND_SNOW_BLOCKED_CELL),
    ):
        assert delta_e(fill, INK) >= DELTA_E_MIN, f"{name} заливка спорит с числами клетки"
        worst = min(delta_e(fill, color) for color in line_colors(DISTINCT_LINES))
        assert worst >= DELTA_E_MIN, f"{name} заливка спорит с цветом ломаной: ΔE {worst:.1f}"


def _shades(chart: RankingChart) -> tuple[Rect, ...]:
    """Подложки прогнозной части окна: их на картинке не должно быть ни одной (ICE-104).

    Подложка прогноза и заливка пригодной клетки — один и тот же тон
    (:data:`FORECAST_BAND` и :data:`SUITABLE_CELL`, а с ICE-105 и
    :data:`WEEKEND_SUITABLE_CELL`), поэтому различает их не цвет, а охват: подложка шла от
    столбца стыка до правого края таблицы и по всей её высоте, то есть накрывала линии
    решётки внутри себя, а заливка накрывает одну клетку и дальше её границ не идёт.
    Ищем накрывающие: заливки — те, что лежат ровно в клетке.
    """
    columns = [chart.x_of(index) for index in range(1, len(chart.days))]
    rows = [chart.rows_top + index * chart.cell_height for index in range(1, len(chart.rows))]
    return tuple(
        prim
        for prim in chart.primitives
        if isinstance(prim, Rect)
        and prim.color == FORECAST_BAND
        and (
            any(prim.x0 < x < prim.x1 for x in columns)
            or any(prim.y0 < y < prim.y1 for y in rows)
        )
    )


def test_forecast_part_of_the_window_is_not_shaded() -> None:
    """Прогнозную часть окна картинка не подсвечивает: о прогнозе говорит пунктир (ICE-104).

    До ICE-104 прогнозная часть подсвечивалась подложкой :data:`FORECAST_BAND`, и подвал
    объяснял её. Владелец подсветку отменил: цвет клетки отвечает за пригодность суток, и
    второй смысл того же тона читался бы как продолжение — «розовая клетка в прогнозе
    значит что-то другое». О прогнозе говорит пунктир суток расчёта (FR-30), а подложки
    :data:`FORECAST_BAND` на листе нет ни в прогнозном прогоне, ни в прогоне за прошлое,
    где объяснять нечего (P7).
    """
    chart = _chart()
    assert chart.today_index is not None  # прогноз назван — пунктиром, и только им
    assert not _shades(chart)
    history = _chart(_report([_Case("senezh", "Озеро Сенеж", forecast=False)]))
    assert not _shades(history)


def test_suitability_needs_both_the_ice_and_the_snow_of_the_day() -> None:
    """Непригодность суток — тонкий лёд или глубокий снег, и у каждой причины свой тон (FR-25).

    Правило то же, которым ранжирование отсекает локацию из рейтинга (``ice_below_min``,
    ``snow_blocked``), но применённое к величинам одной клетки: клетка отвечает за свои
    сутки, а не за водоём, и снег в ней не украшение, а препятствие — по нему катание и
    не считается. Причины две, и клетка называет их разным цветом (ICE-104): тонкий лёд —
    розовым, глубокий снег — жёлтым, а обе сразу — льдом. Судить не о чем, когда
    величин этих суток нет: ``ValueError``, а не пригодность по умолчанию (P7) — клетки
    без данных на картинке не бывает, и молчаливая заливка была бы ошибкой вёрстки, а не
    ответом.
    """
    row = RankingRow(
        location_id="probe",
        name="Проба",
        place=(1, 2, 3, 4, 5, 6),
        ice_m=(0.10, 0.04, 0.10, 0.0, None, 0.04),
        snow_m=(0.01, 0.01, 0.20, 0.01, 0.01, 0.30),
        carried=(False,) * 6,
        color=line_color(0),
        thresholds=RankingThresholds(min_ice_m=0.07, snow_max_m=0.05),
    )
    assert row.is_suitable(0)  # лёд 10 см, снег 1 см: можно
    assert not row.is_suitable(1)  # лёд 4 см — тоньше порога локации 7 см
    assert not row.is_suitable(2)  # снег 20 см — глубже отсечки 5 см
    assert not row.is_suitable(3)  # льда нет: кататься не по чему
    with pytest.raises(ValueError, match="величин суток 4"):
        row.is_suitable(4)
    # Причина непригодности названа семейством тонов, и у каждой клетки она своя: тонкий лёд
    # отдаёт розовую, снег — жёлтую, а обе причины сразу отдают лёд вперёд — по тонкому
    # льду кататься небезопасно и не по чему, и тон клетки рассказывает про самое важное.
    assert row.cell_block(0) is None
    assert row.cell_block(1) == CELL_BLOCK_ICE
    assert row.cell_block(2) == CELL_BLOCK_SNOW
    assert row.cell_block(3) == CELL_BLOCK_ICE  # льда нет — та же причина, что у тонкого
    assert row.cell_block(5) == CELL_BLOCK_ICE  # лёд 4 см и снег 30 см: лёд вперёд
    with pytest.raises(ValueError, match="величин суток 4"):
        row.cell_block(4)



def test_title_names_the_table_and_the_group() -> None:
    """Свою таблицу картинка называет сама: имя и группу читают по листу (P1, ICE-119).

    Подписи под таблицей у картинки нет (ICE-121), поэтому единственное, что говорит о её
    предмете, — заголовок: он называет и места по суткам, и группу средней глубины, места
    внутри которой посчитаны. Прочерк, заливка и перенесённое число расшифровки на листе
    не имеют: владелец снял пояснения ради высоты картинки.
    """
    chart = _chart()
    assert chart.title == f"{TITLE} — {DEPTH_GROUP_TITLES[MEDIUM_KEY].upper()}"
    assert any("Озеро Сенеж" in label for label in chart.labels)


def test_all_labels_are_covered_by_the_stroke_font() -> None:
    """Все подписи картинки есть в штриховом шрифте: рамки вместо буквы не будет (NFR-9)."""
    chart = _chart()
    labels = (*chart.labels, *chart.subtitle, chart.title)
    names = {row.name for row in chart.rows}
    assert names <= set(chart.labels)  # в подписях стоят имена, а не «N. имя» (ICE-100)
    assert font.missing_chars(" ".join(labels)) == ()


def test_summary_helpers_agree_with_the_scene() -> None:
    """Поля сцены согласованы между собой: строки, низ таблицы и высота листа (P2).

    Сцена — единственный источник и для пикселей, и для векторов: если её поля
    разойдутся, картинки разойдутся между собой, а не с чем-то внешним.
    """
    chart = _chart()
    assert chart.half_height == float(HALF_HEIGHT)
    assert chart.rows_bottom == pytest.approx(
        chart.rows_top + chart.cell_height * len(chart.rows)
    )
    assert chart.header_top < chart.rows_top < chart.rows_bottom < chart.height
    assert chart.x_left < chart.x_right < chart.width
    # Оба списка прижаты к таблице одним и тем же просветом (ICE-100).
    assert chart.left_labels_x == pytest.approx(chart.x_left - LABEL_GAP)
    assert chart.right_labels_x == pytest.approx(chart.x_right + LABEL_GAP)
    # Мера листа — таблица с колонками имён (ICE-120): самое длинное имя справа
    # кончается ровно у правого поля листа, а самое длинное слева начинается у левого,
    # и таблица занимает 80% ширины листа.
    right_width = max(font.text_width(text) for text in chart.right_labels)
    assert right_width > 0
    assert chart.right_labels_x + right_width == pytest.approx(chart.width - chart.margin)
    left_width = max(
        font.text_width(prim.text)
        for prim in chart.primitives
        if isinstance(prim, Text) and prim.align == "right"
    )
    assert chart.left_labels_x - left_width == pytest.approx(chart.margin)
    # Лист — целые пиксели: 80% и поле сходятся с долями ширины в пределах полупикселя,
    # а остаток ширины делится полями поровну.
    assert chart.table_width == pytest.approx(chart.width * TABLE_WIDTH_SHARE, abs=0.5)
    assert chart.margin == pytest.approx(chart.width * SHEET_MARGIN_SHARE, abs=0.5)
    assert chart.width - chart.table_width == pytest.approx(2 * chart.margin)
    assert chart.background == WHITE
    # Строки идут по местам первой колонки: без места — в конец, и таких строк в
    # наборе проверки одна (ICE-100).
    starts = [row.place[chart.start_index] for row in chart.rows]
    known = [place for place in starts if place is not None]
    assert known == list(range(1, len(known) + 1))
    assert starts == [*known, *[None] * (len(starts) - len(known))]

