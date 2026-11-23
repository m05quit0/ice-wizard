"""Проверки графика водоёма: PNG, дорожки, пороги, стык и ссылки (ICE-73).

График — единственная часть отчёта, которую нельзя прочитать текстом, поэтому
проверяется он двумя способами. Формат — числами: файл обязан быть настоящим
``png`` (подпись, ``IHDR``, CRC, восстановимые пиксели), повторный рендер — байт в
байт тем же (NFR-8), а посторонним чанкам в нём взяться неоткуда. Вёрстка —
сценой примитивов: подписи, повторы линий, разрывы на пропущенных сутках и
координаты ступеней видны в :class:`~icewizard.report.chart.Chart`, а не только на
экране (P2: вёрстка ничего не считает — значит, её и можно проверить числами).

Данные — подставленные: ряд, состояния и ранжирование собираются теми же
функциями, что в конвейере, поэтому картинка в проверке получается из того же
отчёта, что и в прогоне.
"""

from __future__ import annotations

import math
import struct
from datetime import date, datetime, timedelta, timezone

import pytest
from icewizard.models import PRESET_MODELS
from icewizard.models.base import IceState
from icewizard.providers.base import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import RankingInput, RankingThresholds, rank_locations
from icewizard.report import LocationMeta, LocationReport, build_location_report, font
from icewizard.report.chart import (
    CLOUD_FILL,
    CORRIDOR_BAND,
    DAY_WIDTH_MIN,
    FORECAST_BAND,
    GRID,
    ICE,
    ICE_FILL,
    SEAM,
    WEEKEND_BAND,
    WEEKEND_FORECAST_BAND,
    WIND,
    build_chart,
    chart_name,
    chart_png,
)
from icewizard.report.model import cm_value
from icewizard.report.png import PNG_SIGNATURE, encode_png, read_png
from icewizard.report.raster import WHITE, Band, Canvas, Line, Polygon, Rect, Text
from icewizard.snow import SnowParams
from icewizard.state import StateSeries, integrate

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
MOSCOW = "Europe/Moscow"
ARCHIVE_HOURS = 48
FORECAST_HOURS = 96
#: Индексы часов, целиком попадающих в сутки 04.01 по московскому времени (03:00…02:00).
DAY_4_HOURS = range(69, 93)
ATTRIBUTION = "rp5.ru, станция ВМО 27612 — данные ООО «Расписание Погоды»"


def _point(index: int) -> HourlyPoint:
    """Час подставленного ряда: мороз с суточным ходом, ветер, облачность и снег."""
    return HourlyPoint(
        time_utc=START + timedelta(hours=index),
        temp_c=round(-10.0 + 6.0 * math.sin(index / 24 * 2 * math.pi), 1),
        wind_ms=float(3 + index % 5),
        cloud_fraction=round((index % 10) / 10, 2),
        snowfall_kg_m2=0.5 if index % 37 == 0 else None,
    )


def _location(
    *,
    hours: int = ARCHIVE_HOURS + FORECAST_HOURS,
    drop: range | None = None,
    timezone: str = MOSCOW,
    corridor: bool = True,
    forecast: bool = True,
) -> LocationReport:
    """Собрать строку отчёта по локации так же, как это делает конвейер (FR-27, FR-32)."""
    points = [_point(index) for index in range(hours) if drop is None or index not in drop]
    forecast_from = START + timedelta(hours=ARCHIVE_HOURS) if forecast else None
    series = HourlySeries.from_points(
        points,
        source=ATTRIBUTION,
        kind=SeriesKind.MERGED,
        seams=() if forecast_from is None else (forecast_from,),
    )
    state = IceState(h_ice_m=0.09)
    forcing = series.to_forcing()
    states = integrate(forcing, model="energy", init_state=state, snow=SnowParams())
    presets: dict[str, StateSeries] = {}
    if corridor:
        presets = {
            name: integrate(forcing, model=name, init_state=state, snow=SnowParams())
            for name in PRESET_MODELS
        }
    thresholds = RankingThresholds(min_ice_m=0.07, comfortable_ice_m=0.10, snow_max_m=0.05)
    ranking = rank_locations(
        [
            RankingInput(
                location_id="senezh",
                name="Озеро Сенеж",
                series=series,
                states=states,
                thresholds=thresholds,
                forecast_from=forecast_from,
                timezone=timezone,
            )
        ]
    )
    entry = ranking.entries[0]
    meta = LocationMeta(
        location_id="senezh",
        name="Озеро Сенеж",
        timezone=timezone,
        provider_id="rp5",
        provider_type="rp5",
        point="станция ВМО 27612",
        archive_attribution=ATTRIBUTION,
        forecast_attribution="Open-Meteo.com — CC BY 4.0 (ссылка на источник обязательна)",
        initial_state="замер 2024-12-01 (9 см)",
    )
    return build_location_report(
        meta,
        series=series,
        states=states,
        entry=entry,
        thresholds=thresholds,
        forecast_from=forecast_from,
        corridor_states=presets,
    )


