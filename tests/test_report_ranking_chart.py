"""Проверки картинки мест: PNG, строки, ломаная и перенос величин (ICE-79, Q19).

Картинка мест отвечает на вопрос, которого нет в тексте отчёта: как локации
меняются местами со временем. Проверяется она теми же двумя способами, что график
водоёма: формат — числами (настоящий ``png``, ``IHDR`` и CRC, повторный рендер байт
в байт — NFR-8), а вёрстка — сценой примитивов. Вёрстку здесь и можно проверять
числами: она ничего не считает (P2), а берёт сутки отчёта и порядок локаций.

Поэтому проверки читают :class:`~icewizard.report.ranking_chart.RankingChart`:
порядок строк по столбцу-якорю, вершины ломаной в центрах клеток, перенесённые
величины серым числом, свой цвет ломаной у каждой строки (ICE-85). Данные —
подставленные: ряд, состояния, ранжирование и отчёт собираются теми же функциями,
что в конвейере, поэтому картинка получается из того же отчёта, что и в прогоне.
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
from icewizard.report.chart import AXIS, FORECAST_BAND, GRID, INK, MUTED, SEAM
from icewizard.report.palette import DISTINCT_LINES, line_color, line_colors
from icewizard.report.png import PNG_SIGNATURE, read_png
from icewizard.report.ranking_chart import (
    HALF_HEIGHT,
    MARGIN_RIGHT,
    MAX_DAYS,
    RANKING_IMAGE_KEY,
    RANKING_IMAGE_NAME,
    TITLE,
    RankingChart,
    RankingRow,
    build_ranking_chart,
    ranking_png,
)
from icewizard.report.raster import WHITE, Line, Rect, Text
from icewizard.report.texts import CHART_NOTE
from icewizard.snow import SnowParams
from icewizard.state import integrate

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
MOSCOW = "Europe/Moscow"
ARCHIVE_HOURS = 72
FORECAST_HOURS = 72
HOURS = ARCHIVE_HOURS + FORECAST_HOURS
#: Момент расчёта: сутки 03.01 по московскому времени — столбец-якорь строк.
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


def _meta(item: RankingInput) -> LocationMeta:
    """Паспорт локации: картинке нужны имя и пояс, отчёту — ещё и сводка источника (FR-32)."""
    return LocationMeta(
        location_id=item.location_id,
        name=item.name,
        timezone=item.timezone,
        provider_id="rp5",
        provider_type="rp5",
        point=POINT,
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
    details = {
        entry.location_id: build_location_report(
            _meta(by_id[entry.location_id]),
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


def _chart(report: Report | None = None) -> RankingChart:
    """Сцена картинки мест: её отсутствие — уже ошибка, а не случай проверки (P7)."""
    chart = build_ranking_chart(_report(_cases()) if report is None else report)
    assert chart is not None
    return chart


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
    data = ranking_png(_report(_cases()))
    assert data is not None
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
    """Один вход — один выход: тот же отчёт даёт байт в байт ту же картинку (NFR-8)."""
    report = _report(_cases())
    assert ranking_png(report) == ranking_png(report)


def test_report_without_days_has_no_ranking_png() -> None:
    """Отчёт без суток картинки не получает: без суток таблица сказала бы «мест нет» (P7)."""
    empty = Report(
        generated_at=GENERATED,
        model="energy",
        step_seconds=3600.0,
        target_day="last",
        thresholds=RankingThresholds(),
        locations=(),
    )
    assert build_ranking_chart(empty) is None
    assert ranking_png(empty) is None
    blank = _report([_Case("senezh", "Озеро Сенеж", hours=0)])
    assert blank.locations and blank.locations[0].daily == ()
    assert build_ranking_chart(blank) is None
    assert ranking_png(blank) is None


def test_ranking_image_name_and_key_are_reserved() -> None:
    """Имя файла и ключ ссылки постоянны: картинка одна на отчёт, а не на локацию (ICE-79)."""
    assert RANKING_IMAGE_NAME == "ranking.png"
    assert RANKING_IMAGE_KEY == "ranking"
    # Ключ не может совпасть с ``location_id``: тогда ссылка ``md`` увела бы не туда.
    assert RANKING_IMAGE_KEY == RANKING_IMAGE_NAME.removesuffix(".png")



# --- Вёрстка: строки, клетки, ломаная и перенос (ICE-79, Q19) ------------------


def test_rows_go_by_place_of_the_anchor_column() -> None:
    """Строки стоят по месту в столбце-якоре, и место есть у каждой локации (Q19, ICE-85).

    Якорь — сутки составления прогноза: в этом столбце ломаная начинается в своей
    строке. Локация вне рейтинга целевого момента (у «Озера Глубокого» порог льда из
    конфига выше любого её льда) стоит в таблице наравне со всеми: картинка
    показывает всё окно прогноза, а не целевой момент, и место в этих сутках у неё
    есть (ICE-85).
    """
    chart = _chart()
    assert chart.days[chart.anchor_index] == DAY_3
    assert chart.today_index == chart.anchor_index  # якорь — сутки расчёта
    anchors = [row.place[chart.anchor_index] for row in chart.rows]
    assert anchors == list(range(1, len(anchors) + 1))  # сплошной ряд без дыр и повторов
    assert [row.label(chart.anchor_index) for row in chart.rows] == [
        f"{place}. {row.name}" for place, row in enumerate(chart.rows, start=1)
    ]
    # Строка вне рейтинга — в общем ряду мест, а не с прочерком: на картинке нет
    # понятия «исключён из рейтинга» (ICE-85).
    assert _row(chart, "glubokoe").place[chart.anchor_index] is not None
    # Подписи строк стоят в своих строках: место в подписи — место этой строки.
    for index, row in enumerate(chart.rows):
        label = next(
            text
            for text in chart.primitives
            if isinstance(text, Text)
            and text.text == row.label(chart.anchor_index)
            and text.align != "center"
        )
        assert label.y == pytest.approx(chart.row_center(index))


def test_places_change_over_days_and_stay_unique() -> None:
    """Ломаная показывает перестановки, а места в каждые сутки — ``1…N`` без повторов (Q19).

    Места считаются по всем локациям отчёта (ICE-85), поэтому проверка идёт по всем
    строкам: если бы порядок локаций не менялся, ломаная была бы рядом прямых линий,
    и проверять в ней было бы нечего. Проверка требует, чтобы хотя бы одна локация
    сменила место, и чтобы в каждые сутки места занимали ровно первые N номеров.
    """
    chart = _chart()
    rows = list(chart.rows)
    assert all(row.place[chart.anchor_index] is not None for row in rows)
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


def test_location_out_of_ranking_has_its_own_line() -> None:
    """Локация вне рейтинга целевого момента нарисована своей ломаной (ICE-85).

    Решение владельца: понятия «исключён из рейтинга» на картинке нет — исключение
    касается конкретных суток, а картинка показывает всё окно прогноза. Поэтому у
    локации вне рейтинга есть и места по суткам, и ломаная, и её величины в клетках.
    """
    chart = _chart()
    row = _row(chart, "glubokoe")
    assert row.place[chart.anchor_index] is not None
    assert chart.place_line(row)
    assert row.ice_text(chart.anchor_index) != ""  # величины свои, они и стоят в клетке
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
    над льдом, как они лежат в природе (ICE-81).
    """
    report = _report(_cases())
    chart = _chart(report)
    item = _item(report, "beloe")
    day = next(row for row in item.daily if row.day == date(2025, 1, 4))
    index = chart.days.index(date(2025, 1, 4))
    row_index = chart.rows.index(_row(chart, "beloe"))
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
    """
    chart = _chart()
    row = _row(chart, "tihvino")
    row_index = chart.rows.index(row)
    index = chart.days.index(DAY_5)
    assert not row.is_carried(index - 1)
    assert row.is_carried(index)
    assert row.ice_m[index] == row.ice_m[index - 1]
    assert row.snow_m[index] == row.snow_m[index - 1]
    carried = _text_at(chart, chart.day_center(index), chart.half_center(row_index, 0))
    own = _text_at(chart, chart.day_center(index - 1), chart.half_center(row_index, 0))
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



# --- Ось, якорь, подвал и шрифт (FR-27, FR-37, FR-38, NFR-9) -------------------


def test_long_window_is_thinned_and_the_footer_says_so() -> None:
    """Длинное окно показывает не все сутки — и об этом сказано в шапке и подвале (FR-27).

    Лента за сезон не читается: столбцы пришлись бы уже чисел. Поэтому ось
    прорежена, но число суток окна и число показанных столбцов названы оба — иначе
    читатель решил бы, что суток в окне было меньше (P7).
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
    footer = " ".join(chart.footer)
    assert "НЕ ПОДРЯД" in footer
    assert f"ПОКАЗАНО {len(chart.days)} СТОЛБЦОВ ИЗ {len(whole)}" in footer


