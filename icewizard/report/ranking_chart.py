"""Картинка мест: локации по суткам и ломаная места поверх клеток (ICE-79, Q19).

Картинка отвечает на вопрос, которого нет в тексте отчёта: как локации меняются
местами со временем. Столбцы — сутки окна отчёта с датами в шапке, строки —
локации, а в клетке стоят две величины друг над другом: снег в верхней половине,
лёд в нижней — в природе снег лежит на льду (решения Q19, ICE-81), — и каждое число
отцентровано в своей половине.

Поверх клеток идёт ломаная места: её вершины стоят в центрах клеток, а линия
связывает позиции одной и той же локации в разные дни (решение Q19). Поэтому
строки стоят по местам столбца-якоря — суток составления прогноза (решение Q19):
в этом столбце ломаная начинается в своей строке, а дальше видно, кто с кем
поменялся местами. Числа в клетке при этом принадлежат локации строки: строка —
это локация, а столбец — сутки; ломаная же показывает, какие места занимала
локация в остальные дни. Сутки без данных ломаной не рвут и клетку не оставляют
пустой: величина считается сохранённой с предыдущего дня (решение Q19). Это не
нули вместо пропусков (P7), а уговор картинки: перенос применён и к величинам, и
к месту, и о нём сказано подписью под шапкой.

Ломаная есть у каждой строки, и цвет у каждой свой
(:mod:`icewizard.report.palette`): строк столько, сколько локаций отчёта, и одна
общая линия не сказала бы, чья она. «В рейтинге / вне рейтинга» картинка не
различает (ICE-85): рейтинг FR-25 относится к целевому моменту, а столбцы — ко
всему окну прогноза, и в сутки, которых фильтр не касался, место у локации есть.
Место строки — её место в столбце-якоре; у кого места нет вовсе (данных не было),
тот стоит внизу и подписан прочерком, как и раньше.

Вёрстка ничего не считает (P2): величины берутся из суток отчёта
(:class:`~icewizard.report.model.DailyBreakdown`), а место — порядок локаций по
этим суткам по тем же признакам, что FR-26 называет для целевого момента.
Пиксели и файл — :mod:`icewizard.report.raster` и :mod:`icewizard.report.png`;
векторный вывод (ICE-74) получит те же примитивы.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from ..ranking import local_zone
from . import font
from .chart import AXIS, FORECAST_BAND, GRID, INK, MUTED, SEAM
from .model import LocationReport, Report, cm_value, day_columns, moment_pair
from .palette import line_color
from .raster import WHITE, Color, Line, Point, Primitive, Rect, Text, paint
from .texts import CHART_NOTE

__all__ = [
    "RANKING_IMAGE_KEY",
    "RANKING_IMAGE_NAME",
    "RankingChart",
    "RankingRow",
    "build_ranking_chart",
    "ranking_png",
]

#: Имя файла картинки мест: лежит рядом с отчётом среди картинок локаций (FR-30).
#: Имя постоянное, в отличие от ``<location_id>.png``: картинка одна на отчёт.
RANKING_IMAGE_NAME = "ranking.png"

#: Ключ картинки мест в ссылках ``md``: у неё нет ``location_id``, поэтому ссылка
#: адресуется зарезервированным ключом (ICE-79).
RANKING_IMAGE_KEY = "ranking"

#: Ширина столбца суток: ``10.6`` и подпись ``ДД.ММ`` занимают 27 и 34 пикселя.
DAY_WIDTH = 38.0
#: Пределы ширины таблицы: короткое окно растягивается, длинное — сжимается, но
#: не ниже читаемого столбца (в клетке два числа).
PLOT_WIDTH_MIN = 320.0
PLOT_WIDTH_MAX = 3600.0
#: Столько столбцов суток показывает картинка: дольше (``history`` за сезон) —
#: ось прореживается, а не превращается в ленту (FR-27: набор суток ограничен).
MAX_DAYS = 40
#: Половина клетки — число и воздух вокруг; половин в клетке две: снег сверху, лёд
#: снизу — в природе снег лежит на льду (Q19, ICE-81).
HALF_HEIGHT = font.LINE + 4
#: Высота клетки: две половины, а центр клетки свободен под вершину ломаной —
#: поэтому линия проходит между числами, а не по ним.
CELL_HEIGHT = 2 * HALF_HEIGHT
#: Шапка таблицы — строка дат ``ДД.ММ``.
HEADER_HEIGHT = font.LINE + 6
#: Ширина левой колонки: место и имя локации; длиннее не бывает — имя обрезается.
LABEL_WIDTH_MAX = 300.0
#: Поля картинки: слева воздух и колонка подписей, справа воздух, снизу — подвал.
MARGIN_LEFT = 12.0
MARGIN_RIGHT = 24.0
LABEL_GAP = 10.0
TITLE_Y = 8.0
SUBTITLE_Y = 34.0
TABLE_GAP = 12.0
FOOTER_GAP = 14.0

#: Заголовок картинки: её отчуждают от отчёта, поэтому она называет себя сама.
TITLE = "МЕСТА ЛОКАЦИЙ ПО СУТКАМ"


@dataclass(frozen=True)
class RankingRow:
    """Строка таблицы: локация, её место по суткам и величины в клетках.

    ``place`` — место в каждые сутки оси (``None`` — данных нет ни своих, ни
    перенесённых); ``ice_m``/``snow_m`` — величины клеток в метрах (P1: внутри
    СИ, сантиметры появляются только в тексте), ``carried`` — величина взята с
    предыдущего дня, а не из этих суток (решение Q19). ``color`` — цвет ломаной
    этой строки: он роздан по номеру строки сверху вниз
    (:func:`icewizard.report.palette.line_color`), поэтому у каждой локации свой и
    один и тот же в каждом прогоне (ICE-85).
    """

    location_id: str
    name: str
    place: tuple[int | None, ...]
    ice_m: tuple[float | None, ...]
    snow_m: tuple[float | None, ...]
    carried: tuple[bool, ...]
    color: Color

    def ice_text(self, index: int) -> str:
        """Лёд этих суток в сантиметрах — нижняя половина клетки; пусто — данных нет."""
        value = self.ice_m[index]
        return "" if value is None else cm_value(value)

    def snow_text(self, index: int) -> str:
        """Снег этих суток в сантиметрах — верхняя половина клетки; пусто — данных нет."""
        value = self.snow_m[index]
        return "" if value is None else cm_value(value)

    def is_carried(self, index: int) -> bool:
        """Перенесена ли величина этих суток с предыдущих дней (решение Q19)."""
        return self.carried[index]

    def label(self, anchor_index: int) -> str:
        """Левая колонка: место в столбце-якоре и имя локации.

        Место в подписи — то, по которому строка поставлена, а не место отчёта
        (FR-24): читатель картинки видит, что порядок строк — по столбцу-якорю, а
        его дату называет подзаголовок. ``—`` стоит там, где в этом столбце данных
        нет вовсе: строку всё равно видно.
        """
        place = self.place[anchor_index]
        return f"{'—' if place is None else place}. {self.name}"


# --- Перенос величин по суткам (решение Q19) -----------------------------------


@dataclass(frozen=True)
class _Carried:
    """Величины локации по столбцам оси: свои или перенесённые с предыдущих суток.

    ``ice``/``snow`` — то, что стоит в клетках (м), ``mass``/``atdd`` — то, по
    чему считается место (FR-26: снег и ATDD — тай-брейкеры), ``carried`` —
    величина взята с предыдущих суток оси, а своих данных не было (Q19).
    """

    ice: tuple[float | None, ...]
    snow: tuple[float | None, ...]
    mass: tuple[float | None, ...]
    atdd: tuple[float | None, ...]
    carried: tuple[bool, ...]

    @classmethod
    def empty(cls, count: int) -> _Carried:
        """Пустой ряд: у локации нет ни одних суток с данными (P7)."""
        blanks: tuple[float | None, ...] = (None,) * count
        return cls(ice=blanks, snow=blanks, mass=blanks, atdd=blanks, carried=(False,) * count)


def _carry(item: LocationReport, axis: Sequence[date]) -> _Carried:
    """Разложить сутки локации по оси, перенося величины через дыры (Q19).

    День без данных (в разбивке его нет: часов этих суток в ряду не было либо ни
    один из них не нёс температуры — ICE-90) берёт величину предыдущих суток оси:
    ломаная не рвётся, а в клетке стоит то же число, что вчера, и оно помечено
    перенесённым — по подписи видно, что это не замер сегодняшнего дня. До первых
    данных переносить нечего: там клетка пуста (P7), и ломаная начинается позже.
    """
    by_day = {row.day: row for row in item.daily}
    ice: list[float | None] = []
    snow: list[float | None] = []
    mass: list[float | None] = []
    atdd: list[float | None] = []
    flags: list[bool] = []
    last: tuple[float, float, float, float] | None = None
    for day in axis:
        row = by_day.get(day)
        if row is not None:
            last = (row.h_ice_m, row.h_snow_m, row.m_snow_kg_m2, row.atdd_c_day)
            ice.append(row.h_ice_m)
            snow.append(row.h_snow_m)
            mass.append(row.m_snow_kg_m2)
            atdd.append(row.atdd_c_day)
            flags.append(False)
            continue
        if last is None:
            ice.append(None)
            snow.append(None)
            mass.append(None)
            atdd.append(None)
            flags.append(False)
            continue
        ice.append(last[0])
        snow.append(last[1])
        mass.append(last[2])
        atdd.append(last[3])
        flags.append(True)
    return _Carried(
        ice=tuple(ice),
        snow=tuple(snow),
        mass=tuple(mass),
        atdd=tuple(atdd),
        carried=tuple(flags),
    )


def _places(
    axis: Sequence[date],
    carried: Mapping[str, _Carried],
    locations: Sequence[str],
) -> dict[str, tuple[int | None, ...]]:
    """Места локаций по каждым суткам оси — то, что рисует ломаная (FR-26, Q19).

    Место в сутки считается по тем же признакам, что FR-26 называет для целевого
    момента, но по величинам этих суток: толщина по убыванию, затем меньше массы
    снега, меньше ATDD, затем ``location_id`` (воспроизводимость NFR-8). Морозные
    часы и риск-флаги FR-26 за сутки не считаются — в разбивке отчёта их нет, и
    подставлять их нельзя (P7): вместо них порядок доводит ``location_id``.

    Участвуют все локации отчёта, а не только рейтинг целевого момента (ICE-85):
    рейтинг отвечает на вопрос «куда ехать в этот час», а картинка — «кто где был
    все сутки окна», и локация, отсечённая фильтром FR-25 на целевой момент, в
    остальные сутки стоит в таблице наравне со всеми. Сутки без величины места не
    имеют: сравнивать нечего (P7).
    """
    result: dict[str, list[int | None]] = {location_id: [] for location_id in locations}
    for index in range(len(axis)):
        known = [
            (
                location_id,
                carried[location_id].ice[index],
                carried[location_id].mass[index],
                carried[location_id].atdd[index],
            )
            for location_id in locations
            if carried[location_id].ice[index] is not None
        ]
        ordered = sorted(
            known,
            key=lambda row: (
                -(row[1] or 0.0),
                row[2] if row[2] is not None else 0.0,
                row[3] if row[3] is not None else 0.0,
                row[0],
            ),
        )
        position = {row[0]: place for place, row in enumerate(ordered, start=1)}
        for location_id in locations:
            result[location_id].append(position.get(location_id))
    return {location_id: tuple(values) for location_id, values in result.items()}


def _rows(
    report: Report,
    axis: Sequence[date],
    carried: Mapping[str, _Carried],
    places: Mapping[str, tuple[int | None, ...]],
    anchor_index: int,
) -> tuple[RankingRow, ...]:
    """Строки картинки: по месту в столбце-якоре, все локации отчёта (Q19, ICE-85).

    Порядок строк — по месту в столбце-якоре (сутки составления прогноза, решение
    Q19), а не по месту отчёта: так ломаная начинается в своей строке, а
    перестановки видны. Рейтинг целевого момента порядок не задаёт: картинка
    показывает всё окно, и локация, отсечённая фильтром FR-25 на целевой момент, в
    остальные сутки стоит наравне со всеми. Локация без места в якоре (данных не
    было вовсе) идёт в конец и стоит в порядке отчёта, как в таблице 1.10.

    Цвет роздан по номеру строки сверху вниз: первая строка берёт первый цвет
    палитры, вторая — второй (:func:`icewizard.report.palette.line_color`). Отсюда
    «то же место в списке — тот же цвет»: цвет не зависит ни от имён локаций, ни от
    того, сколько строк стало (ICE-85).
    """
    blanks = _Carried.empty(len(axis))

    def anchor_place(item: LocationReport) -> tuple[bool, int]:
        """Ключ порядка строк: место в якоре; без места — в конец, порядок отчёта."""
        place = places.get(item.location_id, (None,) * len(axis))[anchor_index]
        return (place is None, place or 0)

    rows: list[RankingRow] = []
    for index, item in enumerate(sorted(report.locations, key=anchor_place)):
        values = carried.get(item.location_id, blanks)
        rows.append(
            RankingRow(
                location_id=item.location_id,
                name=item.name,
                place=places.get(item.location_id, (None,) * len(axis)),
                ice_m=values.ice,
                snow_m=values.snow,
                carried=values.carried,
                color=line_color(index),
            )
        )
    return tuple(rows)


# --- Готовая сцена -------------------------------------------------------------


@dataclass(frozen=True)
class RankingChart:
    """Готовая сцена картинки мест: что рисовать (пиксели считает :mod:`raster`).

    ``days`` — сутки оси по возрастанию, каждым суткам отведён свой столбец
    шириной :attr:`day_width`; ``rows`` — строки сверху вниз в том же порядке, что
    видит читатель (Q19: по месту в столбце-якоре, у каждой строки свой цвет).
    ``anchor_index`` — столбец, по которому расставлены строки (решение Q19):
    сутки составления прогноза, а у прогона ``history`` — ближайшие сутки оси, и
    подзаголовок называет их датой. ``today_index`` — те же сутки, когда они в оси:
    по ним помечены сегодняшние сутки шапки; ``None`` — сегодняшних суток в окне
    нет (``history``), и придумывать их нельзя (P7). ``forecast_index`` — первые
    прогнозные сутки (``None`` — прогноза в окне нет или пояса разные).

    Ломаная места идёт по центрам клеток (:meth:`place_line`): центр клетки
    свободен от чисел, поэтому линия не режет подписи. Вершина есть только там,
    где место известно (P7), — поэтому ломаная честно начинается и кончается.
    """

    title: str
    subtitle: tuple[str, ...]
    footer: tuple[str, ...]
    days: tuple[date, ...]
    day_width: float
    x_left: float
    x_right: float
    rows_top: float
    half_height: float
    anchor_index: int
    today_index: int | None
    forecast_index: int | None
    rows: tuple[RankingRow, ...]
    primitives: tuple[Primitive, ...]
    width: int
    height: int
    background: Color = WHITE

    @property
    def cell_height(self) -> float:
        """Высота клетки: две половины — снег сверху, лёд снизу (Q19, ICE-81)."""
        return 2 * self.half_height

    @property
    def header_top(self) -> float:
        """Верх шапки таблицы: над ней заголовок и подзаголовок."""
        return self.rows_top - HEADER_HEIGHT

    @property
    def rows_bottom(self) -> float:
        """Низ последней строки: под ним подвал."""
        return self.rows_top + self.cell_height * len(self.rows)

    def x_of(self, index: int) -> float:
        """Левая граница столбца суток по индексу: ``index == 0`` — начало таблицы."""
        return self.x_left + index * self.day_width

    def day_center(self, index: int) -> float:
        """Середина столбца суток: по ней центрируются числа клеток и даты шапки."""
        return self.x_of(index) + self.day_width / 2

    def row_center(self, index: int) -> float:
        """Середина строки: здесь вершина ломаной и середина подписи строки."""
        return self.rows_top + index * self.cell_height + self.cell_height / 2

    def half_center(self, row_index: int, half: int) -> float:
        """Середина половины клетки: ``0`` — верхняя (снег), ``1`` — нижняя (лёд)."""
        if half not in (0, 1):
            raise ValueError(f"половин в клетке две, получено {half}")
        return self.row_center(row_index) + (half - 0.5) * self.half_height

    def place_center(self, place: int) -> float:
        """Середина строки места: ``1`` — верхняя строка, место рейтинга (Q19).

        Строки стоят по месту «сегодня», поэтому строка места — та же, где локация
        стоит в этом столбце; в остальные сутки строка места показывает, где
        локация стояла тогда.
        """
        if place < 1:
            raise ValueError(f"места считаются с единицы, получено {place}")
        return self.rows_top + (place - 0.5) * self.cell_height

    def place_line(self, row: RankingRow) -> tuple[Point, ...]:
        """Вершины ломаной места: центры клеток на строках мест суток (Q19)."""
        return _place_points(
            row.place, self.day_width, self.x_left, self.rows_top, self.cell_height
        )

    @property
    def labels(self) -> tuple[str, ...]:
        """Все подписи картинки — по ним проверяется, что шрифт их покрывает."""
        return tuple(prim.text for prim in self.primitives if isinstance(prim, Text))

    @property
    def sources(self) -> tuple[str, ...]:
        """Атрибуции источников в подвале (FR-37): по ним свериться с отчётом."""
        return tuple(line for line in self.footer if line.startswith("ИСТОЧНИК:"))


# --- Дальше: сборка сцены и файла ---


def ranking_png(report: Report) -> bytes | None:
    """Картинка мест готовым ``png``; ``None`` — суток нет ни у одной локации.

    Пустая таблица не рисуется: без суток на ней были бы одни подписи, и она
    сказала бы «мест нет» вместо «данных нет» — это уже сказано в отчёте (P7).
    """
    chart = build_ranking_chart(report)
    if chart is None:
        return None
    return paint(chart, source=f"ice-wizard {chart.width}×{chart.height}")


def build_ranking_chart(report: Report) -> RankingChart | None:
    """Собрать сцену картинки мест по готовому отчёту (ICE-79).

    Вёрстка ничего не пересчитывает: величины берутся из суток отчёта
    (``item.daily``), а места — из этих же величин по правилу FR-26 (P2). Суток
    нет ни у одной локации — картинки нет (P7).

    Строки идут сверху вниз в порядке картинки, столбцы — сутки оси: так ломаная
    места читается как «кто где был», а не как порядок конфига (Q19).
    """
    items = tuple(item for item in report.locations if item.daily)
    if not items:
        return None
    zone_name = report.common_timezone()
    days = _axis_days(items)
    today = report.generated_at.astimezone(local_zone(zone_name or "UTC")).date()
    axis = _axis(days, today)
    anchor_index = _anchor_index(axis, today)
    today_index = axis.index(today) if today in axis else None
    values = _series(report, items, axis)
    places = _places(axis, values, [item.location_id for item in report.locations])
    rows = _rows(report, axis, values, places, anchor_index)
    day_width = _day_width(len(axis))
    labels = tuple(_fit(row.label(anchor_index), LABEL_WIDTH_MAX) for row in rows)
    label_width = max((font.text_width(text) for text in labels), default=float(MARGIN_LEFT))
    x_left = MARGIN_LEFT + label_width + LABEL_GAP
    x_right = x_left + day_width * len(axis)
    width = int(round(x_right + MARGIN_RIGHT))
    subtitle = _subtitle_lines(
        report, days, axis, axis[anchor_index], zone_name, width, locations=len(rows)
    )
    forecast_index = _forecast_index(axis, items, zone_name)
    footer = _footer_lines(
        report,
        shown=len(axis),
        total=len(days),
        forecast=forecast_index is not None,
        width=width,
    )
    header_top = SUBTITLE_Y + len(subtitle) * font.LINE + TABLE_GAP
    rows_top = header_top + HEADER_HEIGHT
    plot_bottom = rows_top + CELL_HEIGHT * len(rows)
    height = int(round(plot_bottom + FOOTER_GAP + len(footer) * font.LINE + 6))

    def day_center(index: int) -> float:
        """Середина столбца суток: по ней центрируются дата шапки и числа клеток."""
        return x_left + index * day_width + day_width / 2

    def row_center(index: int) -> float:
        """Середина строки: середина подписи локации и вершина ломаной места."""
        return rows_top + index * CELL_HEIGHT + CELL_HEIGHT / 2

    def half_center(row_index: int, half: int) -> float:
        """Середина половины клетки: ``0`` — верхняя (снег), ``1`` — нижняя (лёд)."""
        return row_center(row_index) + (half - 0.5) * HALF_HEIGHT

    parts: list[Primitive] = [Text(MARGIN_LEFT, TITLE_Y, TITLE, INK, size=2)]
    parts.extend(
        Text(MARGIN_LEFT, SUBTITLE_Y + index * font.LINE, line, MUTED)
        for index, line in enumerate(subtitle)
    )
    if forecast_index is not None:
        parts.append(
            Rect(x_left + forecast_index * day_width, rows_top, x_right, plot_bottom, FORECAST_BAND)
        )
    for index in range(1, len(axis)):
        x = x_left + index * day_width
        parts.append(Line(x, header_top, x, plot_bottom, GRID))
    for index in range(len(rows) + 1):
        y = rows_top + index * CELL_HEIGHT
        parts.append(Line(x_left, y, x_right, y, GRID))
    if today_index is not None:
        today_x = x_left + today_index * day_width
        parts.append(Line(today_x, header_top, today_x, plot_bottom, SEAM, dash=5))
    parts.append(Line(x_left, header_top, x_right, header_top, AXIS))
    parts.append(Line(x_left, plot_bottom, x_right, plot_bottom, AXIS))
    parts.append(Line(x_left, header_top, x_left, plot_bottom, AXIS))
    parts.append(Line(x_right, header_top, x_right, plot_bottom, AXIS))
    for row in rows:
        # Ломаная каждой строки — своим цветом: линий столько, сколько локаций, и
        # общий цвет не сказал бы, чья она (ICE-85).
        points = _place_points(row.place, day_width, x_left, rows_top, CELL_HEIGHT)
        for start_point, end_point in zip(points, points[1:], strict=False):
            parts.append(
                Line(
                    start_point[0],
                    start_point[1],
                    end_point[0],
                    end_point[1],
                    row.color,
                    width=2,
                )
            )
        for x, y in points:
            parts.append(Rect(x - 1.5, y - 1.5, x + 1.5, y + 1.5, row.color))
    for index, day in enumerate(axis):
        color = INK if index == today_index else MUTED
        parts.append(Text(day_center(index), header_top + 3, _day_text(day), color, align="center"))
    for row_index, row in enumerate(rows):
        for index in range(len(axis)):
            color = MUTED if row.is_carried(index) else INK
            # Снег сверху, лёд снизу: в природе снег лежит поверх льда (ICE-81).
            for half, text in ((0, row.snow_text(index)), (1, row.ice_text(index))):
                if text:
                    parts.append(
                        Text(
                            day_center(index),
                            half_center(row_index, half),
                            text,
                            color,
                            align="center",
                            valign="middle",
                        )
                    )
    for index, text in enumerate(labels):
        parts.append(Text(MARGIN_LEFT, row_center(index), text, INK, valign="middle"))
    for index, line in enumerate(footer):
        parts.append(Text(MARGIN_LEFT, plot_bottom + FOOTER_GAP + index * font.LINE, line, MUTED))
    return RankingChart(
        title=TITLE,
        subtitle=subtitle,
        footer=footer,
        days=axis,
        day_width=day_width,
        x_left=x_left,
        x_right=x_right,
        rows_top=rows_top,
        half_height=float(HALF_HEIGHT),
        anchor_index=anchor_index,
        today_index=today_index,
        forecast_index=forecast_index,
        rows=rows,
        primitives=tuple(parts),
        width=width,
        height=height,
    )


def _series(
    report: Report, items: Sequence[LocationReport], axis: Sequence[date]
) -> dict[str, _Carried]:
    """Величины всех локаций отчёта по столбцам оси (Q19).

    Локация без суток с данными остаётся в таблице — её видно, — но клетки у неё
    пустые: подставлять нечего (P7). Ключ — ``location_id``: картинка и отчёт
    обязаны называть локации одинаково (FR-02).
    """
    values = {item.location_id: _carry(item, axis) for item in items}
    blanks = _Carried.empty(len(axis))
    for item in report.locations:
        values.setdefault(item.location_id, blanks)
    return values


def _subtitle_lines(
    report: Report,
    days: Sequence[date],
    axis: Sequence[date],
    anchor: date,
    zone_name: str | None,
    width: int,
    *,
    locations: int,
) -> tuple[str, ...]:
    """Строки под заголовком: окно, модель, момент расчёта и состав строк (FR-32).

    Картинку отчуждают от отчёта: по ней должно быть видно, за какое окно и по
    какой модели посчитаны места. Число столбцов называется отдельно, если ось
    прорежена: иначе читатель решил бы, что суток было меньше. Дата в строке о
    местах — это дата столбца, по которому расставлены строки: у прогона за
    прошлое это не «сегодня», и подписывать чужую дату нельзя (P7).

    Состав строк назван числом локаций, а не «в рейтинге / исключено» (ICE-85):
    исключение FR-25 относится к целевому моменту, а столбцы картинки — ко всему
    окну, и в остальные сутки место у локации есть. Сколько строк нарисовано,
    столько и названо: деления, которого на картинке нет, в подписи быть не может
    (P7).
    """
    window = f"ОКНО: {days[0]:%d.%m.%Y}…{days[-1]:%d.%m.%Y} · СУТОК: {len(days)}"
    if len(axis) != len(days):
        window += f" · ПОКАЗАНО СТОЛБЦОВ: {len(axis)}"
    model = report.model or "НЕ УКАЗАНА"
    lines = [
        window,
        f"МОДЕЛЬ: {model} · РАСЧЁТ: {moment_pair(report.generated_at, zone_name)}",
        f"МЕСТА СТРОК — НА {anchor:%d.%m.%Y}: ЛОКАЦИЙ {locations}"
    ]
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line, width - 2 * MARGIN_LEFT))
    return tuple(wrapped)


def _footer_lines(
    report: Report, *, shown: int, total: int, forecast: bool, width: int
) -> tuple[str, ...]:
    """Подвал: что значит клетка и ломаная, источники и оговорка (FR-37, FR-38).

    Оговорка обязана быть на картинке: её пересылают отдельно от отчёта, а без неё
    перенесённое число читалось бы как замер этих суток, а расчёт — как измерение
    безымянного источника. Источники идут сводкой отчёта (ICE-91): одна подпись на
    источник с точками данных всех его локаций — у картинки места стоят сразу все
    водоёмы, и лицензия, повторённая у каждого, заняла бы подвал целиком.
    """
    marks = "ЛОМАНАЯ — МЕСТО ЛОКАЦИИ ПО СУТКАМ; ПУНКТИР — СУТКИ СОСТАВЛЕНИЯ ПРОГНОЗА"
    if forecast:
        marks += "; ПОДСВЕТКА — ПРОГНОЗНАЯ ЧАСТЬ ОКНА"
    lines = [
        "КЛЕТКА: СВЕРХУ — СНЕГ, СМ; СНИЗУ — ЛЁД, СМ; СЕРОЕ ЧИСЛО — ДАННЫХ ЗА СУТКИ НЕТ,"
        " ВЕЛИЧИНА ПЕРЕНЕСЕНА С ПРЕДЫДУЩИХ СУТОК (Q19)",
        marks,
    ]
    if shown < total:
        lines.append(
            f"ОКНО ДЛИННЕЕ {MAX_DAYS} СУТОК: ПОКАЗАНО {shown} СТОЛБЦОВ ИЗ {total} — НЕ ПОДРЯД;"
            " ПОЛНЫЙ РЯД СУТОК ЕСТЬ В ОТЧЁТЕ"
        )
    sources = "; ".join(report.source_summary)
    if not sources:
        sources = "; ".join(item.meta.point for item in report.locations if item.meta.point)
    if sources:
        lines.append(f"ИСТОЧНИК: {sources}")
    lines.append(CHART_NOTE)
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line, width - 2 * MARGIN_LEFT))
    return tuple(wrapped)


def _axis_days(items: Sequence[LocationReport]) -> tuple[date, ...]:
    """Сутки оси: непрерывный календарный ряд от первых суток окна до последних.

    Сутки берутся не из одной локации, а по всем: у локаций окна ряд может
    начаться (и кончиться) в разные дни, а столбцы — общие, иначе ломаные мест
    стояли бы в разных клетках. Каждая локация называет свои сутки сама
    (:meth:`~icewizard.report.model.LocationReport.axis_days`) — это всё её окно
    отчёта, включая сутки без данных (ICE-94), поэтому у водоёмов одного прогона
    столбцы совпадают, а не сдвигаются вместе с началом ряда. Пропущенные сутки
    остаются на оси: без них время сжималось бы, и перенос величины было бы
    некуда поставить (Q19).
    """
    first = min(item.axis_days()[0] for item in items)
    last = max(item.axis_days()[-1] for item in items)
    return tuple(first + timedelta(days=offset) for offset in range((last - first).days + 1))


def _axis(days: Sequence[date], today: date) -> tuple[date, ...]:
    """Столбцы оси: все сутки, а на длинном окне — прореженные (FR-27).

    Весь сезон в картинке-таблице не читается: столбцы пришлось бы сжать ниже
    числа. Поэтому длинное окно показывает сутки не подряд — ``max_days`` штук с
    ровным шагом, а сегодняшние сутки в наборе всегда; что ряд полный, сказано в
    подвале картинки, а полные сутки есть в отчёте.
    """
    if len(days) <= MAX_DAYS:
        return tuple(days)
    return tuple(days[index] for index in day_columns(days, today, max_columns=MAX_DAYS))


def _anchor_index(axis: Sequence[date], today: date) -> int:
    """Столбец-якорь порядка строк: сутки составления прогноза (решение Q19).

    Обычно якорь — сутки «сегодня» в поясе локаций: они в окне прогона. Прогон
    ``history`` считает прошлое, и сегодняшних суток в оси нет: тогда якорь —
    ближайшие сутки оси (у прошлого окна — последние). Так строки всегда стоят по
    настоящему столбцу таблицы, а не по её краю наугад, и порядок остаётся
    детерминированным (NFR-8). Дату якоря называет подзаголовок картинки.
    """
    if today < axis[0]:
        return 0
    if today > axis[-1]:
        return len(axis) - 1
    return axis.index(today)


def _day_width(count: int) -> float:
    """Ширина столбца суток: удобная, но не уже читаемой и не шире файла.

    Столбцы оси суток не сжимаются ниже читаемого (``PLOT_WIDTH_MIN``) даже на
    коротком окне: в клетке два числа и дата в шапке.
    """
    if count <= 0:
        raise ValueError(f"суток должно быть хотя бы одно, получено {count}")
    return max(PLOT_WIDTH_MIN / count, min(DAY_WIDTH, PLOT_WIDTH_MAX / count))


def _day_text(day: date) -> str:
    """Подпись суток в шапке: ``17.11`` — так даты читаются по-русски (NFR-9)."""
    return f"{day.day:02d}.{day.month:02d}"


def _fit(text: str, width: float) -> str:
    """Обрезать подпись строки по ширине колонки: имя не залезает на таблицу.

    Обрезанное имя кончается многоточием: по нему видно, что имя длиннее, а не
    что оно такое и есть (P7). Место в начале подписи цело: оно и главное.
    """
    if font.text_width(text) <= width:
        return text
    limit = max(1, int((width + 1) // font.ADVANCE) - 1)
    return f"{text[:limit]}…"


def _wrap(text: str, width_px: float) -> tuple[str, ...]:
    """Разбить текст на строки по словам: подпись не уезжает за край листа.

    Слово длиннее строки остаётся как есть: разрезать его посередине хуже, чем
    показать целиком — читатель поймёт, а обрывок названия источника нет.
    """
    limit = max(8, int(width_px // font.ADVANCE))
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
    if current:
        lines.append(current)
    return tuple(lines) if lines else ("",)


def _place_points(
    places: Sequence[int | None],
    day_width: float,
    x_left: float,
    rows_top: float,
    cell_height: float,
) -> tuple[Point, ...]:
    """Вершины ломаной места: центр клетки на строке самого места (Q19).

    Строки стоят по месту «сегодня», поэтому строка ``place`` — та же клетка, где
    локация стоит в сегодняшнем столбце, и ломаная начинается в своей строке. В
    остальные сутки вершина стоит на строке того места, которое локация занимала
    в тот день: так ломаная и читается как «кто с кем поменялся местами».

    Суток без места (данных не было вовсе) вершины не имеют:
    ломаная начинается там, где место появилось, и обрывается там, где пропало.
    Центр клетки выбран потому, что числа стоят в половинах: линия проходит между
    ними и ни одного числа не перечёркивает.
    """
    points: list[Point] = []
    for index, place in enumerate(places):
        if place is None:
            continue
        points.append(
            (x_left + index * day_width + day_width / 2, rows_top + (place - 0.5) * cell_height)
        )
    return tuple(points)


def _forecast_index(
    axis: Sequence[date], items: Sequence[LocationReport], zone_name: str | None
) -> int | None:
    """Столбец первых прогнозных суток: от него подсвечена прогнозная часть (FR-10).

    Стык — момент, а не сутки, но столбцы — сутки: подсветка идёт с суток первого
    часа прогноза. Пояса у локаций разные — сутки прогноза не совпадают, и одна
    подсветка на всех соврала бы: тогда подсветки нет (P7).
    """
    if zone_name is None:
        return None
    zone = local_zone(zone_name)
    indexes: set[int] = set()
    for item in items:
        moment = item.forecast_from
        if moment is None:
            continue
        day = moment.astimezone(zone).date()
        if day in axis:
            indexes.add(axis.index(day))
    if len(indexes) != 1:
        return None
    return indexes.pop()
