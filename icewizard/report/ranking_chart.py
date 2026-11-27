"""Картинка мест: места по суткам и ломаная локации поверх клеток (ICE-79, Q19).

Картинка отвечает на вопрос, которого нет в тексте отчёта: как локации меняются
местами со временем. Столбцы — сутки окна отчёта с датами в шапке, строки —
места этих суток, а в клетке стоят две величины друг над другом: снег в верхней
половине, лёд в нижней — в природе снег лежит на льду (решения Q19, ICE-81), — и
каждое число отцентровано в своей половине.

Строка — место, а не локация: в клетке строки стоят величины той локации, которая
заняла это место в эти сутки, и место считается по величинам этих же суток
(FR-26, ICE-99). Поэтому каждый столбец читается сверху вниз как рейтинг своих
суток, а одна и та же локация со временем переезжает из строки в строку. Строки
стоят по местам первой колонки таблицы, и подписи строк — это её рейтинг: имена
без номеров, сверху вниз по местам (ICE-100). Тем же приёмом назван и конец окна:
справа стоит список имён в порядке мест последней колонки. Оба списка стоят у
таблицы и выровнены на неё: левый — по правому краю, правый — по левому, так что
имена читаются как продолжение таблицы, а не как поля листа. Два списка и говорят,
с чего окно началось и чем кончилось, а кто где был между ними — ломаная.

Клетка залита по пригодности своих суток для катания (ICE-104): голубая — кататься
можно, розовая — нельзя, а пригодность считается по порогам той локации, чьи числа
в клетке стоят, и по тем же признакам, что отсекают локацию из рейтинга (FR-25): лёд
не тоньше ``min_ice_m`` и снег не глубже ``snow_max_m``. Цвет клетки отвечает только
за пригодность, поэтому прогнозная часть окна отдельно не подсвечена (решение
владельца, 2026-11-27): о прогнозе говорит один пунктир — сутки составления прогноза
(`RankingChart.today_index`), и он идёт вдвое толще сетки, чтобы дата расчёта была
видна на печати (FR-30).

Выходные видны по всей таблице (ICE-105): клетки субботы и воскресенья залиты тем же
тоном пригодности, но ступенью глубже — так же, как столбцы выходных читаются на
графике водоёма. Ступень взята вместо второго цвета: тон клетки отвечает за один
вопрос — можно ли кататься, — и второй смысл того же тона читался бы как третье
состояние, а день недели читают по глубине того же ответа. Решётка таблицы — свои
линии (:data:`~icewizard.report.chart.TABLE_GRID`): они темнее сетки графика, потому
что лежат на заливке клетки, а не на бумаге, а рамка таблицы — та же линия клетки,
только крайняя: дорожек и осей у таблицы нет.

Поверх клеток идёт ломаная места: её вершины стоят в центрах клеток, а линия
связывает позиции одной и той же локации в разные дни (решение Q19). Вершина
встаёт на строку её места в эти сутки — то есть на ту же строку, где стоят её
числа: ломаная и клетки говорят об одном и том же. Ломаная есть у каждой строки, и
цвет у каждой свой (:mod:`icewizard.report.palette`): строк столько, сколько
локаций отчёта, и одна общая линия не сказала бы, чья она. «В рейтинге / вне
рейтинга» картинка не различает (ICE-85): рейтинг FR-25 относится к целевому
моменту, а столбцы — ко всему окну прогноза, и в сутки, которых фильтр не касался,
место у локации есть. У кого места нет вовсе (данных не было), у того и клеток нет
в таблице, а в подписи слева стоит прочерк.

Сутки без данных ломаной не рвут и клетку не оставляют пустой: величина считается
сохранённой с предыдущего дня (решение Q19). Это не нули вместо пропусков (P7), а
уговор картинки: перенос применён и к величинам, и к месту, и о нём сказано
подвалом картинки.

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

from ..ranking import RankingThresholds, local_zone
from . import font
from .chart import (
    INK,
    MUTED,
    SEAM,
    SUITABLE_CELL,
    TABLE_GRID,
    UNSUITABLE_CELL,
    WEEKEND_SUITABLE_CELL,
    WEEKEND_UNSUITABLE_CELL,
)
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
#: Поля картинки: слева воздух и колонка подписей, справа — список имён и воздух,
#: снизу — подвал.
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
    """Строка таблицы: место по суткам, величины локации в клетках и цвет ломаной.

    ``place`` — место в каждые сутки оси (``None`` — данных нет ни своих, ни
    перенесённых); ``ice_m``/``snow_m`` — величины клеток в метрах (P1: внутри
    СИ, сантиметры появляются только в тексте), и стоят они в клетке того места,
    которое локация заняла в эти сутки (:meth:`cell_row`); ``carried`` — величина
    взята с предыдущего дня, а не из этих суток (решение Q19). ``color`` — цвет
    ломаной этой строки: он роздан по номеру строки сверху вниз
    (:func:`icewizard.report.palette.line_color`), поэтому у каждой локации свой и
    один и тот же в каждом прогоне (ICE-85). ``thresholds`` — пороги самой локации
    (ICE-34): по ним видно, пригодны ли её сутки для катания
    (:meth:`is_suitable`), и потому заливка клетки бывает у каждой строки своя.
    """

    location_id: str
    name: str
    place: tuple[int | None, ...]
    ice_m: tuple[float | None, ...]
    snow_m: tuple[float | None, ...]
    carried: tuple[bool, ...]
    color: Color
    thresholds: RankingThresholds

    def cell_row(self, index: int) -> int | None:
        """Строка клетки этих суток (счёт с нуля): строка места локации; ``None`` — места нет.

        Строка таблицы — место, а не локация: числа стоят в клетке того места,
        которое локация заняла в эти сутки (FR-26, ICE-99). Поэтому клетка
        переезжает вместе с ломаной, и числа читаются на своей линии; в сутки без
        места (данных не было) клетки нет вовсе — рисовать нечего (P7).
        """
        place = self.place[index]
        return None if place is None else place - 1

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

    def is_suitable(self, index: int) -> bool:
        """Пригодны ли эти сутки для катания — по ним залита клетка (ICE-104).

        Пригодность — то же правило, которым FR-25 отсекает локацию из рейтинга,
        но применённое к величинам одних суток и к порогам своей локации: лёд не
        тоньше ``min_ice_m``, а снег на нём не глубже ``snow_max_m``. Снег здесь
        не украшение: снег глубже отсечки — сама причина, по которой катание в
        эти сутки не считается (FR-23), и клетка умолчать о нём не может, — а
        заливка и есть ответ клетки на вопрос «можно ли кататься в эти сутки».
        Прочие признаки FR-25 за сутки не считаются: таяние и покрытие ряда
        относятся к прогону и к целевому моменту, а не к величинам клетки, и
        подставлять их было бы выдумкой (P7).

        Величин этих суток нет — судить не о чем: ``ValueError``, а не
        пригодность по умолчанию (P7). Спрашивают про клетку, а клетки без данных
        не бывает: такие сутки вызывающий уже отсеял (:meth:`cell_row`).
        """
        ice = self.ice_m[index]
        snow = self.snow_m[index]
        if ice is None or snow is None:
            raise ValueError(
                f"величин суток {index} локации {self.location_id} нет: судить не о чем"
            )
        if ice <= 0.0:
            return False  # льда нет — кататься не по чему: FR-25 называет это отдельно
        return ice >= self.thresholds.min_ice_m and snow <= self.thresholds.snow_max_m

    def label(self, start_index: int) -> str:
        """Левая подпись строки: имя локации, стоящей на её месте в первой колонке (ICE-100).

        Номера перед именем нет: строки расставлены по местам первой колонки
        таблицы, поэтому место в списке и есть место этих суток, и повторять его
        числом незачем. Имя — того же столбца: у остальных суток место занимает
        кто-то другой, и назвать строку одним именем на все столбцы нельзя (Q19) —
        чьи числа стоят в клетке, говорит её ломаная. ``—`` стоит там, где в этой
        колонке места нет вовсе (данных за неё не было): места у локации в эти
        сутки нет, и подставлять чужое нельзя (P7) — а строку всё равно видно.
        """
        place = self.place[start_index]
        return self.name if place is not None else f"— {self.name}"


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

    Места и есть рейтинг этих суток: клетка строки места — клетка той локации,
    которая это место заняла, поэтому толщина льда в столбце не растёт сверху вниз
    (FR-26, ICE-99), а клетки столбца показывают ровно те величины, по которым
    места и посчитаны.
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
    start_index: int,
) -> tuple[RankingRow, ...]:
    """Строки картинки: по месту в первой колонке, все локации отчёта (Q19, ICE-85, ICE-100).

    Порядок строк — по месту в первой колонке таблицы (ICE-100), а не по месту
    отчёта: подписи слева — это её рейтинг, поэтому место в списке совпадает с
    местом этих суток, а ломаная начинается в своей строке. Рейтинг целевого
    момента порядок не задаёт: картинка показывает всё окно, и локация, отсечённая
    фильтром FR-25 на целевой момент, в остальные сутки стоит наравне со всеми.
    Локация без места в первой колонке (данных за неё не было) идёт в конец и стоит
    в порядке отчёта, как в таблице 1.10, а подпись её начинается прочерком.

    Строка — место: в клетке стоят величины локации за те сутки, когда она это
    место занимала, поэтому одна и та же строка в разных столбцах принадлежит
    разным локациям (FR-26, ICE-99). Кто в строке — говорит ломаная: её цвет
    отличает одну локацию от другой.

    Цвет роздан по номеру строки сверху вниз: первая строка берёт первый цвет
    палитры, вторая — второй (:func:`icewizard.report.palette.line_color`). Отсюда
    «то же место в списке — тот же цвет»: цвет не зависит ни от имён локаций, ни от
    того, сколько строк стало (ICE-85).

    Вместе с величинами строка берёт пороги своей локации
    (:attr:`RankingRow.thresholds`): заливку клетки вёрстка не считает по общим
    порогам прогона — у каждой локации свои, и пригодность суток читается по ним
    (ICE-104).
    """
    blanks = _Carried.empty(len(axis))

    def start_place(item: LocationReport) -> tuple[bool, int]:
        """Ключ порядка строк: место в первой колонке; без места — в конец, порядок отчёта."""
        place = places.get(item.location_id, (None,) * len(axis))[start_index]
        return (place is None, place or 0)

    rows: list[RankingRow] = []
    for index, item in enumerate(sorted(report.locations, key=start_place)):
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
                thresholds=item.thresholds,
            )
        )
    return tuple(rows)


# --- Готовая сцена -------------------------------------------------------------


@dataclass(frozen=True)
class RankingChart:
    """Готовая сцена картинки мест: что рисовать (пиксели считает :mod:`raster`).

    ``days`` — сутки оси по возрастанию, каждым суткам отведён свой столбец
    шириной :attr:`day_width`; ``rows`` — строки сверху вниз в том же порядке, что
    видит читатель (ICE-100: по месту в первой колонке, у каждой строки свой цвет).
    Строка — место этих суток, поэтому столбец и читается как рейтинг своих суток
    (FR-26): числа в нём стоят в клетках тех локаций, которые эти места заняли, и
    строка клетки локации по суткам — :meth:`RankingRow.cell_row`.
    ``start_index`` — колонка, по которой расставлены строки и назван список слева,
    а ``end_index`` — колонка списка справа (ICE-100): обе даты называет
    подзаголовок, и по двум спискам видно, с чего окно началось и чем кончилось;
    ``right_labels`` — имена правого списка сверху вниз, по местам ``end_index``
    (длинные обрезаны по той же мере, что подписи слева). Левый список выровнен по
    правому краю (:attr:`left_labels_x`), правый — по левому
    (:attr:`right_labels_x`): оба прижаты к таблице и смотрят на неё (ICE-100).
    ``today_index`` — сутки составления прогноза, когда они в оси: по ним помечены
    сегодняшние сутки шапки; ``None`` — сегодняшних суток в окне нет (``history``),
    и придумывать их нельзя (P7). Прогнозная часть окна отдельно не подсвечена
    (решение владельца, ICE-104): о прогнозе говорит один пунктир суток расчёта, а
    цвет клетки отвечает только за пригодность суток — в субботу и воскресенье тот же
    тон ступенью глубже (ICE-105, :func:`_cell_fill`).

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
    start_index: int
    end_index: int
    today_index: int | None
    rows: tuple[RankingRow, ...]
    right_labels: tuple[str, ...]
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
        """Середина половины клетки: ``0`` — верхняя (снег), ``1`` — нижняя (лёд).

        Строка числа — строка места локации в эти сутки
        (:meth:`RankingRow.cell_row`): числа стоят там, где проходит её ломаная.
        """
        if half not in (0, 1):
            raise ValueError(f"половин в клетке две, получено {half}")
        return self.row_center(row_index) + (half - 0.5) * self.half_height

    def place_center(self, place: int) -> float:
        """Середина строки места: ``1`` — верхняя строка, место рейтинга (Q19).

        Место считается по каждым суткам отдельно, поэтому в столбце суток строка
        места — она же строка клетки той локации, которая заняла это место в эти
        сутки: место и клетка — одно место таблицы (FR-26, ICE-99).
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
    def left_labels_x(self) -> float:
        """Правый край левого списка: к нему прижат список имён слева (ICE-100).

        Имена слева выровнены по правому краю, поэтому столбик имён растёт влево:
        таблица от списка не сдвигается, а самое длинное имя отделяет от неё
        ровно :data:`LABEL_GAP` — по нему и посчитана ширина колонки подписей.
        """
        return self.x_left - LABEL_GAP

    @property
    def right_labels_x(self) -> float:
        """Левый край правого списка: от него имена справа уходят к полю листа (ICE-100).

        Имена справа выровнены по левому краю: список прижат к таблице тем же
        :data:`LABEL_GAP`, что и слева, а кончается у правого поля листа — самое
        длинное имя доходит до него, и лист шире его не делается.
        """
        return self.x_right + LABEL_GAP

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

    Строки идут сверху вниз по местам первой колонки, столбцы — сутки оси: так
    ломаная места читается как «кто где был», а не как порядок конфига, и список
    имён слева совпадает с местами первого столбца (ICE-100). Клетка — место этих
    суток, поэтому в каждом столбце стоят величины тех локаций, которые эти места
    заняли: толщина льда сверху вниз не растёт, а числа едут по таблице вместе с
    ломаной своей локации (FR-26, ICE-99). Конец окна назван тем же приёмом с
    другой стороны: список имён справа — рейтинг последней колонки (ICE-100).

    Клетка залита по пригодности своих суток (:meth:`RankingRow.is_suitable`):
    голубая — можно кататься, розовая — нельзя (ICE-104), а в субботу и воскресенье
    тот же тон глубже (:func:`_cell_fill`, ICE-105). Пригодность считается по порогам
    той локации, чьи числа стоят в клетке, а день недели берётся у самих суток этого
    столбца. Заливка лежит под решёткой, ломаной и числами: тон виден, а нарисованное
    на нём читается.
    """
    items = tuple(item for item in report.locations if item.daily)
    if not items:
        return None
    zone_name = report.common_timezone()
    days = _axis_days(items)
    today = report.generated_at.astimezone(local_zone(zone_name or "UTC")).date()
    axis = _axis(days, today)
    today_index = axis.index(today) if today in axis else None
    values = _series(report, items, axis)
    places = _places(axis, values, [item.location_id for item in report.locations])
    start_index = _label_index(places, len(axis))
    end_index = _label_index(places, len(axis), last=True)
    rows = _rows(report, axis, values, places, start_index)
    # Список справа обрезается по той же мере, что подписи слева: длинное имя не
    # растягивает лист, а многоточие говорит, что имя длиннее (P7).
    right_labels = tuple(_fit(text, LABEL_WIDTH_MAX) for text in _column_labels(rows, end_index))
    day_width = _day_width(len(axis))
    labels = tuple(_fit(row.label(start_index), LABEL_WIDTH_MAX) for row in rows)
    label_width = max((font.text_width(text) for text in labels), default=float(MARGIN_LEFT))
    x_left = MARGIN_LEFT + label_width + LABEL_GAP
    x_right = x_left + day_width * len(axis)
    right_width = max((font.text_width(text) for text in right_labels), default=0.0)
    right_gap = LABEL_GAP if right_labels else 0.0
    width = int(round(x_right + right_gap + right_width + MARGIN_RIGHT))
    subtitle = _subtitle_lines(
        report,
        days,
        axis,
        zone_name,
        width,
        start=axis[start_index],
        end=axis[end_index],
        locations=len(rows),
    )
    footer = _footer_lines(
        report,
        shown=len(axis),
        total=len(days),
        missing=any(row.place[start_index] is None for row in rows),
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

    def place_center(place: int) -> float:
        """Середина строки места: та же строка, что у клетки этих суток (ICE-99)."""
        return rows_top + (place - 0.5) * CELL_HEIGHT

    # Списки стоят по сторонам таблицы и смотрят на неё: левый прижат правым краем,
    # правый — левым, поэтому у обоих общий край — таблица, а не поля листа (ICE-100).
    left_x = x_left - LABEL_GAP
    right_x = x_right + LABEL_GAP

    parts: list[Primitive] = [Text(MARGIN_LEFT, TITLE_Y, TITLE, INK, size=2)]
    parts.extend(
        Text(MARGIN_LEFT, SUBTITLE_Y + index * font.LINE, line, MUTED)
        for index, line in enumerate(subtitle)
    )
    # Клетка залита по пригодности своих суток (ICE-104): голубая — кататься можно,
    # розовая — нельзя; в выходные тот же тон глубже (ICE-105), и по глубине читают субботу
    # с воскресеньем. Заливка идёт первой — под решёткой, ломаной и числами: тон задаёт
    # фон, а нарисованное на нём остаётся на виду. Прогнозная часть окна отдельно не
    # подсвечена (решение владельца): о прогнозе говорит пунктир суток расчёта, а цвет
    # клетки отвечает только за пригодность этих суток.
    for row in rows:
        for index in range(len(axis)):
            row_index = row.cell_row(index)
            if row_index is None:
                continue  # места нет — данных не было: клетки тоже нет (P7)
            fill = _cell_fill(row.is_suitable(index), axis[index])
            parts.append(
                Rect(
                    x_left + index * day_width,
                    rows_top + row_index * CELL_HEIGHT,
                    x_left + (index + 1) * day_width,
                    rows_top + (row_index + 1) * CELL_HEIGHT,
                    fill,
                )
            )
    # Решётка таблицы — одной краской, и клетки, и рамка (ICE-105): линия лежит на заливке,
    # а не на бумаге, поэтому её читают границей клетки, а дорожек и осей у таблицы нет —
    # крайняя линия клетки и есть рамка. Вертикали идут через шапку: столбец суток один на
    # дату и на числа, а горизонталь над шапкой — верх таблицы.
    for index in range(len(axis) + 1):
        x = x_left + index * day_width
        parts.append(Line(x, header_top, x, plot_bottom, TABLE_GRID))
    parts.append(Line(x_left, header_top, x_right, header_top, TABLE_GRID))
    for index in range(len(rows) + 1):
        y = rows_top + index * CELL_HEIGHT  # низ шапки и низ каждой строки
        parts.append(Line(x_left, y, x_right, y, TABLE_GRID))
    if today_index is not None:
        today_x = x_left + today_index * day_width
        # Пунктир суток расчёта идёт вдвое толще линий сетки: по нему окно делится
        # на архив и прогноз, и на печати дата составления обязана быть видна (FR-30).
        parts.append(Line(today_x, header_top, today_x, plot_bottom, SEAM, width=2, dash=5))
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
    for row in rows:
        for index in range(len(axis)):
            # Числа стоят в клетке своего места этих суток (FR-26, ICE-99): место
            # меняется от суток к суткам, и клетка едет вместе с ломаной локации.
            row_index = row.cell_row(index)
            if row_index is None:
                continue  # места нет — данных не было: клетки тоже нет (P7)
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
        # Левый список выровнен по правому краю: имена прижаты к таблице и растут
        # влево, до поля листа, — по списку видно рейтинг первой колонки (ICE-100).
        parts.append(Text(left_x, row_center(index), text, INK, align="right", valign="middle"))
    for place, text in enumerate(right_labels, start=1):
        # Имя справа стоит в строке своего места: список читается сверху вниз как
        # рейтинг последней колонки (ICE-100), а выровнен он по левому краю — к
        # таблице, — и от неё уходит вправо, к полю листа.
        parts.append(Text(right_x, place_center(place), text, INK, valign="middle"))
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
        start_index=start_index,
        end_index=end_index,
        today_index=today_index,
        rows=rows,
        right_labels=right_labels,
        primitives=tuple(parts),
        width=width,
        height=height,
    )