def test_short_window_shows_every_day_without_a_note() -> None:
    """Короткое окно показывает все сутки: ни о прореживании, ни о столбцах не говорят (P7)."""
    chart = _chart()
    assert len(chart.days) == len(_item(_report(_cases()), "senezh").daily) == 7
    assert "ПОКАЗАНО СТОЛБЦОВ" not in " ".join(chart.subtitle)
    assert "НЕ ПОДРЯД" not in " ".join(chart.footer)


def test_history_run_has_no_today_column_or_seam() -> None:
    """Прогон за прошлое: суток расчёта в окне нет — ни пунктира, ни чужой даты (P7).

    Строки тогда стоят по ближайшим суткам оси (у прошлого окна — по последним), и
    подзаголовок называет именно их дату: подписать «сегодня» вчерашние сутки было
    бы неправдой, а пунктир на чужом столбце — обманом.
    """
    past = _chart(_report(_cases(), generated_at=datetime(2025, 2, 20, 6, tzinfo=UTC)))
    assert past.today_index is None
    assert past.anchor_index == len(past.days) - 1
    assert past.days[past.anchor_index] == LAST_DAY
    assert not [pri for pri in past.primitives if isinstance(pri, Line) and pri.color == SEAM]
    assert "МЕСТА СТРОК — НА 07.01.2025" in " ".join(past.subtitle)
    # Место есть у всех шести локаций: строка вне рейтинга — тоже строка окна (ICE-85).
    assert [row.label(past.anchor_index).split(".")[0] for row in past.rows] == [
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
    ]

    early = _chart(_report(_cases(), generated_at=datetime(2024, 12, 20, 6, tzinfo=UTC)))
    assert early.today_index is None
    assert early.anchor_index == 0
    assert early.days[early.anchor_index] == date(2025, 1, 1)
    assert "МЕСТА СТРОК — НА 01.01.2025" in " ".join(early.subtitle)


