"""Слой примитивов и растеризация: холст, штрихи, площади, текст (NFR-2).

Между вёрсткой (:mod:`icewizard.report.chart`) и записью файла
(:mod:`icewizard.report.png`) стоит этот модуль: вёрстка говорит, *что* нарисовать
— :class:`Rect`, :class:`Line`, :class:`Polygon`, :class:`Band`, :class:`Text`, —
а он решает, *как* это ложится в пиксели. Разделение не формальность: тот же
набор примитивов понадобится векторному выводу (ICE-74), а пиксельный холст
останется тем же.

Рисование сознательно без сглаживания: картинка отчёта — это линии, заливки и
штриховой текст, у которых лишний градиент только мешает читать числа, зато
сглаживание на Python дорого (NFR-3) и делает результат зависимым от округлений.
Пиксельные координаты считаются по центрам точек, поэтому заливка многоугольника
и линии ложатся согласованно.

Ничего, кроме пикселей, здесь нет: ни дат, ни порогов, ни текстов отчёта — их
знает вёрстка (P2), а холст умеет только точки, штрихи и буквы.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import ceil, floor
from typing import Protocol

from . import font
from .png import encode_png

__all__ = [
    "Band",
    "Canvas",
    "Color",
    "Line",
    "Point",
    "Polygon",
    "Primitive",
    "Rect",
    "Scene",
    "Text",
    "WHITE",
    "paint",
]

#: Цвет в отчёте: три канала 0…255 (альфа не нужна — фон всегда свой).
Color = tuple[int, int, int]

#: Точка примитива: пиксели, ``(x, y)``; ``y`` растёт вниз, как в файлах.
Point = tuple[float, float]

#: Фон картинки: отчёт печатают и на белом листе, и на экране.
WHITE: Color = (255, 255, 255)


@dataclass(frozen=True)
class Rect:
    """Заливка прямоугольника: подложка прогнозной части, шапка, разделители."""

    x0: float
    y0: float
    x1: float
    y1: float
    color: Color


@dataclass(frozen=True)
class Line:
    """Отрезок: ось, сетка, порог, линия ряда. ``dash`` > 0 — штрих, ``width`` — толщина."""

    x0: float
    y0: float
    x1: float
    y1: float
    color: Color
    width: int = 1
    dash: int = 0


@dataclass(frozen=True)
class Polygon:
    """Замкнутая заливка: ступени льда и снега, площадки под подписями."""

    points: tuple[Point, ...]
    color: Color


@dataclass(frozen=True)
class Band:
    """Площадь между двумя ломаными: суточный разброс температуры, облачность.

    Верхняя и нижняя ломаные идут по одним и тем же ``x`` (одна точка на сутки),
    поэтому площадь читается как «коридор суток», а не как произвольная фигура.
    """

    upper: tuple[Point, ...]
    lower: tuple[Point, ...]
    color: Color


@dataclass(frozen=True)
class Text:
    """Подпись штриховым шрифтом (:mod:`icewizard.report.font`)."""

    x: float
    y: float
    text: str
    color: Color
    size: int = 1
    align: str = "left"
    valign: str = "top"


#: Любой примитив вёрстки: холст разбирает их по типу.
Primitive = Rect | Line | Polygon | Band | Text


class Scene(Protocol):
    """Что нужно холсту от вёрстки: размеры, фон и список примитивов."""

    @property
    def width(self) -> int:
        """Ширина картинки, пиксели."""

    @property
    def height(self) -> int:
        """Высота картинки, пиксели."""

    @property
    def background(self) -> Color:
        """Цвет фона под всеми примитивами."""

    @property
    def primitives(self) -> tuple[Primitive, ...]:
        """Примитивы в порядке рисования: задние — первыми."""


def paint(scene: Scene, *, source: str = "") -> bytes:
    """Нарисовать сцену и отдать PNG целиком (FR-30: картинка-спутник отчёта).

    Примитивы рисуются в порядке перечисления: вёрстка сама отвечает за то, что
    фон и подсветка идут первыми, а подписи — последними. ``source`` уходит в
    текстовый чанк файла: по картинке видно, чем она нарисована (NFR-8).
    """
    canvas = Canvas(scene.width, scene.height, scene.background)
    for prim in scene.primitives:
        if isinstance(prim, Rect):
            canvas.fill_rect(prim.x0, prim.y0, prim.x1, prim.y1, prim.color)
        elif isinstance(prim, Line):
            canvas.line(
                prim.x0,
                prim.y0,
                prim.x1,
                prim.y1,
                prim.color,
                width=prim.width,
                dash=prim.dash,
            )
        elif isinstance(prim, Polygon):
            canvas.polygon(prim.points, prim.color)
        elif isinstance(prim, Band):
            canvas.band(prim.upper, prim.lower, prim.color)
        elif isinstance(prim, Text):
            canvas.text(
                prim.x,
                prim.y,
                prim.text,
                prim.color,
                size=prim.size,
                align=prim.align,
                valign=prim.valign,
            )
        else:
            raise TypeError(f"неизвестный примитив: {prim!r}")
    return canvas.to_png(source=source)


class Canvas:
    """Пиксельный холст в памяти: truecolor без альфы, строки сверху вниз.

    Холст знает только про точки: сглаживания нет (об этом сказано в шапке
    модуля), поэтому координаты округляются к целым, а каждая операция попадает
    ровно в те пиксели, которые перечисляет тест. Размеры проверяются на входе:
    молча нарисовать пустую картинку — худший вариант для отчёта (P7).
    """

    __slots__ = ("height", "width", "_pixels")

    def __init__(self, width: int, height: int, background: Color = WHITE) -> None:
        if width <= 0 or height <= 0:
            raise ValueError(f"размер холста должен быть положительным: {width}×{height}")
        self.width = width
        self.height = height
        self._pixels = bytearray(bytes(background) * (width * height))

    def pixel(self, x: int, y: int) -> Color:
        """Цвет точки: нужен проверкам (и разбору готовой картинки)."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError(f"точка ({x}, {y}) вне холста {self.width}×{self.height}")
        start = (y * self.width + x) * 3
        return (self._pixels[start], self._pixels[start + 1], self._pixels[start + 2])

    def fill_rect(self, x0: float, y0: float, x1: float, y1: float, color: Color) -> None:
        """Залить прямоугольник: границы включительно, лишнее обрезается холстом.

        Обрезка — не ошибка: подсветка прогнозной части и подложки подписей
        считаются вёрсткой, и вылезать за край им не запрещено.
        """
        left = max(0, int(round(min(x0, x1))))
        right = min(self.width - 1, int(round(max(x0, x1))))
        top = max(0, int(round(min(y0, y1))))
        bottom = min(self.height - 1, int(round(max(y0, y1))))
        if left > right or top > bottom:
            return
        row = bytes(color) * (right - left + 1)
        for y in range(top, bottom + 1):
            start = (y * self.width + left) * 3
            self._pixels[start : start + len(row)] = row

    def line(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        color: Color,
        *,
        width: int = 1,
        dash: int = 0,
    ) -> None:
        """Отрезок Брезенхэма: ``width`` — толщина в пикселях, ``dash`` — длина штриха.

        ``dash`` > 0 рисует пунктир с равными штрихом и просветом: так отмечают
        стык архива и прогноза, чтобы его не спутали с линией ряда.
        """
        if width < 1:
            raise ValueError(f"толщина линии должна быть не меньше 1, получено {width}")
        points = list(_bresenham(x0, y0, x1, y1))
        for shift_x, shift_y in _thickness(x0, y0, x1, y1, width):
            for index, (x, y) in enumerate(points):
                if dash and index % (2 * dash) >= dash:
                    continue
                self._set(x + shift_x, y + shift_y, color)

    def polygon(self, points: Sequence[Point], color: Color) -> None:
        """Залить многоугольник по правилу «чёт-нечёт»: ступени, площадки, ленты.

        Сканирование идёт по центрам точек, поэтому соседние заливки не оставляют
        щелей и не наезжают друг на друга на полпикселя: ступени льда и снега
        должны читаться как разные величины, а не как одна (P1).
        """
        if len(points) < 3:
            return
        edges = tuple(zip(points, (*points[1:], points[0]), strict=True))
        ys = [point[1] for point in points]
        top = max(0, floor(min(ys)))
        bottom = min(self.height - 1, ceil(max(ys)))
        for y in range(top, bottom + 1):
            sample = y + 0.5
            crossings: list[float] = []
            for (xa, ya), (xb, yb) in edges:
                if ya == yb or not (min(ya, yb) <= sample < max(ya, yb)):
                    continue
                crossings.append(xa + (sample - ya) * (xb - xa) / (yb - ya))
            crossings.sort()
            for index in range(0, len(crossings) - 1, 2):
                self._fill_span(crossings[index], crossings[index + 1], y, color)

    def band(self, upper: Sequence[Point], lower: Sequence[Point], color: Color) -> None:
        """Залить площадь между двумя ломаными: ``upper`` и ``lower`` идут слева направо.

        Обе ломаные обязаны иметь одни и те же ``x``: иначе площадь между ними не
        однозначна, и лучше сказать об этом сразу, чем нарисовать фантазию (P7).
        """
        if len(upper) != len(lower):
            raise ValueError(f"границы площади разной длины: {len(upper)} и {len(lower)} точек")
        for above, below in zip(upper, lower, strict=True):
            if above[0] != below[0]:
                raise ValueError(f"границы площади разошлись по x: {above[0]} и {below[0]}")
        self.polygon((*upper, *reversed(lower)), color)


    def text(
        self,
        x: float,
        y: float,
        text: str,
        color: Color,
        *,
        size: int = 1,
        align: str = "left",
        valign: str = "top",
    ) -> None:
        """Подпись штриховым шрифтом: кегль 1 — прописные 9 пикселей, кегль 2 — 18."""
        for x0, y0, x1, y1 in font.layout(text, x, y, size=size, align=align, valign=valign):
            self.line(x0, y0, x1, y1, color, width=size if size > 1 else 1)

    def to_png(self, *, source: str = "") -> bytes:
        """Отдать холст готовым ``png`` (запись файла — :mod:`icewizard.report.png`)."""
        return encode_png(self.width, self.height, bytes(self._pixels), source=source)

    def _set(self, x: int, y: int, color: Color) -> None:
        """Поставить точку, если она в холсте: край линии обрезается, а не падает."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return
        start = (y * self.width + x) * 3
        self._pixels[start] = color[0]
        self._pixels[start + 1] = color[1]
        self._pixels[start + 2] = color[2]

    def _fill_span(self, left: float, right: float, y: int, color: Color) -> None:
        """Залить часть строки между двумя пересечениями (координаты — центры точек)."""
        if right <= left:
            return
        first = max(0, ceil(left - 0.5))
        last = min(self.width - 1, floor(right - 0.5))
        if first > last:
            return
        start = (y * self.width + first) * 3
        self._pixels[start : start + (last - first + 1) * 3] = bytes(color) * (last - first + 1)


def _bresenham(x0: float, y0: float, x1: float, y1: float) -> Iterable[tuple[int, int]]:
    """Точки отрезка (включительно): целочисленный алгоритм Брезенхэма."""
    x, y = int(round(x0)), int(round(y0))
    end_x, end_y = int(round(x1)), int(round(y1))
    step_x = 0 if x == end_x else (1 if end_x > x else -1)
    step_y = 0 if y == end_y else (1 if end_y > y else -1)
    delta_x, delta_y = abs(end_x - x), -abs(end_y - y)
    error = delta_x + delta_y
    while True:
        yield x, y
        if x == end_x and y == end_y:
            return
        doubled = 2 * error
        if doubled >= delta_y:
            error += delta_y
            x += step_x
        if doubled <= delta_x:
            error += delta_x
            y += step_y


def _thickness(
    x0: float, y0: float, x1: float, y1: float, width: int
) -> tuple[tuple[int, int], ...]:
    """Сдвиги для толстой линии: поперёк её направления, по пикселю на шаг толщины."""
    if width <= 1:
        return ((0, 0),)
    begin = -((width - 1) // 2)
    shifts = range(begin, begin + width)
    if abs(y1 - y0) >= abs(x1 - x0):
        return tuple((shift, 0) for shift in shifts)
    return tuple((0, shift) for shift in shifts)