# --- Формат файла: настоящий PNG (ICE-73, NFR-8) -------------------------------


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


def test_chart_png_is_real_png() -> None:
    """Картинка — настоящий ``png``: подпись, ``IHDR`` с нужным размером и живые пиксели."""
    item = _location()
    chart = build_chart(item, model="energy")
    data = chart_png(item, model="energy")
    assert chart is not None and data is not None
    assert data.startswith(PNG_SIGNATURE)
    assert _chunks(data)[0] == b"IHDR" and _chunks(data)[-1] == b"IEND"
    assert set(_chunks(data)) <= {b"IHDR", b"tEXt", b"IDAT", b"IEND"}
    width, height, pixels = read_png(data)
    assert (width, height) == (chart.width, chart.height)
    assert len(pixels) == width * height * 3
    drawn = sum(
        1
        for index in range(0, len(pixels), 3)
        if pixels[index : index + 3] != bytes(WHITE)
    )
    assert drawn > 0  # не пустой лист: линии, заливки и подписи на месте
    assert drawn < width * height  # и не залитый под ноль лист: фон виден


def test_chart_png_is_deterministic() -> None:
    """Один вход — один выход: тот же отчёт даёт байт в байт ту же картинку (NFR-8)."""
    item = _location()
    assert chart_png(item, model="energy") == chart_png(item, model="energy")


def test_chart_width_follows_days() -> None:
    """Ширина картинки растёт с числом суток, но столбец не становится нечитаемым (ICE-73)."""
    short = build_chart(_location(hours=ARCHIVE_HOURS + 48))
    long = build_chart(_location(hours=ARCHIVE_HOURS + 240))
    assert short is not None and long is not None
    assert short.width < long.width
    assert long.day_width >= DAY_WIDTH_MIN
    assert len(long.days) > len(short.days)


def test_location_without_days_has_no_chart() -> None:
    """Локация без часов не получает ни картинки, ни ссылки: пустой оси не бывает (P7)."""
    item = _location(hours=0)
    assert item.daily == ()
    assert build_chart(item) is None
    assert chart_png(item) is None


def test_chart_name_is_location_id() -> None:
    """Файл картинки назван идентификатором локации: латиница без пробелов (ICE-73)."""
    assert chart_name(_location()) == "senezh.png"



# --- Вёрстка: дорожки, пороги, стык и пропуски (ICE-73, FR-30, FR-39, FR-40) ----


def test_chart_has_four_tracks_with_own_scales() -> None:
    """Четыре дорожки, у каждой своя подписанная шкала (FR-30, ICE-73)."""
    chart = build_chart(_location())
    assert chart is not None
    assert [track.title for track in chart.tracks] == [
        "ТЕМПЕРАТУРА, °C",
        "ТОЛЩИНА, СМ",
        "ВЕТЕР, М/С",
        "ОБЛАЧНОСТЬ, %",
    ]
    # Дорожки идут сверху вниз, не перекрываясь, и каждая подписана делениями.
    tops = [track.top for track in chart.tracks]
    assert tops == sorted(tops)
    for first, second in zip(chart.tracks, chart.tracks[1:], strict=False):
        assert first.bottom < second.top
        assert len(first.ticks) >= 2
    # Пороги и ноль входят в шкалы своих дорожек: линия обязана попасть в кадр.
    thickness = chart.tracks[1]
    assert thickness.low <= 0.10 <= thickness.high
    temperature = chart.tracks[0]
    assert temperature.low <= 0.0 <= temperature.high
    assert temperature.tick_text(0.0) == "0"