def test_forecast_band_and_grid_frame_the_table() -> None:
    """Прогнозная часть подсвечена с первых прогнозных суток, сетка — по границам клеток (FR-10)."""
    chart = _chart()
    assert chart.forecast_index == chart.days.index(date(2025, 1, 4))
    bands = [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color == FORECAST_BAND
    ]
    assert len(bands) == 1
    band = bands[0]
    assert band.x0 == pytest.approx(chart.x_of(chart.forecast_index))
    assert band.x1 == pytest.approx(chart.x_right)
    assert band.y0 == pytest.approx(chart.rows_top)
    assert band.y1 == pytest.approx(chart.rows_bottom)
    vertical = sorted(
        prim.x0
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == GRID and prim.x0 == prim.x1
    )
    assert vertical == [pytest.approx(chart.x_of(index)) for index in range(1, len(chart.days))]
    horizontal = sorted(
        prim.y0
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == GRID and prim.y0 == prim.y1
    )
    assert horizontal == [
        pytest.approx(chart.rows_top + index * chart.cell_height)
        for index in range(len(chart.rows) + 1)
    ]
    frame = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == AXIS]
    assert len(frame) == 4  # рамка: верх, низ и две боковые линии



def test_footer_explains_marks_and_names_sources() -> None:
    """Подвал объясняет клетку и ломаную, называет источники сводкой и оговорку (FR-37, FR-38).

    Картинку пересылают отдельно от отчёта: без подвала перенесённое число читалось
    бы как замер этих суток, а расчёт — как измерение безымянного источника. Потому
    оговорка :data:`CHART_NOTE` и сводка источников стоят на самой картинке, а
    источники называются сводкой отчёта (ICE-91): мест на картинке сразу все, и
    лицензия, повторённая у каждого водоёма, заняла бы подвал целиком.
    """
    chart = _chart()
    footer = " ".join(chart.footer)
    assert "КЛЕТКА: СВЕРХУ — СНЕГ, СМ; СНИЗУ — ЛЁД, СМ" in footer
    assert "ПЕРЕНЕСЕНА С ПРЕДЫДУЩИХ СУТОК (Q19)" in footer
    assert "ЛОМАНАЯ — МЕСТО ЛОКАЦИИ ПО СУТКАМ" in footer
    assert "ПУНКТИР — СУТКИ СОСТАВЛЕНИЯ ПРОГНОЗА" in footer
    assert "ПОДСВЕТКА — ПРОГНОЗНАЯ ЧАСТЬ ОКНА" in footer
    assert FORECAST_ATTRIBUTION in footer  # второй источник окна назван
    assert f"(точки данных: {POINT})" in footer  # точка данных прогона — при источнике
    assert ATTRIBUTION not in footer  # полной подписи с точкой внутри подписи нет
    assert CHART_NOTE in footer
    assert chart.sources and chart.sources[0].startswith(f"ИСТОЧНИК: {SOURCE_SHORT}")
    assert chart.title == TITLE
    assert any("Озеро Сенеж" in label for label in chart.labels)


def test_footer_has_no_band_note_without_forecast() -> None:
    """О подсветке говорят, только когда она есть: подписи к небывшему не бывает (P7).

    Отчёт без прогнозной части — обычный случай ``history``: подсвечивать нечего, и
    обещать подсветку в подвале нельзя.
    """
    chart = _chart(_report([_Case("senezh", "Озеро Сенеж", forecast=False)]))
    assert chart.forecast_index is None
    assert "ПОДСВЕТКА" not in " ".join(chart.footer)
    assert not [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color == FORECAST_BAND
    ]


def test_all_labels_are_covered_by_the_stroke_font() -> None:
    """Все подписи картинки есть в штриховом шрифте: рамки вместо буквы не будет (NFR-9)."""
    chart = _chart()
    labels = (*chart.labels, *chart.subtitle, *chart.footer, chart.title)
    assert any(label.startswith("1. Озеро") for label in chart.labels)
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
    assert chart.width == int(round(chart.x_right + MARGIN_RIGHT))
    assert chart.background == WHITE
    # Строки идут по месту в столбце-якоре, и место есть у каждой: строк без места
    # в наборе проверки нет (ICE-85).
    anchors = [row.place[chart.anchor_index] for row in chart.rows]
    assert anchors == list(range(1, len(anchors) + 1))

