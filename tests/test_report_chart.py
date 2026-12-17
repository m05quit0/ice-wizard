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
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from icewizard.models import PRESET_MODELS
from icewizard.models.base import IceState, PrecipType
from icewizard.providers.base import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import RankingInput, RankingThresholds, local_zone, rank_locations
from icewizard.report import (
    DailyBreakdown,
    LocationMeta,
    LocationReport,
    MeasurementRecord,
    build_location_report,
    font,
)
from icewizard.report import chart as chart_module
from icewizard.report.chart import (
    AXIS,
    CLOUD_FILL,
    CORRIDOR_BAND,
    DAY_WIDTH,
    DAY_WIDTH_MIN,
    FORECAST_BAND,
    GRID,
    ICE,
    ICE_FILL,
    ICE_HEIGHT,
    INK,
    MARGIN_LEFT,
    MARGIN_RIGHT,
    MEASUREMENT,
    MUTED,
    PRECIP,
    PRECIP_FILL,
    PRECIP_ICON_BAND,
    SEAM,
    SLUSH_FILL,
    SNOW,
    SNOW_BLOWN_BORDER,
    SNOW_BLOWN_FILL,
    TEMP_BAND,
    THRESHOLD_COMFORT,
    THRESHOLD_MIN,
    THRESHOLD_SNOW,
    THRESHOLD_WIND,
    TRACK_PAD,
    WEEKEND_BAND,
    WEEKEND_FORECAST_BAND,
    WIND,
    Chart,
    Track,
    build_chart,
    chart_name,
    chart_png,
)
from icewizard.report.model import cm_value
from icewizard.report.palette import (
    CONTRAST_TO_WHITE_MIN,
    DELTA_E_MIN,
    contrast_to_white,
    delta_e,
)
from icewizard.report.png import PNG_SIGNATURE, encode_png, read_png
from icewizard.report.raster import WHITE, Band, Canvas, Line, Polygon, Rect, Text
from icewizard.snow import SnowCover, SnowParams
from icewizard.state import StateSeed, StateSeries, integrate

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
MOSCOW = "Europe/Moscow"
ARCHIVE_HOURS = 48
FORECAST_HOURS = 96
#: Индексы часов, целиком попадающих в сутки 04.01 по московскому времени (03:00…02:00).
DAY_4_HOURS = range(69, 93)
#: Толщина слоя в замере «льда нет»: 4 см снежуры лежат на воде, а не на льду (1.6, 1.8.E п.9).
OBSERVED_SNOW_M = 0.04
#: Снегопад проверки, кг/м² в час: столько снега выпадает на часах ``snow_hours``.
#:
#: Слою, который тяжелее ноши льда, лёд не держит: вода встаёт в порах снизу, и сутки
#: выходят снежурой (1.8.E п.9). Снег самого ряда до затопления не доводит: лёд 9 см держит
#: 7.5 кг/м², а наибольший перебор ряда — +0.2 кг/м² (74-й час: лёд 12.7 см, ноша 10.55
#: против снега 10.76), и вода уходит в лёд тем же морозным часом — мокрых часов не выходит
#: ни одного, а лёд на конце ряда на 0.02 см толще, чем при ``snow.slush: false`` (перебор
#: стал белым льдом, а не талой водой). Поэтому снежуру заводит снегопад: он даёт перебор
#: +7.4 кг/м² и держит её 44 часа подряд (52-й…95-й часы) — столько, сколько ждут проверки.
SNOW_HOURLY_KG_M2 = 1.0
#: Часы снегопада, которым проверка заводит снежуру: снег идёт прямо в цель (полдень
#: 04.01 по МСК), поэтому мокрый слой стоит и в целевом часе, и в сутках оси (1.8.E п.9).
SNOW_HOURS = range(48, 58)
#: Часы снегопада у ряда, сутки которого обязаны остаться сухими: снежура стоит в начале
#: ряда, а к целевым суткам вода из слоя уходит (1.8.E п.9).
SNOW_HOURS_EARLY = range(0, 12)
ATTRIBUTION = "rp5.ru, станция ВМО 27612 — данные ООО «Расписание Погоды»"
#: Вид осадков по суткам окна: дождь, снег, смешанные, «без осадков» — по кругу (ICE-87).
PRECIP_KINDS = (PrecipType.RAIN, PrecipType.SNOW, PrecipType.MIXED, PrecipType.NONE)
#: Подписи дорожек сверху вниз (ICE-88) — тот же порядок, что и в вёрстке: по подписи
#: проверки берут дорожку, а сам порядок сверяет отдельная проверка (``TRACK_TITLES``).
TRACK_TITLES = (
    "ТОЛЩИНА ЛЬДА, СМ",
    "ТЕМПЕРАТУРА, °C",
    "ОБЛАЧНОСТЬ, %",
    "ТОЛЩИНА СНЕГА, СМ",
    "ОСАДКИ, ММ",
    "ВЕТЕР, М/С",
)