def test_day_grid_covers_every_day_while_labels_stay_stepped() -> None:
    """Сетка идёт по каждой границе суток, а подписаны только читаемые (ICE-76, FR-30).

    У длинного окна подписи идут через ``step`` суток — иначе они слиплись бы в
    полосу, — но границы видны все: по ним читают, к каким суткам относится
    ступень льда и где кончается подсвеченный прогноз.
    """
    # Окно длиннее положенного подписям: столбцы сжимаются ниже ширины подписи даты.
    chart = build_chart(_location(hours=ARCHIVE_HOURS + 24 * 80, corridor=False))
    assert chart is not None
    assert len(chart.days) > 8  # окно длиннее, чем помещается подписей
    plot_top = chart.tracks[0].plot_top
    plot_bottom = chart.tracks[-1].bottom
    gridlines = {
        round(prim.x0, 3)
        for prim in chart.primitives
        if isinstance(prim, Line)
        and prim.color == GRID
        and not prim.dash
        and prim.y0 == pytest.approx(plot_top)
        and prim.y1 == pytest.approx(plot_bottom)
    }
    # Нулевые сутки стоят на левом краю дорожек: там сетки нет, там начало оси.
    assert gridlines == {round(chart.x_of(index), 3) for index in range(1, len(chart.days))}
    # Подписи дат реже сетки: их число — не число суток.
    captions = {f"{day.day:02d}.{day.month:02d}" for day in chart.days}
    drawn = [
        prim.text for prim in chart.primitives if isinstance(prim, Text) and prim.text in captions
    ]
    assert 0 < len(drawn) < len(chart.days)


def test_all_labels_fit_the_stroke_font() -> None:
    """Все подписи картинки покрыты шрифтом: рамки на месте буквы нет (NFR-9)."""
    chart = build_chart(_location(), model="energy")
    assert chart is not None
    labels = chart.labels
    assert "Озеро Сенеж" in labels  # имя водоёма
    assert font.missing_chars(" ".join(labels)) == ()


def test_thresholds_are_labelled_with_location_values() -> None:
    """Три порога локации подписаны своими числами (FR-39, ICE-73)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    labels = {label.upper() for label in chart.labels}
    assert "КАТАНИЕ 7.0 СМ" in labels
    assert "КОМФОРТ 10.0 СМ" in labels
    assert "ОТСЕЧКА СНЕГА 5.0 СМ" in labels
    # Линии порогов идут через всю дорожку толщины и нарисованы пунктиром.
    thickness = chart.tracks[1]
    heights = {
        round(prim.y0, 3)
        for prim in chart.primitives
        if isinstance(prim, Line)
        and prim.dash
        and prim.y0 == pytest.approx(prim.y1)
        and thickness.plot_top <= prim.y0 <= thickness.bottom
    }
    for value in item.thresholds.min_ice_m, item.thresholds.comfortable_ice_m:
        assert round(thickness.y(value), 3) in heights



def test_ice_steps_stand_on_daily_values() -> None:
    """Ступени льда стоят на величинах суток отчёта: вёрстка ничего не считает (P2)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    thickness = chart.tracks[1]
    last = item.daily[-1]
    steps = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == ICE and prim.width == 2
    ]
    assert steps
    final = steps[-1]
    assert final.y0 == pytest.approx(thickness.y(last.h_ice_m))
    assert final.x1 == pytest.approx(chart.x_of(len(item.daily)))
    # Заливка льда доходит до нуля шкалы: это ступень толщины, а не лента.
    fills = [
        prim for prim in chart.primitives if isinstance(prim, Polygon) and prim.color == ICE_FILL
    ]
    assert fills
    base = thickness.y(0.0)
    assert all(point[1] == pytest.approx(base) for point in fills[-1].points[-2:])
    assert sorted(point[0] for point in fills[-1].points[-2:]) == pytest.approx(
        [chart.x_of(0), chart.x_of(len(item.daily))]
    )