def _cell_fill(suitable: bool, day: date) -> Color:
    """Тон заливки клетки: пригодность её суток и день недели (ICE-104, ICE-105).

    Пригодность — ответ клетки на вопрос «можно ли кататься»
    (:meth:`RankingRow.is_suitable`), и третьего цвета для дня недели у картинки нет:
    выходной взят ступенью того же тона, потому что за тон клетки отвечает один вопрос, а
    ступень читается глубиной того же ответа. Ступень — та, которою выходные читаются на
    графике водоёма (:data:`~icewizard.report.chart.WEEKEND_BAND` в архиве и
    :data:`~icewizard.report.chart.WEEKEND_FORECAST_BAND` в прогнозной части): субботу и
    воскресенье читают по столбцу, а не по подписи даты, — подписи ``ДД.ММ`` стоят в
    каждой шапке, и без ступени два дня недели из семи по таблице не найти.
    """
    weekend = day.weekday() >= 5  # суббота и воскресенье
    if suitable:
        return WEEKEND_SUITABLE_CELL if weekend else SUITABLE_CELL
    return WEEKEND_UNSUITABLE_CELL if weekend else UNSUITABLE_CELL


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
    zone_name: str | None,
    width: int,
    *,
    start: date,
    end: date,
    locations: int,
) -> tuple[str, ...]:
    """Строки под заголовком: окно, модель и что называют списки имён (FR-32).

    Картинку отчуждают от отчёта: по ней должно быть видно, за какое окно и по
    какой модели посчитаны места. Число столбцов называется отдельно, если ось
    прорежена: иначе читатель решил бы, что суток было меньше. Даты в строке о
    списках — это даты столбцов, по которым они составлены: первой колонки, по
    которой расставлены строки, и последней, чей рейтинг стоит справа. У прогона за
    прошлое это не «сегодня», и подписывать чужую дату нельзя (P7). Колонка одна —
    списки совпадают, и стороны в подписи не называются: две даты читались бы как
    два разных списка.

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
    lists = (
        f"МЕСТА НА {start:%d.%m.%Y}"
        if start == end
        else f"СЛЕВА — МЕСТА НА {start:%d.%m.%Y}, СПРАВА — НА {end:%d.%m.%Y}"
    )
    lines = [
        window,
        f"МОДЕЛЬ: {model} · РАСЧЁТ: {moment_pair(report.generated_at, zone_name)}",
        f"{lists}: ЛОКАЦИЙ {locations}",
    ]
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line, width - 2 * MARGIN_LEFT))
    return tuple(wrapped)


def _footer_lines(
    report: Report, *, shown: int, total: int, missing: bool, width: int
) -> tuple[str, ...]:
    """Подвал: что значит строка, клетка и ломаная, источники и оговорка (FR-37, FR-38).

    Оговорка обязана быть на картинке: её пересылают отдельно от отчёта, а без неё
    перенесённое число читалось бы как замер этих суток, а расчёт — как измерение
    безымянного источника. Строка названа местом этих суток (ICE-99): подписи
    называют места крайних колонок, а не строку, и без этой строки числа строки
    читались бы как числа её имени — а в клетке стоит та локация, которая это место
    и заняла. Прочерк объясняется только тогда, когда он на картинке есть: молчать о
    нарисованном нельзя (P7), а объяснять знак, которого нет, — тем более.
    Заливка клетки названа по своему правилу (ICE-104): цвет клетки читают как
    пригодность суток, и без расшифровки он говорил бы «голубое / розовое» вместо
    «можно / нельзя» — а по одному тону правила не угадать. Ступень выходного названа там
    же (ICE-105): глубина того же тона — третий видимый ответ клетки, и без слова её
    читали бы как «почти нельзя» вместо субботы с воскресеньем. Про подсветку прогноза
    подвал молчит: её на картинке больше нет (решение владельца), а о прогнозе
    говорит пунктир, о котором сказано рядом.
    Источники идут сводкой отчёта (ICE-91): одна подпись на источник с точками
    данных всех его локаций — у картинки места стоят сразу все водоёмы, и лицензия,
    повторённая у каждого, заняла бы подвал целиком.
    """
    marks = (
        "ЛОМАНАЯ — МЕСТО ЛОКАЦИИ ПО СУТКАМ; ПУНКТИР — СУТКИ СОСТАВЛЕНИЯ ПРОГНОЗА;"
        " ЗАЛИВКА КЛЕТКИ — ПРИГОДНОСТЬ ЭТИХ СУТОК: ГОЛУБАЯ — ЛЁД НЕ ТОНЬШЕ ПОРОГА"
        " ЛОКАЦИИ И СНЕГ НЕ ГЛУБЖЕ ЕЁ ОТСЕЧКИ, РОЗОВАЯ — ИНАЧЕ; В СУББОТУ И ВОСКРЕСЕНЬЕ"
        " ТОТ ЖЕ ТОН ГЛУБЖЕ — ПО ГЛУБИНЕ ЧИТАЮТ СТОЛБЕЦ ВЫХОДНОГО"
    )
    lines = [
        "СТРОКА — МЕСТО ЭТИХ СУТОК: В КЛЕТКЕ ВЕЛИЧИНЫ ЛОКАЦИИ, ЗАНЯВШЕЙ ЭТО МЕСТО;"
        " ИМЕНА СЛЕВА И СПРАВА — РЕЙТИНГИ ПЕРВОЙ И ПОСЛЕДНЕЙ КОЛОНОК (Q19)",
        "КЛЕТКА: СВЕРХУ — СНЕГ, СМ; СНИЗУ — ЛЁД, СМ; СЕРОЕ ЧИСЛО — ДАННЫХ ЗА СУТКИ НЕТ,"
        " ВЕЛИЧИНА ПЕРЕНЕСЕНА С ПРЕДЫДУЩИХ СУТОК (Q19)",
        marks,
    ]
    if missing:
        lines.insert(1, "ПРОЧЕРК ПЕРЕД ИМЕНЕМ — МЕСТА В ПЕРВОЙ КОЛОНКЕ НЕТ: ДАННЫХ НЕ БЫЛО")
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


def _label_index(
    places: Mapping[str, tuple[int | None, ...]], count: int, *, last: bool = False
) -> int:
    """Столбец, по местам которого назван список имён: крайний из тех, где места есть (ICE-100).

    Слева стоит рейтинг первой колонки таблицы, справа — последней: по двум спискам
    видно, с чего окно началось и чем кончилось (ICE-100). Колонка без мест ничего
    не называет — сравнивать было нечего (P7), — поэтому берётся крайняя колонка, в
    которой место есть хоть у кого-то: у суток, где данных не было ни у одной
    локации, списка нет, и подпись не обещает рейтинга, которого не посчитать.
    Мест нет ни в одной колонке (данных не было вовсе) — остаётся край окна, и
    списки идут в порядке отчёта: детерминированный порядок важнее красоты (NFR-8).
    """
    if count <= 0:  # суток нет — картинки тоже нет: сборка сцены сюда не доходит
        return 0
    order = range(count - 1, -1, -1) if last else range(count)
    for index in order:
        if any(place[index] is not None for place in places.values()):
            return index
    return count - 1 if last else 0


def _column_labels(rows: Sequence[RankingRow], index: int) -> tuple[str, ...]:
    """Список имён справа: рейтинг столбца ``index`` сверху вниз (ICE-100).

    Имя стоит в строке своего места, поэтому список читается как рейтинг этих суток:
    первое имя — место 1. Локация без места в этой колонке в список не попадает:
    места у неё там нет, и номер придумывать нечего (P7).
    """
    ordered = sorted((row.place[index], row.name) for row in rows if row.place[index] is not None)
    return tuple(name for _, name in ordered)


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

    Строка ``place`` — та же клетка, в которой стоят числа локации в эти сутки
    (:meth:`RankingRow.cell_row`), поэтому ломаная проходит по своим числам. В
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