def _point(
    index: int,
    *,
    precip: bool = True,
    no_temp: bool = False,
    snow_hours: range | None = None,
    snowfall_kg_m2: float = SNOW_HOURLY_KG_M2,
    wind_ms: float | None = None,
) -> HourlyPoint:
    """Час подставленного ряда: мороз с суточным ходом, ветер, облачность и осадки.

    ``no_temp`` вынимает из часа температуру — так приходит хвост живого прогноза:
    часы в ряду есть, а величин в них нет, поэтому шаг модели по ним пропускается
    (ICE-90), а сутки целиком из таких часов в отчёт не входят.

    ``snow_hours`` — часы снегопада: на них выпадает ``snowfall_kg_m2`` кг/м² в час,
    и слой топит лёд, становясь снежурой (1.8.E п.9). Без них ряд несёт только свой
    снег — 0.5 кг/м² раз в 37 ч (:data:`SNOW_HOURLY_KG_M2`). ``wind_ms`` — ветер,
    один на все часы: им проверка заводит снос снега (1.8.E п.10). Без него ветер
    ряда идёт прежний, 3…7 м/с, — ниже порога сноса.

    Вид осадков привязан к суткам пояса локации (МСК = UTC+3), а не к номеру часа:
    тогда у суток отчёта один вид, и проверка значка говорит о сутках, а не о
    смеси часов внутри них. Суток в окне хватает всем видам: сутки дождя, снега,
    смешанных осадков и сутки с измеренным нулём (ICE-87).
    """
    snow = 0.5 if index % 37 == 0 else None
    if snow_hours is not None and index in snow_hours:
        snow = snowfall_kg_m2
    point = HourlyPoint(
        time_utc=START + timedelta(hours=index),
        temp_c=round(-10.0 + 6.0 * math.sin(index / 24 * 2 * math.pi), 1),
        wind_ms=float(3 + index % 5) if wind_ms is None else float(wind_ms),
        cloud_fraction=round((index % 10) / 10, 2),
        snowfall_kg_m2=snow,
    )
    if no_temp:
        point = replace(point, temp_c=None)
    if not precip:
        return point
    kind = PRECIP_KINDS[((index + 3) // 24) % len(PRECIP_KINDS)]
    return replace(
        point,
        precip_kg_m2=0.0 if kind is PrecipType.NONE else round(0.05 * (1 + index % 7), 2),
        precip_type=kind,
    )


def _location(
    *,
    hours: int = ARCHIVE_HOURS + FORECAST_HOURS,
    drop: range | None = None,
    no_temp: range | None = None,
    ice_free_hour: int | None = None,
    timezone: str = MOSCOW,
    corridor: bool = True,
    forecast: bool = True,
    forecast_from_hour: int = ARCHIVE_HOURS,
    precip: bool = True,
    window: tuple[datetime, datetime] | None = None,
    measurements: Sequence[MeasurementRecord] = (),
    snow_hours: range | None = None,
    snowfall_kg_m2: float = SNOW_HOURLY_KG_M2,
    wind_ms: float | None = None,
    snow: SnowParams | None = None,
    wind_blow_threshold_ms: float | None = None,
) -> LocationReport:
    """Собрать строку отчёта по локации так же, как это делает конвейер (FR-27, FR-32).

    ``drop`` выбрасывает часы из ряда вовсе (их в ряду нет), ``no_temp`` оставляет
    часы на месте, но без температуры: так приходит хвост живого прогноза, и сутки,
    состоящие целиком из таких часов, в отчёт не входят (ICE-90). ``ice_free_hour`` —
    час замера «льда нет» (``ice_thickness_m: 0``): его слой лёг в воду, а не на лёд,
    и место слоя в сутках от него — «в воде» (1.8.E п.9, ICE-101). Такой час берут
    из ``no_temp``: пропуск состояния не меняет, и слой остаётся в воде, а первый
    посчитанный час морозит воду пор в тонкий лёд — место сменилось бы на «на льду».
    ``forecast_from_hour`` — час начала прогноза (по умолчанию — конец архива): от
    него ранжирование отсчитывает целевые сутки, а значит, и целевой час (FR-24).
    ``window`` — окно отчёта, по которому строится ось суток (ICE-94); без него ось
    идёт сутками разбивки, как у отчёта, собранного без конвейера. ``measurements`` —
    хроника полевых замеров (ICE-95), и приходят они готовыми: ряд ставил замеры
    конвейер, а вёрстка только показывает то, что ей дали (P2). ``snow_hours`` —
    часы снегопада ряда (``snowfall_kg_m2`` кг/м² в час): ими проверка заводит
    снежуру, а без них ряд остаётся сухим — своему снегу ряда ноши льда хватает
    впритык (+0.2 кг/м² на 74-м часу), и та вода уходит в лёд тем же морозным часом
    (1.8.E п.9). ``wind_ms`` и ``snow`` — ветер ряда и параметры снега: сильным
    ветром вместе с ``SnowParams(wind_blow=True)`` проверка заводит снос (п.10),
    а по умолчанию снос выключен, и дорожка снега остаётся прежней (P7).
    ``wind_blow_threshold_ms`` — порог сноса, который конвейер кладёт в отчёт при
    включённом сносе (:func:`~icewizard.pipeline._wind_blow_threshold`): вёрстка рисует
    порог тогда, когда он ей дан, а проверки дают его поимённо — картинка о пороге
    ничего не решает (P2).
    """
    points = [
        _point(
            index,
            precip=precip,
            no_temp=no_temp is not None and index in no_temp,
            snow_hours=snow_hours,
            snowfall_kg_m2=snowfall_kg_m2,
            wind_ms=wind_ms,
        )
        for index in range(hours)
        if drop is None or index not in drop
    ]
    forecast_from = START + timedelta(hours=forecast_from_hour) if forecast else None
    series = HourlySeries.from_points(
        points,
        source=ATTRIBUTION,
        kind=SeriesKind.MERGED,
        seams=() if forecast_from is None else (forecast_from,),
    )
    snow_params = SnowParams() if snow is None else snow
    state = IceState(h_ice_m=0.09)
    forcing = series.to_forcing()
    seeds: tuple[StateSeed, ...] = ()
    if ice_free_hour is not None:
        seeds = (
            StateSeed(
                index=ice_free_hour,
                h_ice_m=0.0,
                column=SnowCover(snow_params).column_from_depth(OBSERVED_SNOW_M, on_water=True),
            ),
        )
    states = integrate(forcing, model="energy", init_state=state, snow=snow_params, seeds=seeds)
    presets: dict[str, StateSeries] = {}
    if corridor:
        presets = {
            name: integrate(
                forcing, model=name, init_state=state, snow=snow_params, seeds=seeds
            )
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
        wind_blow_threshold_ms=wind_blow_threshold_ms,
        forecast_from=forecast_from,
        corridor_states=presets,
        measurements=measurements,
        report_start=None if window is None else window[0],
        report_end=None if window is None else window[1],
    )


def _target_row(item: LocationReport) -> DailyBreakdown:
    """Сутки разбивки, в которые попал целевой момент строки (FR-24).

    Величины самого момента (толщина льда и снег в шапке картинки, ICE-118) проверяются по
    строке отчёта, а средние и суммы суток — по тем суткам, в которые он попал: у дней и
    часов на картинке одна и та же сетка (P2), поэтому проверка берёт сутки так же, как их
    берёт вёрстка.
    """
    day = item.entry.target_day
    assert day is not None, "у строки нет целевого момента"
    rows = [row for row in item.daily if row.day == day]
    assert rows, f"в разбивке отчёта нет целевых суток {day}"
    return rows[0]


def _track(chart: Chart, title: str) -> Track:
    """Дорожка по её подписи: проверка называет дорожку, а порядок сверяет отдельная.

    Искать дорожку по имени, а не по индексу, — то же правило, что и в вёрстке
    (ICE-88): проверка о порогах снега не должна сломаться от перестановки дорожек,
    а перестановку ловит одна проверка со списком :data:`TRACK_TITLES`.
    """
    return next(track for track in chart.tracks if track.title == title)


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


def test_chart_has_six_tracks_with_own_scales() -> None:
    """Шесть дорожек в порядке владельца, у каждой своя подписанная шкала (FR-30, ICE-88)."""
    chart = build_chart(_location())
    assert chart is not None
    assert [track.title for track in chart.tracks] == list(TRACK_TITLES)
    # Дорожки идут сверху вниз, не перекрываясь, и каждая подписана делениями.
    tops = [track.top for track in chart.tracks]
    assert tops == sorted(tops)
    for first, second in zip(chart.tracks, chart.tracks[1:], strict=False):
        assert first.bottom < second.top
        assert len(first.ticks) >= 2
    # Пороги и ноль входят в шкалы своих дорожек: линия обязана попасть в кадр.
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    assert ice.low <= 0.10 <= ice.high
    temperature = _track(chart, "ТЕМПЕРАТУРА, °C")
    assert temperature.low <= 0.0 <= temperature.high
    assert temperature.tick_text(0.0) == "0"
    # Осадки — суммы суток: шкала начинается с нуля, и ноль подписан с десятой долей,
    # а над шкалой вырезана полоса значков вида — иначе большой столбик дошёл бы до самого
    # значка и они спорили бы за одно место. Полоса отнята у своей шкалы, а не у соседей:
    # у дорожки выше отступ верха прежний.
    precip = _track(chart, "ОСАДКИ, ММ")
    assert precip.low == 0.0
    assert precip.tick_text(0.0) == "0.0"
    assert precip.y_top == pytest.approx(precip.plot_top + TRACK_PAD + PRECIP_ICON_BAND)
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    assert snow.y_top == pytest.approx(snow.plot_top + TRACK_PAD)


def test_ice_strip_is_half_again_taller() -> None:
    """Полоса льда в полтора раза выше прежней: величины на ней читаются (ICE-102, FR-30).

    Владелец посмотрел отчёт и попросил увеличить высоту инфо-полосы толщины льда в
    полтора раза: величины на ней читались плохо. Дорожка идёт первой и несёт больше
    всех — ступени суток заливкой и жирной линией, полосу коридора пресетов и две
    подписи порогов, — а её шкала строится по ряду, поэтому прежние 150 пикселей на
    живом отчёте давали около четырёх пикселей на сантиметр. Растёт она одна: высоты
    соседей прежние, зато вместе с дорожкой растёт и её шкала — сантиметр льда берёт
    в полтора раза больше пикселей. Шкала дорожки внутри не масштабируется ровно в
    полтора раза (отступы ``TRACK_PAD`` и строка подписи от высоты не зависят), но
    читаемость держит нижняя граница: на подставленном окне (6 суток, шкала 0…60 см)
    сантиметру льда достаётся не меньше трёх пикселей против прежних 1.95.
    """
    chart = build_chart(_location())
    assert chart is not None
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    strip = ice.bottom - ice.top
    assert strip == pytest.approx(ICE_HEIGHT)
    assert strip == pytest.approx(225.0)  # прежние 150 пикселей плюс половина (ICE-102)
    # Полоса льда — самая высокая из дорожек, и она же выше любой из них (ICE-88).
    others = [track.bottom - track.top for track in chart.tracks if track is not ice]
    assert strip > max(others)
    # Шкала выросла вместе с дорожкой: пикселей на сантиметр льда стало больше.
    per_cm = (ice.y_bottom - ice.y_top) / (ice.high - ice.low) / 100.0
    assert per_cm >= 3.0


def test_track_caption_row_carries_no_grey_explanation() -> None:
    """В строке подписи дорожки стоит только сама подпись: серых пояснений справа нет (ICE-89).

    Пояснения к дорожкам («ступени суток», «макс и мин суток»…) убраны по просьбе
    владельца: справа от подписи они повторяли то, что и так видно по картинке, а у
    тесного окна пропадали целыми, оставляя пустое место. Расшифровка значков осадков
    осталась в подвале (``PRECIP_KEY``): она про значки, а не про дорожку, и нужна на
    любой картинке. Проверка смотрит всю строку подписи, а не только правый край: подпись
    дорожки в ней одна — слева и чернилами, — и второй строки текста в ней быть не может.
    """
    chart = build_chart(_location())
    assert chart is not None
    for track in chart.tracks:
        row = [
            prim
            for prim in chart.primitives
            if isinstance(prim, Text) and track.top <= prim.y < track.plot_top
        ]
        assert [(prim.text, prim.color, prim.align) for prim in row] == [
            (track.title, INK, "left")
        ]


def test_ice_and_snow_stand_on_their_own_tracks() -> None:
    """Лёд и снег — разные дорожки со своими шкалами (ICE-88, FR-30).

    На одной дорожке снег спорил за место с порогами льда, а его шкала тянулась за
    льдом: порогов у величин два набора (пригодность льда и отсечка снега), и читаются
    они по разным шкалам (P1). Проверка требует, чтобы лёд и снег были нарисованы на
    своих дорожках и шкала каждой вмещала свою величину со своим порогом.
    """
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    assert ice is not snow  # это две дорожки, а не одна и та же дважды
    assert ice.bottom < snow.top  # дорожки идут врозь, а не одна поверх другой
    # Шкала каждой дорожки вмещает свою величину и свой порог.
    assert ice.low <= min(row.h_ice_m for row in item.daily) <= ice.high
    assert snow.low <= max(row.h_snow_m for row in item.daily) <= snow.high
    assert ice.low <= item.thresholds.comfortable_ice_m <= ice.high
    assert snow.low <= item.thresholds.snow_max_m <= snow.high
    # Лёд — заливка и жирная линия, снег — тонкая, и ни одна линия не заходит в чужую
    # дорожку: по высоте линий и видно, что величины разведены.
    ice_steps = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == ICE and prim.width == 2
    ]
    snow_steps = [
        prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW
    ]
    assert ice_steps and snow_steps
    assert max(prim.y0 for prim in ice_steps) <= ice.bottom
    assert min(prim.y0 for prim in snow_steps) >= snow.top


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


def test_scale_is_printed_on_both_edges_without_value_labels() -> None:
    """Шкала подписана у обоих краёв дорожки, а подписей величин у края нет (ICE-118).

    У длинного окна правый край далеко от левого, и владелец попросил поставить справа ту
    же шкалу, что и слева: величину читают по ближней к ней шкале, а не через весь лист.
    Подписи отдельных значений у края убраны: числа целевого момента названы в шапке
    картинки (FR-32), а слово у края дорожки повторяло бы то, что видно по линии и заливке,
    и спорило бы за одно место с числами шкалы. Поля листа равны, поэтому деления стоят
    зеркально, а область данных идёт по центру картинки.
    """
    chart = build_chart(_location())
    assert chart is not None
    assert MARGIN_RIGHT == MARGIN_LEFT  # зеркальные поля: у обеих шкал одна ширина
    assert chart.x_left == pytest.approx(MARGIN_LEFT)
    assert chart.width == int(round(chart.x_right + MARGIN_RIGHT))
    for track in chart.tracks:
        for value in track.ticks:
            y = track.y(value)
            text = track.tick_text(value)
            labels = [
                prim
                for prim in chart.primitives
                if isinstance(prim, Text) and prim.text == text and prim.y == pytest.approx(y)
            ]
            # Одно и то же число стоит у обоих краёв дорожки, на одной с ним высоте.
            assert {prim.x for prim in labels} == {chart.x_left - 9, chart.x_right + 9}
            ticks = [
                prim
                for prim in chart.primitives
                if isinstance(prim, Line)
                and prim.y0 == pytest.approx(y)
                and prim.y1 == pytest.approx(y)
                and (
                    (prim.x0, prim.x1) == pytest.approx((chart.x_left - 5, chart.x_left))
                    or (prim.x0, prim.x1) == pytest.approx((chart.x_right, chart.x_right + 5))
                )
            ]
            assert len(ticks) == 2  # засечка с каждой стороны своей шкалы
    # Подписей величин у края нет: слово с числом целевого момента стоит только в шапке,
    # а у дорожек — одни числа шкалы.
    value_words = ("ЛЁД ", "СНЕГ ", "СНЕЖУРА ", "МАКС ", "МИН ", "ВЕТЕР ", "ОБЛАЧНОСТЬ ", "ОСАДКИ ")
    assert not [text for text in _inside_labels(chart) if text.startswith(value_words)]


def test_all_labels_fit_the_stroke_font() -> None:
    """Все слова картинки покрыты шрифтом: рамки на месте буквы нет (NFR-9).

    Проверяются подписи, подвал и шапка разом: расшифровки стоят в подвале не всегда
    (замер «ICE-95», заливка и знак снежуры «ICE-101»), и их слова обязаны быть в шрифте,
    а не рамками на месте букв. Знак минус в подписях шкалы — дефис: он в шрифте тоже есть.
    """
    hour = START + timedelta(hours=ARCHIVE_HOURS + 9)
    chart = build_chart(_location(measurements=(_measurement(hour),)), model="energy")
    assert chart is not None
    # Снежура на дорожке: без снегопада ряд проверки остаётся сухим, расшифровки заливки
    # в подвале нет, и слова её не проверяются вовсе (1.8.E п.9).
    slushy = build_chart(
        _location(hours=ARCHIVE_HOURS + 48, snow_hours=SNOW_HOURS), model="energy"
    )
    assert slushy is not None
    assert "Озеро Сенеж" in chart.labels  # имя водоёма
    assert any("ЗАЛИВКА — СНЕЖУРА" in line for line in slushy.footer)  # слова заливки и знака
    words: list[str] = []
    for part in (chart, slushy):
        words += [*part.labels, *part.footer, *part.subtitle]
        words += [track.tick_text(value) for track in part.tracks for value in track.ticks]
    assert font.missing_chars(" ".join(words)) == ()


def test_thresholds_are_labelled_with_location_values() -> None:
    """Пороги локации подписаны своими числами на дорожках своих величин (FR-39, ICE-88).

    Лёд и снег разведены по дорожкам, поэтому разошлись и пороги: катание и комфорт
    стоят на шкале льда, отсечка снега — на шкале снега. Порог, нарисованный на чужой
    шкале, читался бы не по той величине (P1).
    """
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    labels = {label.upper() for label in chart.labels}
    assert "КАТАНИЕ 7.0 СМ" in labels
    assert "КОМФОРТ 10.0 СМ" in labels
    assert "ОТСЕЧКА СНЕГА 5.0 СМ" in labels
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    dashed = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.dash and prim.y0 == pytest.approx(prim.y1)
    ]
    for value, color, track in (
        (item.thresholds.min_ice_m, THRESHOLD_MIN, ice),
        (item.thresholds.comfortable_ice_m, THRESHOLD_COMFORT, ice),
        (item.thresholds.snow_max_m, THRESHOLD_SNOW, snow),
    ):
        # Линия порога идёт через всю свою дорожку, нарисована пунктиром и стоит на
        # своём числе: линия чужой величины её не заменяет.
        assert any(
            prim.color == color
            and prim.y0 == pytest.approx(track.y(value))
            and prim.x0 == pytest.approx(chart.x_left)
            and prim.x1 == pytest.approx(chart.x_right)
            and track.plot_top <= prim.y0 <= track.bottom
            for prim in dashed
        ), (value, color)