def test_missing_day_breaks_the_series() -> None:
    """Сутки без данных рвут линию, а не тянут её к нулю (P7, ICE-73).

    Сутки остаются на оси (иначе время на картинке сжималось бы), но величин у них
    нет: заливка льда распадается на две части слева и справа от пропуска.
    """
    intact = _location()
    broken = _location(drop=DAY_4_HOURS)
    assert date(2025, 1, 4) in [row.day for row in intact.daily]
    assert date(2025, 1, 4) not in [row.day for row in broken.daily]

    full = build_chart(intact)
    sparse = build_chart(broken)
    assert full is not None and sparse is not None
    assert date(2025, 1, 4) in sparse.days  # ось непрерывна
    assert sparse.days == full.days
    assert len(_ice_fills(full)) == 1
    assert len(_ice_fills(sparse)) == 2  # слева и справа от пропуска


def _ice_fills(chart: object) -> list[Polygon]:
    """Заливки льда в сцене: по их числу видно, распался ряд на ступени или нет."""
    primitives = chart.primitives  # type: ignore[attr-defined]
    return [prim for prim in primitives if isinstance(prim, Polygon) and prim.color == ICE_FILL]


def test_forecast_part_is_shaded_and_seam_is_marked() -> None:
    """Прогнозная часть подсвечена, стык отмечен пунктиром (FR-10, ICE-73)."""
    chart = build_chart(_location())
    assert chart is not None
    assert chart.forecast_x is not None
    assert chart.x_left < chart.forecast_x < chart.x_right
    bands = [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color == FORECAST_BAND
    ]
    assert len(bands) == 1
    assert bands[0].x0 == pytest.approx(chart.forecast_x)
    assert bands[0].x1 == pytest.approx(chart.x_right)
    seams = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == SEAM and prim.dash
    ]
    assert len(seams) == 1
    assert seams[0].x0 == pytest.approx(chart.forecast_x)
    assert "ПУНКТИР — СТЫК АРХИВА И ПРОГНОЗА" in " ".join(chart.footer)


def test_archive_only_run_has_no_shading() -> None:
    """Ряд без прогноза: ни подсветки, ни стыка, и об этом сказано в подвале (P7)."""
    chart = build_chart(_location(forecast=False))
    assert chart is not None
    assert chart.forecast_x is None
    assert not [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color == FORECAST_BAND
    ]
    assert "ТОЛЬКО АРХИВ" in " ".join(chart.footer)


def test_weekend_columns_are_shaded_darker() -> None:
    """Суббота и воскресенье подсвечены темнее фона, а прогнозные — темнее прогноза (ICE-86).

    Выходные читают по столбцу, а не по подписи даты: подписи идут через несколько
    суток, и без подсветки два дня недели из семи на оси не найти. Светлый тон
    архивного столбца слился бы с подсветкой прогноза, поэтому у выходного внутри
    прогноза свой, более тёмный фон.
    """
    chart = build_chart(_location())
    assert chart is not None
    weekend = [index for index, day in enumerate(chart.days) if day.weekday() >= 5]
    assert weekend == [3, 4]  # 04.01 (сб) и 05.01 (вс) в поясе водоёма
    plot_top = chart.tracks[0].plot_top
    plot_bottom = chart.tracks[-1].bottom
    shades = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Rect) and prim.color in (WEEKEND_BAND, WEEKEND_FORECAST_BAND)
    ]
    assert shades
    # Подсветка идёт по всей высоте области данных — по ней и считают столбец.
    assert all(
        prim.y0 == pytest.approx(plot_top) and prim.y1 == pytest.approx(plot_bottom)
        for prim in shades
    )
    # У этого окна оба выходных целиком в прогнозе: их столбцы закрашены тёмным тоном.
    assert chart.forecast_x is not None
    assert chart.x_of(2) < chart.forecast_x < chart.x_of(3)
    for index in weekend:
        assert any(
            prim.color == WEEKEND_FORECAST_BAND
            and prim.x0 == pytest.approx(chart.x_of(index))
            and prim.x1 == pytest.approx(chart.x_of(index + 1))
            for prim in shades
        )
    # Будни не подсвечены: заливок в их столбцах нет.
    weekday_x = {
        round(chart.x_of(index), 3)
        for index, day in enumerate(chart.days)
        if day.weekday() < 5
    }
    assert not [prim for prim in shades if round(prim.x0, 3) in weekday_x]

    # Ряд без прогноза: все сутки архивные, и выходным остаётся светлый тон.
    archive = build_chart(_location(forecast=False))
    assert archive is not None
    plain = [
        prim
        for prim in archive.primitives
        if isinstance(prim, Rect) and prim.color in (WEEKEND_BAND, WEEKEND_FORECAST_BAND)
    ]
    assert len(plain) == len([day for day in archive.days if day.weekday() >= 5]) == 2
    assert {prim.color for prim in plain} == {WEEKEND_BAND}