def test_ice_steps_stand_on_daily_values() -> None:
    """Ступени льда стоят на величинах суток отчёта: вёрстка ничего не считает (P2)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    last = item.daily[-1]
    steps = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == ICE and prim.width == 2
    ]
    assert steps
    final = steps[-1]
    assert final.y0 == pytest.approx(ice.y(last.h_ice_m))
    assert final.x1 == pytest.approx(chart.x_of(len(item.daily)))
    # Заливка льда доходит до нуля шкалы: это ступень толщины, а не лента.
    fills = [
        prim for prim in chart.primitives if isinstance(prim, Polygon) and prim.color == ICE_FILL
    ]
    assert fills
    base = ice.y(0.0)
    assert all(point[1] == pytest.approx(base) for point in fills[-1].points[-2:])
    assert sorted(point[0] for point in fills[-1].points[-2:]) == pytest.approx(
        [chart.x_of(0), chart.x_of(len(item.daily))]
    )


def test_snow_steps_stand_on_snow_values() -> None:
    """Ступени снега стоят на величинах суток по своей шкале (P2, ICE-88)."""
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    last = item.daily[-1]
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    assert steps
    final = steps[-1]
    assert final.y0 == pytest.approx(snow.y(last.h_snow_m))
    assert final.x1 == pytest.approx(chart.x_of(len(item.daily)))
    # Толщина снега читается в сантиметрах — той же величиной, что в разбивке отчёта.
    assert snow.scale == 100.0


# --- Дорожка снега: заливка на обе стороны нуля — снежура (1.8.E п.9, ICE-98, ICE-101) ---


def _inside_labels(chart: Chart) -> list[str]:
    """Слова между верхом первой дорожки и низом последней — подписи дорожек и шкал.

    Шапка и подвал в них не входят: шапка называет величины целевого момента (ICE-118), а
    подвал — расшифровки значков, заливки и меток. Проверки о крае дорожки говорят о том,
    что стоит внутри рамок, поэтому и слова берутся из этой полосы.
    """
    plot_top = chart.tracks[0].plot_top
    plot_bottom = chart.tracks[-1].bottom
    return [
        prim.text
        for prim in chart.primitives
        if isinstance(prim, Text) and plot_top <= prim.y <= plot_bottom
    ]


def _slush_indexes(item: LocationReport) -> list[int]:
    """Места суток со снежурой на оси: состояние берётся у отчёта, а не по номеру суток.

    Какие сутки вышли снежурой, решает расчёт по снегу (1.8.E п.9): снег, утопивший
    лёд, пропитывается водой. Вёрстка показывает то, что ей дали (P2), поэтому и
    проверка идёт тем же порядком, что и картинка.
    """
    return [index for index, row in enumerate(item.daily) if row.slush]


def _slush_fills(chart: Chart) -> list[Polygon]:
    """Фигуры заливки снежуры: по одной на каждый отрезок подряд идущих суток одной стороны.

    Сторона у суток своя — «на льду» или «в воде», — и фигура через нуль залила бы ещё
    и полосу, где слоя не было (P7), поэтому отрезков ровно столько, сколько смен места
    у суток со снежурой (ICE-101).
    """
    return [
        prim for prim in chart.primitives if isinstance(prim, Polygon) and prim.color == SLUSH_FILL
    ]


def _blown_fills(chart: Chart) -> list[Band]:
    """Полосы заливки снесённого ветром снега: по одной на отрезок суток со сносом (п.10).

    Полоса, а не многоугольник: у неё две границы — линия слоя и верх, каким слой был бы
    без сноса, — и обе идут по одним ``x``. Сутки без сноса в полосу не входят, поэтому
    подряд идущие сутки со сносом дают одну полосу, а разрыв — новую (P7).
    """
    return [
        prim
        for prim in chart.primitives
        if isinstance(prim, Band) and prim.color == SNOW_BLOWN_FILL
    ]


def _blown_borders(chart: Chart) -> list[Line]:
    """Кромки верха этих полос: тот уровень, каким слой стоял бы без ветра (п.10).

    Кромка — не ряд и не порог: это верх полосы, обведённый своим тоном, поэтому проверки
    берут её по цвету, как берут заливку. Отрезков столько же, сколько ступеней у верхней
    границы: кромку рисует та же ломаная, что и верх полосы.
    """
    return [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == SNOW_BLOWN_BORDER
    ]


def _fill_pixels(chart: Chart, item: LocationReport, index: int) -> set[bytes]:
    """Цвета пикселей столбца суток между нулевой линией и верхом заливки — из готового PNG.

    Полоса берётся ровно та, где заливке быть положено: от нулевой линии до
    пропитанного низа (``slush_level_m``), а не до линии толщины (ICE-131). Проверка по
    пикселям говорит о том, что заливка не только объявлена в сцене, но и закрашена на
    картинке: цвет берётся из пикселей отрендеренного файла, а не из примитивов сцены.
    """
    data = chart_png(item)
    assert data is not None
    width, _, pixels = read_png(data)
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    row = item.daily[index]
    x = int(chart.x_of(index)) + 5
    zero = int(snow.y(0.0))
    level = int(snow.y(row.slush_level_m))
    return {
        bytes(pixels[(row_index * width + x) * 3 : (row_index * width + x) * 3 + 3])
        for row_index in range(min(zero, level) + 1, max(zero, level) + 1)
    }


def _gap_pixels(chart: Chart, item: LocationReport, index: int) -> set[bytes]:
    """Цвета пикселей столбца суток между верхом заливки и линией слоя — просвет (ICE-131).

    Просвет — сухой снег над пропитанным низом: заливке в нём взяться неоткуда, и её
    цвет здесь значил бы, что картинка объявила мокрым весь слой, тогда как слова шапки
    называют два числа (P1). Сутки берутся с низом, пропитанным не целиком
    (``0 < h_slush_m < h_snow_m``): у пропитанного целиком слоя просвета нет — линия
    стоит там же, где верх заливки.
    """
    data = chart_png(item)
    assert data is not None
    width, _, pixels = read_png(data)
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    row = item.daily[index]
    assert 0.0 < row.h_slush_m < row.h_snow_m, row.day
    x = int(chart.x_of(index)) + 5
    soaked = int(snow.y(row.slush_level_m))
    level = int(snow.y(row.snow_level_m))
    return {
        bytes(pixels[(row_index * width + x) * 3 : (row_index * width + x) * 3 + 3])
        for row_index in range(soaked - 1, level, -1)
    }


def _zero_line(chart: Chart, snow: Track) -> list[Line]:
    """Нулевая линия дорожки снега: граница «на льду — в воде» (ICE-101)."""
    return [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line)
        and prim.color == MUTED
        and prim.dash
        and prim.y0 == pytest.approx(snow.y(0.0))
        and prim.y1 == pytest.approx(snow.y(0.0))
        and prim.x0 == pytest.approx(chart.x_left)
        and prim.x1 == pytest.approx(chart.x_right)
    ]


def test_slush_is_filled_to_zero_on_both_sides() -> None:
    """Снежура залита до нуля с обеих сторон: и мокрый слой на льду, и слой в воде (ICE-101).

    Ноль дорожки — поверхность льда, а где льда нет — поверхность воды, и знак у
    величины отвечает только на один вопрос: где лёд под слоем. В окне есть обе смены
    места — сутки, где слой намок на льду, и сутки от замера «льда нет» (1.6), чей слой
    лёг в воду, — поэтому заливок две: одна вверх от нуля, другая вниз. Мокрость
    читается заливкой, место — знаком, а величина у обоих состояний одна, поэтому ни
    того, ни другого по одной линии не прочитать (P1, P2).
    """
    # Замер «льда нет» сеется в полдень 04.01 (81-й час) и держится пропуском часов:
    # сутки читаются полднем, и мокрый слой обязан стоять именно в нём.
    item = _location(hours=ARCHIVE_HOURS + 48, no_temp=range(81, 93), ice_free_hour=81)
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    in_water = [index for index, row in enumerate(item.daily) if row.slush_in_water]
    on_ice = [index for index, row in enumerate(item.daily) if row.slush_on_ice]
    assert in_water and on_ice  # обе стороны нуля нарисованы — иначе проверке нечего читать
    assert not set(in_water) & set(on_ice)
    zero = snow.y(0.0)
    # Шкала ушла ниже нуля и вмещает самый глубокий уровень: под нулём его не обрезают.
    assert snow.low <= item.daily[in_water[0]].snow_level_m < 0.0
    assert snow.high >= max(row.h_snow_m for row in item.daily)
    # Ступени стоят на уровне суток со знаком: у суток в воде он отрицательный, и подпись
    # у края называет ту же величину, что и линия (P1).
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    for index in [*in_water, *on_ice]:
        row = item.daily[index]
        assert any(
            prim.y0 == pytest.approx(prim.y1)
            and prim.x0 == pytest.approx(chart.x_of(index))
            and prim.y0 == pytest.approx(snow.y(row.snow_level_m))
            for prim in steps
        ), row.day
    # Заливок две — по одной на сторону нуля: в каждой нулевая линия служит основанием, а
    # глубиной — уровень своих суток, и чужая сторона в неё не заходит.
    fills = _slush_fills(chart)
    assert len(fills) == 2
    in_water_fill = [fill for fill in fills if max(point[1] for point in fill.points) > zero]
    on_ice_fill = [fill for fill in fills if min(point[1] for point in fill.points) < zero]
    assert len(in_water_fill) == 1 and len(on_ice_fill) == 1
    deep = item.daily[in_water[0]]
    assert max(point[1] for point in in_water_fill[0].points) == pytest.approx(
        snow.y(deep.snow_level_m)
    )
    assert all(point[1] == pytest.approx(zero) for point in in_water_fill[0].points[-2:])
    shallow = item.daily[on_ice[-1]]
    assert min(point[1] for point in on_ice_fill[0].points) == pytest.approx(
        snow.y(shallow.snow_level_m)
    )
    assert all(point[1] == pytest.approx(zero) for point in on_ice_fill[0].points[-2:])
    # Нулевая линия — граница «на льду — в воде» — идёт через всю дорожку.
    assert _zero_line(chart, snow)
    # Заливка не только объявлена в сцене, но и закрашена: её цвет стоит и под нулевой
    # линией, и над ней — проверено по пикселям готового PNG.
    assert bytes(SLUSH_FILL) in _fill_pixels(chart, item, in_water[0])
    assert bytes(SLUSH_FILL) in _fill_pixels(chart, item, on_ice[-1])


def test_slush_fill_stops_at_the_soaked_bottom() -> None:
    """Заливка снежуры кончается на пропитанном низе, а линия идёт по всему слою (ICE-131).

    Снежура бывает и не на всю толщину: у слоя на льду вода встаёт в порах снизу и
    держится там, покуда слой не перевесит лёд (1.8.E п.9). Мокрый низ и сухой верх —
    две части одного слоя, и одной линией их не различить: величина у снега и снежуры
    одна. Поэтому заливка идёт от нулевой линии до пропитанного низа
    (``slush_level_m``), а линия остаётся на уровне всего слоя (``snow_level_m``):
    просвет между ними и есть сухой снег (P1, P2). Проверка читает обе вещи — и фигуру
    заливки в сцене, и пиксели готового PNG: заливка стоит в своей полосе и молчит в
    просвете, где ей взяться неоткуда.
    """
    item = _location(
        hours=ARCHIVE_HOURS + 48,
        forecast_from_hour=DAY_4_HOURS.start,
        snow_hours=SNOW_HOURS,
    )
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    partial = [index for index, row in enumerate(item.daily) if 0.0 < row.h_slush_m < row.h_snow_m]
    assert partial  # сутки с пропитанным низом на картинке есть — иначе проверке нечего читать
    assert all(item.daily[index].slush_on_ice for index in partial)
    # Ступень линии стоит на уровне всего слоя, а верх заливки — ниже его: просвет между
    # ними и есть сухой снег. Обратный порядок значил бы, что линия отстала от величины.
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    fills = _slush_fills(chart)
    assert fills
    for index in partial:
        row = item.daily[index]
        level = snow.y(row.snow_level_m)
        soaked = snow.y(row.slush_level_m)
        assert level < soaked, row.day  # линия выше верха заливки: между ними сухой снег
        assert any(
            prim.y0 == pytest.approx(prim.y1) == pytest.approx(level)
            and prim.x0 == pytest.approx(chart.x_of(index))
            for prim in steps
        ), row.day
        assert any(
            point[1] == pytest.approx(soaked) for fill in fills for point in fill.points
        ), row.day
    # И по пикселям: в полосе заливки её цвет есть, а в просвете — нет.
    for index in partial:
        assert bytes(SLUSH_FILL) in _fill_pixels(chart, item, index)
        gap = _gap_pixels(chart, item, index)
        assert gap and bytes(SLUSH_FILL) not in gap


def test_slush_does_not_break_the_snow_line() -> None:
    """Линия снега не рвётся на нуле: место слоя — знак, а состояние — заливка (ICE-101).

    Пропуск суток линию рвёт (P7) — это проверяет проверка про разрыв ряда, — а смена места
    нет: слой садится в воду и возвращается на лёд той же величиной, и по непрерывной линии
    видно, куда слой делся и откуда вернулся. Переходов через нулевой уровень у линии ровно
    столько, сколько у ряда смен «в воде — на льду»: лишний переход значил бы, что вёрстка
    дорисовала смену, которой в расчёте нет (P2), а пропавший — что часть ряда потерялась.
    """
    # Как и выше: замер «льда нет» сеется в полдень 04.01 — сутки читаются полднем.
    item = _location(hours=ARCHIVE_HOURS + 48, no_temp=range(81, 93), ice_free_hour=81)
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    slush = _slush_indexes(item)
    assert 0 < len(slush) < len(item.daily)  # снежура есть, и рядом с нею — сутки на льду
    assert any(row.snow_level_m < 0.0 for row in item.daily)  # слой зашёл в воду и вернулся
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    flat = [prim for prim in steps if prim.y0 == pytest.approx(prim.y1)]
    assert len(flat) == len(item.daily)  # ступень на каждые сутки: на снежуре разрыва нет
    zero = snow.y(0.0)
    crossings = [
        prim
        for prim in steps
        if prim.x0 == pytest.approx(prim.x1)
        and min(prim.y0, prim.y1) < zero < max(prim.y0, prim.y1)
    ]
    changes = sum(
        1
        for before, after in zip(item.daily, item.daily[1:], strict=False)
        if (before.snow_level_m < 0.0) != (after.snow_level_m < 0.0)
    )
    assert len(crossings) == changes == 2  # слой сел в воду и вернулся на лёд


def test_window_without_slush_keeps_the_snow_track_plain() -> None:
    """Окно без снежуры: дорожка снега прежняя — ни заливки, ни нулевой линии, ни расшифровки (P1).

    Снежуры в окне нет — нет и знака у величины, а нулевой линии нечего делить: заливка
    обещала бы слой в воде, которого расчёт не давал, а расшифровка знака объясняла бы
    линию, которой на дорожке нет. Ступени при этом стоят на положительных величинах
    суток — так же, как и было до снежуры.
    """
    item = _location(hours=ARCHIVE_HOURS + 24)
    assert not _slush_indexes(item)  # ниже нуля тянет шкалу только снежура
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    assert snow.low == pytest.approx(0.0)
    assert not [
        prim for prim in chart.primitives if isinstance(prim, Polygon) and prim.color == SLUSH_FILL
    ]
    assert not [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line)
        and prim.color == MUTED
        and prim.dash
        and snow.plot_top <= prim.y0 <= snow.bottom
    ]
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    for index, row in enumerate(item.daily):
        assert any(
            prim.y0 == pytest.approx(prim.y1)
            and prim.x0 == pytest.approx(chart.x_of(index))
            and prim.y0 == pytest.approx(snow.y(row.h_snow_m))
            for prim in steps
        ), row.day
    assert "СНЕЖУРА" not in " ".join(chart.labels)
    assert "СНЕЖУРА" not in " ".join(chart.footer)


def test_blown_snow_is_filled_above_the_line() -> None:
    """Снос ветром виден заливкой **над** линией слоя и назван в подвале (1.8.E п.10).

    Линия о сносе молчит: снесённого снега в слое уже нет, и толщиной его не показать, —
    поэтому заливка встаёт над линией, от неё самой до верха, каким слой был бы без сноса
    (``snow_top_level_m``). Высота заливки и есть то, что ветер снял за сутки: у суток с
    ясным верхом это один-два сантиметра рыхлого снега, и по шкале дорожки они видны
    полосой, а не ниткой. Верх полосы обведён кромкой своего тона: он и есть уровень, каким
    слой стоял бы без ветра, — и по кромке этот уровень читают, тогда как по заливке под ней
    читают, сколько слоя ветер снял. Проверка берёт сутки с самым большим сносом и смотрит
    на пиксели готового ``png``: внутри полосы стоит краска заливки, а выше её верха и ниже
    линии слоя — нет; на самом верху стоит кромка. Расшифровка появляется вместе с заливкой:
    цветное пятно без слов читалось бы как чужая дорожка или как ошибка (P1).
    """
    item = _location(
        hours=ARCHIVE_HOURS + 48,
        snow_hours=range(24, 48),
        snowfall_kg_m2=0.2,
        wind_ms=14.0,
        snow=SnowParams(wind_blow=True),
    )
    blown = [row for row in item.daily if row.h_snow_blown_m > 0.0]
    assert blown, "ряд с сильным ветром и снегопадом обязан дать сутки со сносом"
    assert all(row.h_snow_blown_m >= 0.0 for row in item.daily)
    assert all(
        row.snow_top_level_m == pytest.approx(row.snow_level_m + row.h_snow_blown_m)
        for row in item.daily
    )
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    fills = _blown_fills(chart)
    assert fills
    # Верх заливки — выше линии слоя: полоса отвечает «сколько унёс ветер», а не «где лёд».
    for fill in fills:
        assert all(up[1] <= low[1] for up, low in zip(fill.upper, fill.lower, strict=True))
        assert any(up[1] < low[1] for up, low in zip(fill.upper, fill.lower, strict=True))
    # Кромка обводит ровно верх полос: отрезков столько же, сколько сторон у верхней ломаной,
    # и каждый идёт по её очередной паре точек. Кромки у полосы без верха (все сутки без
    # сноса) нет. Ровных ступеней столько, сколько суток со сносом: по ним и читают уровень,
    # каким слой стоял бы без ветра, — каждая держится свои сутки, как ступень ряда.
    borders = _blown_borders(chart)
    edges = [
        (begin, end)
        for fill in fills
        for begin, end in zip(fill.upper, fill.upper[1:], strict=False)
    ]
    assert len(borders) == len(edges)
    for border in borders:
        assert any(
            border.x0 == pytest.approx(begin[0])
            and border.y0 == pytest.approx(begin[1])
            and border.x1 == pytest.approx(end[0])
            and border.y1 == pytest.approx(end[1])
            for begin, end in edges
        ), "кромка обязана идти по верху полосы"
    flat = [border for border in borders if border.y0 == pytest.approx(border.y1)]
    assert len(flat) == len(blown)
    assert all(
        border.x1 - border.x0 == pytest.approx(chart.x_of(1) - chart.x_of(0)) for border in flat
    )
    index = item.daily.index(max(blown, key=lambda row: row.h_snow_blown_m))
    row = item.daily[index]
    data = chart_png(item)
    assert data is not None
    width, _, pixels = read_png(data)
    x = int(chart.x_of(index)) + 5
    line = int(snow.y(row.snow_level_m))
    top = int(snow.y(row.snow_top_level_m))
    assert line - top >= 3, "полоса в пиксель ничего не показывает"
    assert _pixel(pixels, width, x, line - 2) == SNOW_BLOWN_FILL  # внутри полосы
    assert _pixel(pixels, width, x, top + 2) == SNOW_BLOWN_FILL
    assert _pixel(pixels, width, x, round(snow.y(row.snow_top_level_m))) == SNOW_BLOWN_BORDER
    assert _pixel(pixels, width, x, top - 3) != SNOW_BLOWN_FILL  # выше верха полосы
    assert _pixel(pixels, width, x, line + 3) != SNOW_BLOWN_FILL  # ниже линии слоя
    assert "СНЕСЁННЫЙ ВЕТРОМ" in " ".join(chart.footer)


def test_window_without_blowing_keeps_the_snow_track_plain() -> None:
    """Окно без сноса: полосы над линией нет и расшифровки о ней нет (P7).

    Снос берётся только при ``snow.wind_blow``: по умолчанию он выключен, и ветреное окно
    остаётся прежним — заливки нет, верх слоя совпадает с его линией, а подвал молчит о
    сносе: расшифровка без таких суток обещала бы заливку, которой на дорожке нет (P1).
    """
    item = _location(hours=ARCHIVE_HOURS + 24, snow_hours=range(24, 48), wind_ms=15.0)
    assert not [row for row in item.daily if row.h_snow_blown_m > 0.0]
    assert all(row.snow_top_level_m == row.snow_level_m for row in item.daily)
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    assert not _blown_fills(chart)
    assert not _blown_borders(chart)
    # Линия слоя стоит там же, где и без сноса: ступень суток — на толщине слоя, а
    # ненарисованная полоса её не двигает и шкалу за собой не тянет.
    steps = [prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == SNOW]
    for index, row in enumerate(item.daily):
        assert any(
            prim.y0 == pytest.approx(prim.y1)
            and prim.x0 == pytest.approx(chart.x_of(index))
            and prim.y0 == pytest.approx(snow.y(row.snow_level_m))
            for prim in steps
        ), row.day
    assert "СНЕСЁННЫЙ ВЕТРОМ" not in " ".join(chart.footer)


def test_blown_level_does_not_compete_with_the_ink_of_its_track() -> None:
    """Кромка уровня сноса не спорит ни со своей заливкой, ни с чужими чернилами (ICE-87, P1).

    Верх полосы сноса — единственная линия на дорожке снега, у которой нет своего ряда: она
    обводит верх заливки, и читают её как уровень, каким слой стоял бы без ветра. Слейся она
    с линией снега — и «как было бы» не отличить от «как есть»; слейся со своей заливкой —
    уровня не видно вовсе. Мерит это палитра отчёта, а не глаз: от чернил своей дорожки
    (линия снега, отсечка, нулевая линия) и от дорожки ветра кромка отстоит не меньше чем на
    :data:`~icewizard.report.palette.DELTA_E_MIN` — худшая пара из четырёх 21.4 (ветер), а от
    своей заливки — на 21.4, то есть кромку видно полосой по её краю. По контрасту к бумаге
    кромка стоит между своей заливкой и линией снега (2.32 против 1.39 и 2.56): темнее полосы,
    но светлее линии — линия слоя остаётся главной, а кромка отвечает только на «докуда».
    """
    for name, ink in (
        ("линией снега", SNOW),
        ("отсечкой снега", THRESHOLD_SNOW),
        ("нулевой линией", MUTED),
        ("дорожкой ветра", WIND),
    ):
        apart = delta_e(SNOW_BLOWN_BORDER, ink)
        assert apart >= DELTA_E_MIN, f"кромка сноса сливается с {name}: ΔE {apart:.1f}"
    on_fill = delta_e(SNOW_BLOWN_BORDER, SNOW_BLOWN_FILL)
    assert on_fill >= DELTA_E_MIN, f"кромка не видна на своей полосе: ΔE {on_fill:.1f}"
    paper = contrast_to_white(SNOW_BLOWN_BORDER)
    assert contrast_to_white(SNOW_BLOWN_FILL) < paper < contrast_to_white(SNOW)
    # Чужие подложки кромка не глушит: она идёт по краю своей полосы, и на сетке, осях и
    # полосах от неё остаётся не меньше различия, чем от любой другой заливки графика.
    pale = (AXIS, GRID, WEEKEND_BAND, WEEKEND_FORECAST_BAND)
    assert min(delta_e(SNOW_BLOWN_BORDER, ink) for ink in pale) >= DELTA_E_MIN


# --- Дорожка ветра: порог сноса снега (1.8.E п.10, ICE-135) --------------------


def _threshold_lines(chart: Chart, color: tuple[int, int, int]) -> list[Line]:
    """Горизонтальные пунктиры дорожки заданного цвета: по ним берут линию порога.

    Порог — единственная величина картинки, у которой нет своего ряда, но есть своя
    горизонталь через всю область данных, поэтому проверка берёт его по цвету и по
    тому, что линия ровная и идёт от левого края области до правого.
    """
    return [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line)
        and prim.color == color
        and prim.dash
        and prim.y0 == pytest.approx(prim.y1)
        and prim.x0 == pytest.approx(chart.x_left)
        and prim.x1 == pytest.approx(chart.x_right)
    ]


def test_wind_track_carries_the_snow_drift_threshold() -> None:
    """Порог сноса стоит на дорожке ветра пунктиром с подписью (1.8.E п.10, ICE-135).

    Порог измерен метрами в секунду, поэтому и стоит на дорожке ветра: там его читают
    по той шкале, по которой он посчитан (P1). По линии видно, в какие сутки ветер
    вообще способен снять снег, — а сколько он снял, показывает полоса над линией слоя
    на дорожке снега (ICE-134). Шкала обязана вместить порог и при тихом ряде: полог
    линии за кадром читался бы обрывом, а не порогом.
    """
    value = 6.0
    wind_ms = 15.0
    item = _location(
        snow=SnowParams(wind_blow=True), wind_ms=wind_ms, wind_blow_threshold_ms=value
    )
    assert item.wind_blow_threshold_ms == pytest.approx(value)
    chart = build_chart(item)
    assert chart is not None
    wind = _track(chart, "ВЕТЕР, М/С")
    assert wind.low <= value <= wind.high
    assert "ПОРОГ СНОСА СНЕГА 6.0 М/С" in {label.upper() for label in chart.labels}
    lines = _threshold_lines(chart, THRESHOLD_WIND)
    assert lines, "порога на дорожке ветра нет"
    assert all(
        prim.y0 == pytest.approx(wind.y(value)) and wind.plot_top <= prim.y0 <= wind.bottom
        for prim in lines
    )
    # Шкала ветра берёт и сам порог: ряд идёт тише его, а линия всё равно на дорожке.
    calm = _location(snow=SnowParams(wind_blow=True), wind_ms=4.0, wind_blow_threshold_ms=value)
    calm_chart = build_chart(calm)
    assert calm_chart is not None
    calm_wind = _track(calm_chart, "ВЕТЕР, М/С")
    assert calm_wind.high >= value
    assert _threshold_lines(calm_chart, THRESHOLD_WIND)
    assert all(
        prim.y0 == pytest.approx(calm_wind.y(value))
        and prim.y0 >= calm_wind.plot_top
        for prim in _threshold_lines(calm_chart, THRESHOLD_WIND)
    )


def test_wind_track_without_drift_has_no_threshold_line() -> None:
    """Прогон без сноса: порога на дорожке ветра нет — ни линии, ни подписи (P7).

    Снос выключен по умолчанию (``snow.wind_blow: false``): порог тогда ничего не
    решает, и линия обещала бы правило, которого прогон не применяет. Отчёт порога и
    не отдаёт, а вёрстка о нём молчит — как молчит о заливке сноса (ICE-134).
    """
    item = _location()
    assert item.wind_blow_threshold_ms is None
    chart = build_chart(item)
    assert chart is not None
    assert not _threshold_lines(chart, THRESHOLD_WIND)
    assert "ПОРОГ СНОСА СНЕГА" not in " ".join(chart.labels).upper()


def test_drift_threshold_ink_does_not_compete_with_the_other_marks() -> None:
    """Цвет порога сноса не спорит ни с одним цветом графика и виден на листе (ICE-87).

    Порогов на картинке четыре, и у каждого свой тон: слейся новый с отсечкой снега или
    с «катанием» — на листе было бы два одинаковых пунктира, говорящих про разное (P1).
    Мерит это палитра отчёта, а не глаз: расхождение в CIELAB не меньше
    :data:`~icewizard.report.palette.DELTA_E_MIN` и контраст к белому листу не меньше
    :data:`~icewizard.report.palette.CONTRAST_TO_WHITE_MIN`. Цвета берутся у самой
    вёрстки, как у метки замера: у нового цвета эта проверка и остаётся.
    """
    inks = {
        name: value
        for name, value in vars(chart_module).items()
        if name.isupper()
        and isinstance(value, tuple)
        and len(value) == 3
        and name != "THRESHOLD_WIND"
    }
    worst, partner = min((delta_e(THRESHOLD_WIND, value), name) for name, value in inks.items())
    assert worst >= DELTA_E_MIN, f"порог сноса сливается с {partner}: ΔE {worst:.1f}"
    assert contrast_to_white(THRESHOLD_WIND) >= CONTRAST_TO_WHITE_MIN



def test_slush_word_follows_the_layer_state() -> None:
    """Слово «снежура» называет состояние слоя, число — сколько его пропитано (ICE-98, ICE-131).

    Подписей величин у края дорожки больше нет (ICE-118), поэтому состояние слоя названо
    шапкой картинки — там же, где стоит и толщина слоя в целевой момент. Слово и толщина
    берутся из одного состояния слоя, что и линия на дорожке: шапка, обещавшая снег там, где
    нарисована вода, врала бы о картинке (P1). Место слоя читают по знаку
    (``snow_level_m``): мокрый слой на льду стоит выше нуля, слой в воде — ниже, и знак
    отвечает за место, а не за мокрость (ICE-101). Расшифровка знака и заливки стоит в
    подвале тогда и только тогда, когда на дорожке есть сутки со снежурой: картинка
    объясняет нарисованное и молчит о том, чего нет (P7). Снежуру проверка заводит
    снегопадом (:data:`SNOW_HOURS`): своему снегу ряда ноши льда хватает впритык (+0.2 кг/м²
    на 74-м часу), и уходит он в лёд тем же морозным часом — мокрых суток ряд не даёт
    вовсе (1.8.E п.9).

    Пропитан низ или весь слой — видно по числам шапки (ICE-131, ICE-132): у слоя на льду
    лёд не утонул, вода поднялась в порах лишь на часть толщины, и шапка называет оба
    числа — «снежура 0.7 см, всего снега 10.2 см». Одно число читалось бы как толщина
    всей снежуры: сухие 9.5 см сверху остались бы не названы, а заливка на дорожке
    кончается ниже линии — картинка и слова разошлись бы (P1). У слоя в воде сухого
    верха быть не может: он мокрый весь, и двух чисел он не называет.
    """
    # Мокрый слой на льду: шапка называет его снежурой, а знак величины положительный.
    # Стык этих рядов — начало суток 04.01 по МСК, поэтому цель (полдень 04.01) лежит
    # внутри суток со снежурой, а не на их конце (FR-24, ICE-101). Снежуру заводит
    # снегопад проверки: без него ряд сухой, и мокрого часа в цели нет (1.8.E п.9).
    wet_on_ice = _location(
        hours=ARCHIVE_HOURS + 48,
        forecast_from_hour=DAY_4_HOURS.start,
        snow_hours=SNOW_HOURS,
    )
    # Мокрый слой в воде: замер «льда нет» (1.6) в целевом часу оставляет слой на воде,
    # и слово то же, а знак величины отрицательный (P1). Снежура в сутках оси — тот же
    # снегопад: расшифровка заливки стоит в подвале по суткам ряда, а не по цели (ICE-101).
    target_hour = wet_on_ice.entry.target_index
    wet_in_water = _location(
        hours=ARCHIVE_HOURS + 48,
        forecast_from_hour=DAY_4_HOURS.start,
        no_temp=range(target_hour, ARCHIVE_HOURS + 48),
        ice_free_hour=target_hour,
        snow_hours=SNOW_HOURS,
    )
    # Сухой слой на льду: шапка называет снег.
    solid = _location(hours=ARCHIVE_HOURS + 24)
    assert wet_on_ice.entry.slush and wet_in_water.entry.slush and not solid.entry.slush
    assert wet_on_ice.entry.snow_level_m > 0.0  # мокрый, но на льду: знак положительный
    assert wet_in_water.entry.snow_level_m < 0.0
    above = build_chart(wet_on_ice)
    in_water = build_chart(wet_in_water)
    plain = build_chart(solid)
    assert above is not None and in_water is not None and plain is not None
    # Мокрый слой на льду: у него пропитан низ, и шапка называет оба числа — сколько
    # мокрого и какова вся толщина. Числа разные: иначе двух чисел было бы не прочитать.
    soaked = cm_value(wet_on_ice.entry.h_slush_m)
    layer = cm_value(wet_on_ice.entry.h_snow_m)
    assert 0.0 < wet_on_ice.entry.h_slush_m < wet_on_ice.entry.h_snow_m
    assert soaked != layer, "низ пропитан не целиком — иначе проверке нечего читать"
    assert f"СНЕЖУРА {soaked} СМ, ВСЕГО СНЕГА {layer} СМ" in " ".join(above.subtitle)
    assert any("ЗАЛИВКА — СНЕЖУРА" in line for line in above.footer)
    # Тот же слой, но в воде: слова те же, а место называет знак, не слово. Сухим тут
    # быть нечему: слой лежит в воде целиком, и низ пропитан на всю его толщину.
    assert wet_in_water.entry.h_slush_m == pytest.approx(wet_in_water.entry.h_snow_m)
    assert f"СНЕЖУРА {cm_value(wet_in_water.entry.h_snow_m)} СМ" in " ".join(in_water.subtitle)
    assert "ВСЕГО" not in " ".join(in_water.subtitle)
    assert any("ЗАЛИВКА — СНЕЖУРА" in line for line in in_water.footer)

    # Сухой слой на льду назван снегом, и снежуры у него нет ни в шапке, ни в подвале.
    assert f"СНЕГ {cm_value(solid.entry.h_snow_m)} СМ" in " ".join(plain.subtitle)
    assert "СНЕЖУРА" not in " ".join(plain.subtitle)
    assert "СНЕЖУРА" not in " ".join(plain.footer)
    # Слова с числом у края дорожки нет: величины читают по шкале (ICE-118).
    for drawn in (above, in_water, plain):
        assert not [
            text for text in _inside_labels(drawn) if text.startswith(("СНЕЖУРА", "СНЕГ "))
        ]
    # Снежура есть в окне, но не в целевом часе: вода из слоя ушла к 05.01, и целевые
    # сутки стоят сухими. Заливка на дорожке есть — расшифровка нужна, — а шапка называет
    # снег, потому что целевой час на льду и без воды (FR-24, ICE-101). Прогон взят в UTC:
    # у полудня цели свой час в каждом поясе, и сухие сутки у UTC — свои. Снежуру заводит
    # снегопад в начале ряда: к целевым суткам вода из слоя уходит (1.8.E п.9).
    mixed = _location(
        hours=ARCHIVE_HOURS + 72,
        forecast_from_hour=ARCHIVE_HOURS + 28,
        timezone="UTC",
        snow_hours=SNOW_HOURS_EARLY,
    )
    chart = build_chart(mixed)
    assert chart is not None
    assert not mixed.entry.slush and _slush_indexes(mixed)
    assert f"СНЕГ {cm_value(mixed.entry.h_snow_m)} СМ" in " ".join(chart.subtitle)
    assert not [
        text for text in _inside_labels(chart) if text.startswith(("СНЕЖУРА", "СНЕГ "))
    ]
    assert any("ЗАЛИВКА — СНЕЖУРА" in line for line in chart.footer)


def test_slush_fill_does_not_compete_with_the_ink_of_its_track() -> None:
    """Заливка снежуры не спорит с тем, что нарисовано по той же дорожке (ICE-98, P1).

    Снежура нарисована двумя средствами сразу: заливкой и линией того же ряда. Слейся
    заливка с линией снега — и слой в воде читался бы как толщина снега, а не как другое
    состояние слоя; то же с отсечкой снега и нулевой линией, которые идут по этой же
    дорожке. Мерит это палитра отчёта, а не глаз: расхождение в CIELAB не меньше
    :data:`~icewizard.report.palette.DELTA_E_MIN` (худшая из трёх пар — с линией снега,
    ΔE 22.6). Заливка при этом светлее своей линии, но темнее соседних заливок: контраст к
    бумаге 1.96 против 1.30…1.41 у льда, облачности и осадков, и с сеткой, осями и полосами
    она расходится сильнее любой из них (12.2 против 2.9…11.7) — чужие подложки она не
    глушит крепче принятого (ICE-87).
    """
    for name, ink in (
        ("линией снега", SNOW),
        ("отсечкой снега", THRESHOLD_SNOW),
        ("нулевой линией", MUTED),
    ):
        worst = delta_e(SLUSH_FILL, ink)
        assert worst >= DELTA_E_MIN, f"заливка снежуры сливается с {name}: ΔE {worst:.1f}"
    # Заливка светлее линии своей дорожки: под её тоном видно бумагу, и мокрый слой
    # читается глуше сухого снега — заливкой, а не ещё одной линией.
    assert contrast_to_white(SLUSH_FILL) < contrast_to_white(SNOW)
    assert contrast_to_white(SLUSH_FILL) > 1.0  # и не бумага: заливку на белом листе видно
    # Дорожка у снежуры своя, но глушить чужое сильнее принятого она не вправе: на сетке,
    # осях и полосах она оставляет не меньше различия, чем заливки льда, облачности и
    # осадков, и темнее любой из них.
    pale = (AXIS, GRID, WEEKEND_BAND, WEEKEND_FORECAST_BAND)
    siblings = (ICE_FILL, CLOUD_FILL, PRECIP_FILL)
    assert min(delta_e(SLUSH_FILL, ink) for ink in pale) > max(
        min(delta_e(fill, ink) for ink in pale) for fill in siblings
    )
    assert contrast_to_white(SLUSH_FILL) > max(contrast_to_white(fill) for fill in siblings)


def test_tick_labels_keep_the_digits_of_their_step() -> None:
    """Подпись деления читается обратно в своё число — и у дробного шага (ICE-98, P1).

    Шаг шкалы бывает 2.5 см (``_nice_step`` даёт 1, 2, 2.5, 5…), и у шкалы снега он такой:
    ряд с добавкой снега на 20-м часу доходит до 7.5 см, а целыми делениями такая шкала не
    читается — подписи «0 2 5 8» разошлись бы с делениями, по которым читают величину. Знаки
    подпись берёт у своего шага, а не у дорожки, поэтому у целых шагов подписи остаются
    целыми.
    """
    item = _location(hours=ARCHIVE_HOURS + 48, snow_hours=range(20, 21), snowfall_kg_m2=1.5)
    chart = build_chart(item)
    assert chart is not None
    snow = _track(chart, "ТОЛЩИНА СНЕГА, СМ")
    assert snow.tick_step == pytest.approx(2.5)
    assert [snow.tick_text(value) for value in snow.ticks] == ["0.0", "2.5", "5.0", "7.5"]
    for track in chart.tracks:
        for value in track.ticks:
            assert float(track.tick_text(value)) == pytest.approx(value * track.scale)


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


def _data_right(chart: Chart, color: object) -> float:
    """Правый край данных одного цвета — докуда дорожка дорисована.

    Берутся формы, а не подписи: величины у правого края набраны той же краской,
    что и дорожка («ЛЁД», «СНЕГ», «ВЕТЕР»), но стоят правее области данных, и
    вёрстка это текст. Форма у каждой дорожки своя: лёд и облачность — заливка,
    снег и ветер — линия, коридор и температура — полоса, осадки — столбик.
    """
    ends: list[float] = []
    for prim in chart.primitives:
        if prim.color != color:
            continue
        if isinstance(prim, Band):
            ends.append(max(point[0] for point in prim.upper))
        elif isinstance(prim, Polygon):
            ends.append(max(point[0] for point in prim.points))
        elif isinstance(prim, (Rect, Line)):
            ends.append(prim.x1)  # правый край столбика или ступени
    assert ends, color
    return max(ends)


def _track_ends(chart: Chart) -> dict[str, float]:
    """Правый край каждой дорожки: у всех он обязан быть один (ICE-90, FR-30).

    Дорожек шесть, и край берётся у каждой своей краской: лёд — заливкой ступеней,
    снег — тонкой линией, коридор и температура — полосой, облачность — заливкой,
    осадки — столбиком, ветер — линией.
    """
    return {
        "лёд": _data_right(chart, ICE_FILL),
        "снег": _data_right(chart, SNOW),
        "коридор": _data_right(chart, CORRIDOR_BAND),
        "температура": _data_right(chart, TEMP_BAND),
        "облачность": _data_right(chart, CLOUD_FILL),
        "осадки": _data_right(chart, PRECIP_FILL),
        "ветер": _data_right(chart, WIND),
    }


def test_day_without_temperature_is_not_on_the_axis() -> None:
    """Сутки без единого часа с температурой в отчёт не входят, а причина видна (ICE-90).

    Так кончается окно прогона у живого источника: последние часы прогноза приходят
    без значений, а сутки пояса водоёма собираются из последних часов суток UTC —
    поэтому они состоят целиком из пустых часов. Расчёта в них не было, и в отчёте
    таких суток нет: ни строки в таблице, ни столбца на оси.
    """
    tail = range(141, 144)  # 06.01 21:00…23:00 UTC = 07.01 00:00…02:00 МСК
    item = _location(no_temp=tail)
    assert item.no_temp_hours == len(tail)
    assert item.data_text.endswith(f"без температуры {len(tail)} ч")
    # Суток 07.01 в отчёте нет ни у разбивки, ни у полосы коридора, ни у оси картинки.
    assert date(2025, 1, 7) not in [row.day for row in item.daily]
    assert date(2025, 1, 7) not in [row.day for row in item.corridor_daily]
    chart = build_chart(item)
    assert chart is not None
    assert chart.days[-1] == date(2025, 1, 6)
    # Часы пропуска при этом названы: сутки не исчезли молча (P7).
    assert item.last_utc == START + timedelta(hours=ARCHIVE_HOURS + FORECAST_HOURS - 1)


def test_tracks_end_together() -> None:
    """Все дорожки кончаются одними сутками: полоса льда не длиннее остальных (ICE-90).

    До ICE-90 сутки, в которых не нашлось ни одного часа с температурой, попадали в
    разбивку с перенесёнными льдом и снегом: на картинке их столбец был занят
    заливкой льда, линией снега и полосой коридора, а температура, облачность,
    осадки и ветер в нём молчали — дорожки расчёта тянулись на сутки дальше дорожек
    погоды. Проверка берёт все дорожки разом и требует, чтобы правый край у них был
    общий — тот же, что у оси дат.
    """
    chart = build_chart(_location(no_temp=range(141, 144)))
    assert chart is not None
    right = chart.x_of(len(chart.days))
    assert right == pytest.approx(chart.x_right)
    for name, end in _track_ends(chart).items():
        assert end == pytest.approx(right), name
    # И та же граница у полной локации: пропажа суток ничего не сдвинула у остальных.
    whole = build_chart(_location())
    assert whole is not None
    assert len(whole.days) == len(chart.days) + 1


def test_charts_of_one_window_share_the_axis() -> None:
    """Ось графика — окно отчёта: у локаций одного прогона столбцы совпадают (ICE-94).

    Ряд короткой локации кончается раньше окна (архив глубже не отдал). До ICE-94
    её ось обрывалась на последних сутках с данными: картинки водоёмов одного окна
    шли разной шкалой, и сравнивать их по горизонтали было нельзя. Сутки без
    данных остаются пустыми столбцами (P7), но место на оси за ними сохраняется.
    """
    window = (START, START + timedelta(days=7))
    whole = build_chart(_location(window=window))
    part = build_chart(_location(hours=ARCHIVE_HOURS, window=window))
    assert whole is not None and part is not None
    assert part.days == whole.days
    assert len(part.days) == 8  # сутки окна: 01.01…08.01 МСК
    assert part.width == whole.width
    assert part.x_right == pytest.approx(whole.x_right)


def _measurement(hour: datetime, *, applied: bool = True) -> MeasurementRecord:
    """Замер для проверки: момент, измеренные величины и час, с которого он действует."""
    return MeasurementRecord(
        moment=hour,
        snow_depth_m=0.05,
        ice_thickness_m=0.11,
        applied_at=hour if applied else None,
        ice_reset=applied,
        snow_reset=applied,
    )


def test_measurement_mark_stands_on_its_hour_without_a_word() -> None:
    """Час замера отмечен вертикалью через дорожки — и только ею (1.6, ICE-95).

    Метка стоит на часе ряда, с которого действует замер: там расчёт переходит с
    расчётной толщины на измеренную, и на дорожке льда это излом. Место метки — сутки
    и доля суток в поясе водоёма, как у стыка архива и прогноза (FR-32). Подписи у
    метки нет (владелец, 2026-11-25): слова «ЗАМЕР» на картинке не искать, а что за
    линия идёт через все дорожки, сказано в подвале.
    """
    hour = START + timedelta(hours=ARCHIVE_HOURS + 9)  # 09:00 UTC = 12:00 МСК
    chart = build_chart(_location(measurements=(_measurement(hour),)))
    assert chart is not None
    marks = [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == MEASUREMENT and prim.dash
    ]
    assert len(marks) == 1
    # 09:00 UTC — полдень суток 03.01 по поясу водоёма: метка стоит в середине столбца.
    assert chart.days.index(hour.astimezone(local_zone(MOSCOW)).date()) == 2
    assert marks[0].x0 == pytest.approx(chart.x_of(2) + chart.day_width / 2)
    assert marks[0].y0 == pytest.approx(chart.tracks[0].plot_top)
    assert marks[0].y1 == pytest.approx(chart.tracks[-1].bottom)
    assert "ЗАМЕР" not in chart.labels  # подписи-слова у метки нет
    assert "ЗЕЛЁНАЯ ВЕРТИКАЛЬ — ЧАС ПОЛЕВОГО ЗАМЕРА" in " ".join(chart.footer)


def test_measurement_mark_carries_no_word() -> None:
    """Метка замера — одна вертикаль: ни подписи, ни слова в чернилах метки (ICE-95).

    Владелец попросил не подписывать отсечку замера (2026-11-25): слово у вертикали
    стояло поверх подписей дат и порогов и говорило лишь «здесь замер» — то, что видно
    и по самой линии. Смысл метки держит подвал, а её место читают по оси дат, поэтому
    картинка с замером не несёт ни одной подписи его цвета, а расшифровка появляется
    тогда же, когда и метка. Вертикалей столько, сколько замеров вошло в ряд: два
    замера в один час — две метки (P7).
    """
    hour = START + timedelta(hours=ARCHIVE_HOURS + 9)
    plain = build_chart(_location())
    marked = build_chart(_location(measurements=(_measurement(hour), _measurement(hour))))
    assert plain is not None and marked is not None
    assert "ЗЕЛЁНАЯ ВЕРТИКАЛЬ" not in " ".join(plain.footer)
    assert "ЗЕЛЁНАЯ ВЕРТИКАЛЬ" in " ".join(marked.footer)
    marks = [
        prim
        for prim in marked.primitives
        if isinstance(prim, Line) and prim.color == MEASUREMENT and prim.dash
    ]
    assert len(marks) == 2
    assert not [
        prim for prim in marked.primitives if isinstance(prim, Text) and prim.color == MEASUREMENT
    ]
    assert "ЗАМЕР" not in marked.labels  # слова у метки нет и на картинке с двумя замерами


def test_measurement_ink_is_distinguishable_from_every_chart_color() -> None:
    """Чернила метки не спорят ни с одним цветом графика и видны на белом листе (ICE-87).

    Метка пересекает все дорожки, поэтому её цвет обязан отличаться и от цвета величины,
    и от цвета порога, и от подложек: чернила, слипшиеся с чужим цветом, читались бы как
    часть дорожки (P1). Мерит это палитра отчёта — расхождение в CIELAB не меньше
    :data:`~icewizard.report.palette.DELTA_E_MIN` и контраст к белому листу не меньше
    :data:`~icewizard.report.palette.CONTRAST_TO_WHITE_MIN`, — а не глаз. Цвета берутся у
    самой вёрстки: у нового цвета на дорожке эта проверка и остаётся.
    """
    inks = {
        name: value
        for name, value in vars(chart_module).items()
        if name.isupper() and isinstance(value, tuple) and len(value) == 3 and name != "MEASUREMENT"
    }
    worst, partner = min((delta_e(MEASUREMENT, value), name) for name, value in inks.items())
    assert worst >= DELTA_E_MIN, f"метка сливается с {partner}: ΔE {worst:.1f}"
    assert contrast_to_white(MEASUREMENT) >= CONTRAST_TO_WHITE_MIN


def test_measurement_out_of_row_leaves_no_mark() -> None:
    """Замер, не вошедший в ряд, метки не оставляет — и подвал о ней молчит (P7).

    Метка обещает, что с этого часа дорожки идут от измеренного; там, где этого не
    случилось, вертикаль врала бы о данных. О том, что замер не вошёл, говорит запись
    отчёта (``applied``), а картинка о нём молчит — как молчала бы о любой чужой величине.
    """
    hour = START + timedelta(hours=ARCHIVE_HOURS + 9)
    chart = build_chart(_location(measurements=(_measurement(hour, applied=False),)))
    assert chart is not None
    assert not [
        prim for prim in chart.primitives if isinstance(prim, Line) and prim.color == MEASUREMENT
    ]
    assert "ЗАМЕР" not in " ".join(chart.labels)
    assert "ЗЕЛЁНАЯ ВЕРТИКАЛЬ" not in " ".join(chart.footer)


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
    # Коридор отчёта — толщина пресетов в целевом часе (FR-40), а полоса идёт по суткам
    # и на своём краю несёт итог суток: цель — полдень, и с концом суток её величина
    # больше не совпадает (FR-24). Подпись полосы называет ту же величину, что отчёт.
    assert _target_row(item).day == item.entry.target_day
    bands = [
        prim for prim in chart.primitives if isinstance(prim, Band) and prim.color == CORRIDOR_BAND
    ]
    assert bands
    # Полоса стоит на дорожке льда: коридор — разброс толщины льда, а не снега (ICE-88).
    ice = _track(chart, "ТОЛЩИНА ЛЬДА, СМ")
    assert all(
        ice.plot_top <= point[1] <= ice.bottom
        for prim in bands
        for point in (*prim.upper, *prim.lower)
    )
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
    wind, cloud = _track(chart, "ВЕТЕР, М/С"), _track(chart, "ОБЛАЧНОСТЬ, %")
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
    # Величины целевых суток стоят на числах отчёта: шаг ветра и верх заливки облачности
    # этих суток — на величинах строки разбивки. Слов у края дорожки нет (ICE-118): числа
    # читают по шкале, а не по подписи.
    target = _target_row(item)
    assert target.wind_ms is not None and target.cloud_fraction is not None
    column = item.daily.index(target)
    left, right = chart.x_of(column), chart.x_of(column + 1)
    assert any(
        (round(prim.x0, 3), round(prim.y0, 3))
        == (round(left, 3), round(wind.y(target.wind_ms), 3))
        and (round(prim.x1, 3), round(prim.y1, 3))
        == (round(right, 3), round(wind.y(target.wind_ms), 3))
        for prim in wind_steps
    )
    cloud_points = {(round(x, 3), round(y, 3)) for prim in cloud_fills for x, y in prim.points}
    assert (round(left, 3), round(cloud.y(target.cloud_fraction), 3)) in cloud_points
    assert (round(right, 3), round(cloud.y(target.cloud_fraction), 3)) in cloud_points
    assert not [
        text for text in _inside_labels(chart) if text.startswith(("ВЕТЕР ", "ОБЛАЧНОСТЬ "))
    ]


# --- Дорожка осадков: столбики суток и значки вида (ICE-87, FR-30) --------------


def _precip_bars(chart: Chart) -> list[Rect]:
    """Столбики осадков в сцене: у дорожки осадков своя заливка столбика."""
    return [
        prim for prim in chart.primitives if isinstance(prim, Rect) and prim.color == PRECIP_FILL
    ]


def _precip_droplets(chart: Chart) -> list[Polygon]:
    """Силуэты капель: залитые многоугольники цвета дорожки осадков."""
    return [
        prim for prim in chart.primitives if isinstance(prim, Polygon) and prim.color == PRECIP
    ]


def _precip_strokes(chart: Chart) -> list[Line]:
    """Штрихи снежинок — лучи и веточки.

    Верх столбика тоже нарисован линией цвета осадков, поэтому снежинку отличает
    отсутствие горизонталей: лучи идут через 60°, веточки — под 60° к своему лучу
    (вертикальный луч при этом есть), а верх столбика — горизонталь.
    """
    return [
        prim
        for prim in chart.primitives
        if isinstance(prim, Line) and prim.color == PRECIP and prim.y0 != prim.y1
    ]


def _x_range(prim: Rect | Line | Polygon) -> tuple[float, float]:
    """Размах примитива по ``x``: по нему видно, в чьём столбце суток он стоит."""
    xs = [point[0] for point in prim.points] if isinstance(prim, Polygon) else [prim.x0, prim.x1]
    return min(xs), max(xs)


def _y_range(prim: Rect | Line | Polygon) -> tuple[float, float]:
    """Размах примитива по ``y``: по нему видно, где он стоит на дорожке."""
    ys = [point[1] for point in prim.points] if isinstance(prim, Polygon) else [prim.y0, prim.y1]
    return min(ys), max(ys)


def _in_column(prim: Rect | Line | Polygon, left: float, right: float) -> bool:
    """Стоит ли примитив целиком в столбце суток: от ``left`` до ``right``."""
    low, high = _x_range(prim)
    return left <= low and high <= right


#: Штрих снежинки — ``x0, y0, x1, y1``: концы в том порядке, как их нарисовал значок.
Segment = tuple[float, float, float, float]


def _width_at(points: tuple[tuple[float, float], ...], y: float) -> float:
    """Ширина силуэта на высоте ``y``: по пересечениям его сторон с горизонталью.

    По одним вершинам ширину капли не прочитать: её силуэт набран точками дуги, и на
    заданной высоте вершины может и не быть — поэтому берутся пересечения сторон.
    """
    xs: list[float] = []
    for (x0, y0), (x1, y1) in zip(points, (*points[1:], points[0]), strict=True):
        if y0 == y1 or (y0 - y) * (y1 - y) > 0:
            continue
        xs.append(x0 + (x1 - x0) * (y - y0) / (y1 - y0))
    return max(xs) - min(xs)


def _segment(prim: Line) -> Segment:
    """Штрих значка в виде четырёх чисел: так его и видно у ``Line``."""
    return (prim.x0, prim.y0, prim.x1, prim.y1)


def _length(prim: Line) -> float:
    """Длина штриха: у лучей снежинки она впятеро больше, чем у их веточек."""
    return math.hypot(prim.x1 - prim.x0, prim.y1 - prim.y0)


def _mirror(
    segment: Segment, *, axis_x: float | None = None, axis_y: float | None = None
) -> Segment:
    """Зеркало штриха по вертикальной оси значка (``axis_x``) или по горизонтальной."""
    x0, y0, x1, y1 = segment
    if axis_x is not None:
        x0, x1 = 2 * axis_x - x0, 2 * axis_x - x1
    if axis_y is not None:
        y0, y1 = 2 * axis_y - y0, 2 * axis_y - y1
    return (x0, y0, x1, y1)


def _distance(one: Segment, other: Segment) -> float:
    """Насколько далеки два штриха: у зеркальной пары порядок концов бывает обратным."""
    straight = max(abs(a - b) for a, b in zip(one, other, strict=True))
    swapped = max(abs(a - b) for a, b in zip(one, (*other[2:], *other[:2]), strict=True))
    return min(straight, swapped)


def _nearest(target: Segment, drawn: list[Segment]) -> float:
    """Расстояние до ближайшего штриха значка: зеркалу обязано найтись место среди них."""
    return min(_distance(target, segment) for segment in drawn)


def test_precip_track_shows_daily_sums_and_kind_icons() -> None:
    """Осадки — столбик суммы за сутки, а вид — значок над ним (FR-30, ICE-87).

    Дорожка проверяется с двух сторон: числами столбиков (они стоят на нуле шкалы
    и доходят до суммы суток отчёта) и значками (дождь — капля, снег — снежинка,
    смешанные — обе): вид нельзя показать цветом, он уже занят величиной (P1).
    """
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    precip = _track(chart, "ОСАДКИ, ММ")
    # В окне подставленного ряда есть все виды: дождь, снег, смесь и измеренный ноль.
    kinds = [row.precip_type for row in item.daily]
    assert set(kinds) == set(PRECIP_KINDS)
    bars = _precip_bars(chart)
    assert len(bars) == len(item.daily)
    for index, row in enumerate(item.daily):
        assert row.precip_kg_m2 is not None
        bar = bars[index]
        assert bar.x0 == pytest.approx(chart.x_of(index))
        assert bar.x1 == pytest.approx(chart.x_of(index + 1))
        assert bar.y1 == pytest.approx(precip.y(0.0))  # основание — ноль шкалы
        assert bar.y0 == pytest.approx(precip.y(row.precip_kg_m2))
        # Верх столбика обведён: даже у нулевой суммы столбик виден линией.
        assert any(
            isinstance(prim, Line)
            and prim.color == PRECIP
            and prim.width == 2
            and prim.y0 == pytest.approx(prim.y1)
            and prim.y0 == pytest.approx(bar.y0)
            and prim.x0 == pytest.approx(bar.x0)
            for prim in chart.primitives
        )
    # Значок стоит в столбце своих суток и в полосе над шкалой: столбик до него не
    # доходит даже у самой большой суммы суток, поэтому значок читается целиком.
    icons: list[Rect | Line | Polygon] = [*_precip_droplets(chart), *_precip_strokes(chart)]
    assert icons
    for index, row in enumerate(item.daily):
        left, right = chart.x_of(index), chart.x_of(index + 1)
        droplet = any(_in_column(prim, left, right) for prim in _precip_droplets(chart))
        snowflake = any(_in_column(prim, left, right) for prim in _precip_strokes(chart))
        assert droplet == (row.precip_type in (PrecipType.RAIN, PrecipType.MIXED))
        assert snowflake == (row.precip_type in (PrecipType.SNOW, PrecipType.MIXED))
        column = [prim for prim in icons if _in_column(prim, left, right)]
        assert all(high <= precip.y_top for _, high in map(_y_range, column))
        if row.precip_kg_m2 is not None:
            assert all(high <= precip.y(row.precip_kg_m2) for _, high in map(_y_range, column))
    # Слов у края дорожки нет (ICE-118): сумма целевых суток стоит столбиком, и её число
    # читают по шкале, а не по подписи.
    target = _target_row(item)
    assert target.precip_kg_m2 is not None
    assert not [text for text in _inside_labels(chart) if text.startswith("ОСАДКИ ")]
    # Расшифровка значков стоит в подвале: не на всяком окне она видна в подписи.
    assert "КАПЛЯ ДОЖДЬ" in " ".join(chart.footer)


def test_precip_without_kinds_keeps_bars_and_drops_icons() -> None:
    """Сумма измерена, а вид — нет: столбик есть, значка и расшифровки нет (P7).

    Так выглядит ряд источника, который даёт массу осадков, но не называет их вид:
    картинка обязана показать сумму и промолчать о виде, а не подставить каплю или
    снежинку по температуре — подставленный вид был бы выдумкой, а не отчётом (P7).
    """
    item = _location()
    without_kinds = replace(item, daily=tuple(replace(row, precip_type=None) for row in item.daily))
    chart = build_chart(without_kinds)
    assert chart is not None
    assert len(_precip_bars(chart)) == len(item.daily)  # суммы те же — столбики на месте
    assert _precip_droplets(chart) == []
    assert _precip_strokes(chart) == []
    assert "КАПЛЯ" not in " ".join(chart.footer)


def test_precip_track_without_measurements_is_empty() -> None:
    """Источник без осадков: дорожка подписана, но пуста — ни столбиков, ни значков (P7)."""
    chart = build_chart(_location(precip=False))
    assert chart is not None
    assert _track(chart, "ОСАДКИ, ММ").low == 0.0  # дорожка подписана и читается от нуля
    assert _precip_bars(chart) == []
    assert _precip_droplets(chart) == []
    assert _precip_strokes(chart) == []
    assert "КАПЛЯ" not in " ".join(chart.footer)


def test_missing_day_leaves_no_precip_bar_or_icon() -> None:
    """Сутки без измерений не дают ни столбика, ни значка: пропуск — не ноль (P7).

    Из ряда выброшены сутки дождя: они остаются на оси (иначе время сжималось бы),
    но остаются пустыми — столбик сказал бы «дождя не было», а его не измеряли.
    """
    rain_day = range(93, 117)  # сутки дождя 05.01 по московскому времени
    intact = _location()
    broken = _location(drop=rain_day)
    assert date(2025, 1, 5) in [row.day for row in intact.daily]
    assert date(2025, 1, 5) not in [row.day for row in broken.daily]
    full = build_chart(intact)
    chart = build_chart(broken)
    assert full is not None and chart is not None
    # Столбиков ровно по суткам отчёта, и у суток пропуска столбика нет.
    assert len(_precip_bars(full)) == len(intact.daily)
    assert len(_precip_bars(chart)) == len(broken.daily)
    assert chart.days == full.days  # ось та же: сутки не исчезли, они пусты
    missing = chart.days.index(date(2025, 1, 5))
    left, right = chart.x_of(missing), chart.x_of(missing + 1)
    assert not [prim for prim in _precip_bars(chart) if _in_column(prim, left, right)]
    # Капля дождя пропала вместе со своими сутками, а не переехала к соседям.
    assert not [prim for prim in _precip_droplets(chart) if _in_column(prim, left, right)]
    assert len(_precip_droplets(chart)) == len(_precip_droplets(full)) - 1


def test_precip_icons_fit_their_column_even_when_axis_is_compressed() -> None:
    """Значок вида вписан в столбец суток: у длинного окна он мельчает, а не наезжает.

    Столбец длинной реконструкции уже пары значков (16 + 16 пикселей), поэтому
    размер берётся из ширины столбца: значок обязан остаться в своих сутках, даже
    когда ось сжата, — иначе вид суток читался бы по соседнему столбцу (P1).
    """
    for hours in (ARCHIVE_HOURS + FORECAST_HOURS, ARCHIVE_HOURS + 24 * 120):
        chart = build_chart(_location(hours=hours, corridor=False))
        assert chart is not None
        icons: list[Rect | Line | Polygon] = [*_precip_droplets(chart), *_precip_strokes(chart)]
        assert icons, hours
        for prim in icons:
            inside = [
                index
                for index in range(len(chart.days))
                if _in_column(prim, chart.x_of(index), chart.x_of(index + 1))
            ]
            assert len(inside) == 1, (hours, prim)
    compressed = build_chart(_location(hours=ARCHIVE_HOURS + 24 * 120, corridor=False))
    assert compressed is not None
    assert compressed.day_width < DAY_WIDTH  # у длинного окна столбец сжат


def test_droplet_icon_is_a_drop_not_a_circle() -> None:
    """Капля дождя — капля, а не круг с шипом: остриё вверху, низ дугой (ICE-87).

    Круг, к которому сверху приставлено остриё, каплей не читается: у капли бока
    сужаются к острию, а низ остаётся круглым. Проверка меряет силуэт дождевых суток:
    остриё и низ стоят по оси значка, силуэт выше, чем шире, а у острия он втрое уже
    самой широкой своей части — у прежнего значка ширина у острия почти достигала
    самой большой.
    """
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    rain_days = [
        index for index, row in enumerate(item.daily) if row.precip_type is PrecipType.RAIN
    ]
    assert rain_days
    for index in rain_days:
        left, right = chart.x_of(index), chart.x_of(index + 1)
        [droplet] = [prim for prim in _precip_droplets(chart) if _in_column(prim, left, right)]
        points = droplet.points
        top = min(point[1] for point in points)
        bottom = max(point[1] for point in points)
        wide = max(point[0] for point in points) - min(point[0] for point in points)
        height = bottom - top
        axis = chart.x_of(index) + chart.day_width / 2
        assert height > wide  # капля выше, чем шире: у круга с шипом это не так
        tip = [point for point in points if point[1] == top]
        low = [point for point in points if point[1] == bottom]
        assert (len(tip), len(low)) == (1, 1)  # у острия и у низа — по одной вершине
        assert tip[0][0] == pytest.approx(axis)
        assert low[0][0] == pytest.approx(axis)
        # К острию силуэт сужается: у острия он втрое уже самой широкой части.
        widths = [_width_at(points, top + height * share) for share in (0.1, 0.2, 0.3)]
        assert widths == sorted(widths)
        assert widths[0] < wide / 3


def test_snowflake_icon_has_branches_on_all_six_arms() -> None:
    """Снежинка симметрична: веточки у всех шести концов, а не у трёх (ICE-87).

    У первой редакции дорожки веточки стояли только на той половине луча, что обращена
    к его началу, поэтому из шести концов веточки были у трёх и значок выходил
    однобоким. Проверка берёт штрихи снежных суток и требует зеркала: у каждого штриха
    есть пара и по вертикальной оси значка, и по горизонтальной.
    """
    item = _location()
    chart = build_chart(item)
    assert chart is not None
    snow_days = [
        index for index, row in enumerate(item.daily) if row.precip_type is PrecipType.SNOW
    ]
    assert snow_days
    for index in snow_days:
        left, right = chart.x_of(index), chart.x_of(index + 1)
        strokes = [prim for prim in _precip_strokes(chart) if _in_column(prim, left, right)]
        assert strokes
        # Вертикальный луч — самая длинная вертикаль значка: по нему и видны его оси.
        upright = [prim for prim in strokes if prim.x0 == prim.x1]
        axis = max(upright, key=_length)
        assert _length(axis) == pytest.approx(max(_length(prim) for prim in strokes))
        axis_x = axis.x0
        axis_y = (axis.y0 + axis.y1) / 2
        assert axis_x == pytest.approx((left + right) / 2)  # значок стоит в своих сутках
        drawn = [_segment(prim) for prim in strokes]
        for segment in drawn:
            mirrored_x = _nearest(_mirror(segment, axis_x=axis_x), drawn)
            mirrored_y = _nearest(_mirror(segment, axis_y=axis_y), drawn)
            assert mirrored_x == pytest.approx(0.0, abs=1e-6)
            assert mirrored_y == pytest.approx(0.0, abs=1e-6)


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
    # Целевые сутки — сутки полудня цели (FR-24): стык стоит на 03.01 в 00:00 МСК, это
    # ещё ночь, поэтому цель — полдень тех же суток, 03.01, и толщину в ней называет шапка
    # картинки, а не подпись у края дорожки (ICE-118): у дорожек стоят одни числа шкалы.
    assert moscow.entry.target_day == date(2025, 1, 3)
    assert f"ЛЁД {cm_value(moscow.entry.h_ice_m)} СМ" in " ".join(moscow_chart.subtitle)
    assert not [text for text in _inside_labels(moscow_chart) if text.startswith("ЛЁД ")]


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