def test_corridor_band_and_label() -> None:
    """Коридор пресетов — полоса по суткам с подписью диапазона (FR-40, ICE-73)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    assert item.corridor is not None
    # Полоса посчитана по тем же суткам, что таблица и ось, и низ не выше верха.
    assert [row.day for row in item.corridor_daily] == [row.day for row in item.daily]
    assert all(row.low_m <= row.high_m for row in item.corridor_daily)
    assert item.corridor_daily[-1].high_m == pytest.approx(item.corridor.high_m)
    bands = [
        prim for prim in chart.primitives if isinstance(prim, Band) and prim.color == CORRIDOR_BAND
    ]
    assert bands
    label = next(text for text in chart.labels if text.startswith("КОРИДОР ПРЕСЕТОВ"))
    assert cm_value(item.corridor.low_m) in label
    assert cm_value(item.corridor.high_m) in label

    plain = build_chart(_location(corridor=False))
    assert plain is not None
    assert not [
        prim for prim in plain.primitives if isinstance(prim, Band) and prim.color == CORRIDOR_BAND
    ]
    assert not [text for text in plain.labels if text.startswith("КОРИДОР")]



def test_wind_and_cloud_tracks_are_drawn() -> None:
    """Ветер — линией, облачность — заливкой: сопутствующие величины на месте (ICE-73)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    wind, cloud = chart.tracks[2], chart.tracks[3]
    wind_steps = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == WIND and prim.width == 2
    ]
    assert wind_steps
    assert all(wind.plot_top <= prim.y0 <= wind.bottom for prim in wind_steps)
    cloud_fills = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Polygon) and prim.color == CLOUD_FILL
    ]
    assert cloud_fills
    # Заливка облачности стоит на нуле шкалы (0 %): это площадь под рядом, а не лента.
    assert all(
        point[1] == pytest.approx(cloud.y(0.0))
        for prim in cloud_fills
        for point in prim.points[-2:]
    )
    # Средние за сутки величины подписаны у правого края теми же числами.
    last = item.daily[-1]
    assert last.wind_ms is not None and last.cloud_fraction is not None
    assert f"ВЕТЕР {last.wind_ms:.1f}" in chart.labels
    assert f"ОБЛАЧНОСТЬ {last.cloud_fraction * 100:.0f}" in chart.labels


def test_chart_days_follow_location_timezone() -> None:
    """Ось дат — сутки в поясе локации: та же шкала, что у таблицы и выгрузок (ICE-73)."""
    moscow = _location()
    utc = _location(timezone="UTC")
    moscow_chart = build_chart(moscow)
    utc_chart = build_chart(utc)
    assert moscow_chart is not None and utc_chart is not None
    assert moscow_chart.days == tuple(row.day for row in moscow.daily)
    assert utc_chart.days == tuple(row.day for row in utc.daily)
    # Первый час ряда — 03:00 МСК, поэтому первые сутки Москвы короче на три часа.
    assert moscow.daily[0].hours == 21 and utc.daily[0].hours == 24
    # Целевой момент попадает в последние сутки оси, подпись величины — та же, что в строке.
    assert moscow.entry.target_day == moscow_chart.days[-1]
    assert f"ЛЁД {cm_value(moscow.entry.h_ice_m)}" in moscow_chart.labels


def test_header_and_footer_carry_model_attribution_and_note() -> None:
    """Шапка и подвал называют модель, момент, источник и оговорку (FR-32, FR-37, FR-38)."""
    chart = build_chart(_location(), model="energy")
    assert chart is not None
    subtitle = " ".join(chart.subtitle)
    assert "МОДЕЛЬ energy" in subtitle
    assert "ЦЕЛЬ" in subtitle and "UTC" in subtitle
    assert "СТАТУС" in subtitle
    footer = " ".join(chart.footer)
    assert ATTRIBUTION in footer
    assert "Расчёт моделей, а не измерение" in footer
    # Имя водоёма набрано кеглем крупнее остальных подписей.
    assert any(
        isinstance(prim, Text) and prim.size == 2 and prim.text == "Озеро Сенеж"
        for prim in chart.primitives
    )


# --- Холст и кодек: примитивы, PNG и понятные отказы (NFR-2, P7) ----------------


def _pixel(pixels: bytes, width: int, x: int, y: int) -> tuple[int, int, int]:
    """Цвет точки из восстановленных пикселей: удобно для проверок холста."""
    start = (y * width + x) * 3
    return (pixels[start], pixels[start + 1], pixels[start + 2])


def test_canvas_primitives_survive_png_roundtrip() -> None:
    """Линия, прямоугольник, заливка, площадь и текст доходят до файла пикселями."""
    canvas = Canvas(30, 20, WHITE)
    canvas.fill_rect(0, 0, 29, 2, (10, 20, 30))
    canvas.text(1, 1, "7 СМ", (0, 0, 0))
    canvas.polygon(((2, 13), (8, 13), (8, 18), (2, 18)), (0, 200, 0))
    canvas.band(((10, 13), (22, 13)), ((10, 18), (22, 18)), (0, 0, 200))
    canvas.line(0, 19, 29, 12, (220, 0, 0), width=2)
    data = canvas.to_png(source="проверка холста")
    width, height, pixels = read_png(data)
    assert (width, height) == (30, 20)
    assert _pixel(pixels, width, 28, 1) == (10, 20, 30)  # прямоугольник правее подписи
    assert _pixel(pixels, width, 4, 15) == (0, 200, 0)  # заливка многоугольника
    assert _pixel(pixels, width, 11, 15) == (0, 0, 200)  # площадь между ломаными
    assert _pixel(pixels, width, 0, 19) == (220, 0, 0)  # линия
    # Подпись «7 СМ» оставила тёмные точки выше данных: текст рисуется, а не теряется.
    assert any(
        _pixel(pixels, width, x, y) == (0, 0, 0) for x in range(1, 28) for y in range(1, 11)
    )


def test_canvas_and_png_reject_broken_input() -> None:
    """Битые размеры и испорченный файл — понятная ошибка, а не тихая пустота (P7)."""
    with pytest.raises(ValueError, match="положительным"):
        Canvas(0, 5)
    with pytest.raises(ValueError, match="пикселей"):
        encode_png(2, 2, b"\x00" * 5)
    with pytest.raises(ValueError, match="подписи PNG"):
        read_png(b"not a png at all")
    with pytest.raises(ValueError, match="IHDR"):
        read_png(PNG_SIGNATURE)
    broken = bytearray(Canvas(4, 4).to_png())
    broken[broken.index(b"IDAT") + 4] ^= 0xFF  # портим данные: CRC обязан не сойтись
    with pytest.raises(ValueError, match="CRC"):
        read_png(bytes(broken))


def test_band_needs_matching_bounds() -> None:
    """Площадь между ломаными считается только по общим ``x``: иначе — ошибка (P7)."""
    canvas = Canvas(10, 10)
    with pytest.raises(ValueError, match="разной длины"):
        canvas.band(((0, 1), (5, 1)), ((0, 5),), (0, 0, 0))
    with pytest.raises(ValueError, match="разошлись по x"):
        canvas.band(((0, 1), (5, 1)), ((1, 5), (5, 5)), (0, 0, 0))

