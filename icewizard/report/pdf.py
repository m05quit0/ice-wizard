"""Отчёт в PDF: свой писатель PDF 1.4 и подмножество TrueType (ICE-74, FR-30, Q17).

В PDF кириллица базовыми шрифтами не выводится: у четырнадцати «шрифтов
просмотрщика» её просто нет. Поэтому по решению Q17 в файл вкладывается
подмножество настоящего системного TrueType (:mod:`icewizard.report.truetype`), а
здесь собирается сам файл: страницы A4, текст и графика. Сторонних библиотек нет
(NFR-2), зависимостей у проекта не прибавилось, а файл воспроизводим байт в байт
(NFR-8) — ни текущего времени, ни идентификатора документа в него не пишется.

Что внутри:

* **содержимое — тот же отчёт, что ``md``** (FR-32): рендер берёт текст
  :func:`~icewizard.report.markdown.render_markdown` и разбирает его по строкам
  (заголовки, пункты, таблицы, линейки). Вёрстка одна на оба формата — второй
  сборки отчёта нет (P2), меняется только способ показа;
* **графики ICE-73 — векторно**: на месте ссылки на картинку рисуется та же сцена
  примитивов (:mod:`icewizard.report.raster`), что уходит в ``png``, только
  операторами PDF. Подписи графика остаются штриховым шрифтом
  (:mod:`icewizard.report.font`) — картинка в PDF выглядит как ``png``, но её
  можно увеличивать без потери чёткости;
* **таблицы мест одного отчёта — в одном масштабе** (ICE-120): у них одна ширина и
  разные высоты (строк в группах разное число), а сцена вписывается в лист по меньшей
  из сторон. Своим масштабом высокая сжалась бы сильнее, и рядом с низкой читалась бы
  мельче, хотя мера у листов одна, поэтому масштаб у таблиц общий — самый тесный из их
  (:func:`_table_scales`);
* **колонтитул на каждой странице** (ICE-74): момент расчёта, водоём и номер
  страницы, а в подвале — дисклеймер FR-38 и атрибуция источников FR-37: отчёт
  печатают и пересылают постранично, и оговорка должна быть на каждой странице, а
  не только на последней;
* **потоки жмутся ``zlib``** (``/FlateDecode``): текст отчёта сжимается в разы, а
  разбор файла от этого не усложняется — :func:`stream_text` разжимает обратно;
* **ссылки карт — активные** (FR-02): у пункта «Координаты» подписи Яндекс.Карт и
  OpenStreetMap подчёркнуты и кликабельны — под ними стоит аннотация ``/URI``
  (:func:`_annot_object`), так что из листа открывается та же карта, что из ссылки
  ``md``. Печатается подпись, а адрес уходит в аннотацию.

Отсюда же видны границы: здесь нет ни сети, ни часов, ни файлов, кроме шрифта, и
только чтение готового отчёта — как и у остальных рендереров (P2).
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import font as stroke_font
from .chart import build_chart, chart_name
from .markdown import render_markdown
from .model import Report, moment_pair
from .ranking_chart import RANKING_IMAGE_PREFIX, ranking_tables
from .raster import Band, Color, Line, Polygon, Primitive, Rect, Scene, Text
from .texts import CORRIDOR_NOTE, DISCLAIMER
from .truetype import EmbeddedFont, load_font, subset

__all__ = ["A4", "PDF_HEADER", "page_count", "render_pdf", "stream_text"]

#: Первая строка любого PDF (ISO 32000-1, 7.5.2): по ней файл и опознаётся.
PDF_HEADER = b"%PDF-1.4"

#: Формат A4 в типографских пунктах (72 пункта на дюйм): 210 × 297 мм.
A4: tuple[float, float] = (595.28, 841.89)

#: Поля страницы: слева и справа по 16 мм, сверху и снизу — по 14 и 16 мм.
MARGIN_LEFT = 45.35
MARGIN_RIGHT = 45.35
MARGIN_TOP = 39.69
MARGIN_BOTTOM = 45.35

#: Кегли отчёта: заголовки, текст, суточная таблица и подвал. Набраны крупнее
#: прежнего (ICE-128): страницу читают с экрана и печатают, и кегль в 9 pt был
#: тесен. Заголовок поднят до 18 pt осознанно — с ним «Бюллетень ледовой
#: обстановки Ice Wizard» влезает в ширину набора (≈460 pt из 505) и, как
#: остальные заголовки, остаётся одной строкой (:meth:`_Flow.heading` не переносит).
TITLE_SIZE = 18.0
SECTION_SIZE = 13.0
LOCATION_SIZE = 12.0
SUB_SIZE = 11.5
BODY_SIZE = 11.0
TABLE_SIZE = 9.0
SMALL_SIZE = 7.5
MIN_SIZE = 6.0

#: Межстрочный интервал: множитель кегля (плотнее книжного — отчёт читают с экрана).
LEADING = 1.32

#: Доля кегля от верха строки до базовой линии: по ней ставится ``Td`` текста.
BASELINE = 0.8

#: Высота колонтитула и подвала, пункты: под них место на странице не отдаётся.
#: Подвал выше колонтитула: в нём дисклеймер и атрибуция источников (FR-37, FR-38).
HEADER_HEIGHT = 20.0
FOOTER_HEIGHT = 50.0

#: Отступ пункта списка и ширина маркера: продолжение строки встаёт под текстом.
BULLET_INDENT = 10.0
BULLET_HANG = 8.0

#: Отступ вложенного заголовка (``####``) от левого поля.
SUB_INDENT = 6.0

#: Предельная высота графика на странице, пункты: выше — и он выдавит текст. Масштаб
#: сцены берётся как ``min(ширина набора / ширина сцены, CHART_HEIGHT / высота сцены)``, и у
#: живой картинки (около 1276 × 974) его держит именно высота, поэтому вместе с ростом
#: инфо-полосы льда растёт и предел: иначе дорожка отняла бы свои пиксели у всех остальных
#: (ICE-102). 300 пунктов при выросшей на 75 пикселей сцене оставляют тот же масштаб.
#: Таблицы мест держит он же, но масштаб у них общий (:func:`_table_scales`, ICE-120).
CHART_HEIGHT = 300.0

#: Знаки колонтитула и подвала: их нет в ``md``, но они есть на странице.
EXTRA_CHARS = " стр.из0123456789№/—"

#: Цвета текста отчёта: чёрный для дела, серый для колонтитула и подвала.
BLACK = 0.0
GRAY = 0.45

#: Цвет подчёркивания ссылки карты (FR-02): синий, чтобы ссылка читалась ссылкой, а не
#: обычной подписью координат. Кликабельна она и без него, но так читатель видит, что
#: по координатам можно щёлкнуть.
LINK_COLOR = "0.10 0.30 0.65 RG"

#: Разделитель ячеек таблицы ``md`` (FR-32, 1.10).
_CELL_SEP = "|"

#: Зазор между колонками таблицы, пункты: без него колонки сливаются в строку.
TABLE_GAP = 6.0

#: Зазор вокруг графика, пункты: подпись отчёта не должна липнуть к рамке.
CHART_GAP = 6.0

#: Ссылка на картинку в ``md``: ``![График: имя](путь)`` (ICE-73).
_IMAGE = re.compile(r"^!\[(?P<alt>[^\]]*)\]\((?P<path>[^)]*)\)$")

#: Ссылка ``md``: ``[текст](адрес)`` (FR-02). Печатается только текст, а адрес
#: становится кликабельной аннотацией ``/URI`` (:func:`_annot_object`).
_LINK = re.compile(r"\[(?P<text>[^\]]+)\]\((?P<url>[^)]+)\)")

#: Экранированный разделитель ячейки: ``md`` пишет ``\|`` внутри текста (FR-32).
_ESCAPED_SEP = "\x00"

#: Строка ``|---|``: в таблице ``md`` она отделяет шапку, а не несёт данные.
#: Ячейка разделителя состоит только из дефисов и двоеточий, но ``md_table`` добивает
#: её до ширины столбца: у ``---:---------`` дефисы стоят и после двоеточия, поэтому
#: форма CommonMark ``:?-+:?`` не подошла бы — строка разметки уехала бы в текст отчёта
#: строкой данных с чертой и двоеточиями.
_DIVIDER = re.compile(r"^[-:]+$")

#: Поток PDF по границам ``stream``/``endstream`` и записи карты ``ToUnicode``.
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_BFCHAR = re.compile(rb"<([0-9A-Fa-f]{4})>\s*<([0-9A-Fa-f]+)>")
_SHOW = re.compile(rb"<([0-9A-Fa-f]+)>\s*Tj")


def _num(value: float) -> str:
    """Число для потока PDF: короткая запись без лишних нулей (``12``, ``-3.5``)."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-", "-0") else text


def _rgb(color: Color) -> str:
    """Цвет в долях единицы: в потоке PDF каналы идут от 0 до 1, а не до 255."""
    return " ".join(f"{channel / 255:.3f}" for channel in color)


def _plain(text: str) -> str:
    r"""Снять разметку ``md``: ``**жирный**``, обратные кавычки и экранирование ``\|``."""
    return text.replace("**", "").replace("`", "").replace("\\|", "|").strip()


def _links(text: str) -> tuple[str, tuple[_Link, ...]]:
    """Отделить ссылки ``md`` от текста: вернуть видимую часть и границы ссылок (FR-02).

    Печатается только подпись ссылки, а адрес уходит в аннотацию: ``[OSM](адрес)``
    читается словом «OSM», а щелчок по нему открывает карту. Границы — в знаках
    видимого текста, поэтому вёрстка знает, какие именно знаки подчеркнуть
    (:meth:`_Flow._link_mark`).
    """
    parts: list[str] = []
    spans: list[_Link] = []
    length = 0
    last = 0
    for match in _LINK.finditer(text):
        head = text[last : match.start()]
        parts.append(head)
        length += len(head)
        visible = match["text"]
        parts.append(visible)
        spans.append(_Link(length, length + len(visible), match["url"]))
        length += len(visible)
        last = match.end()
    parts.append(text[last:])
    return "".join(parts), tuple(spans)


@dataclass(frozen=True)
class _Text:
    """Строка текста на странице: место, кегль, серость и сам текст."""

    x: float
    y: float
    size: float
    shade: float
    text: str


@dataclass(frozen=True)
class _Link:
    """Ссылка внутри строки текста: границы в знаках видимой части и адрес (FR-02)."""

    start: int
    end: int
    url: str


@dataclass(frozen=True)
class _LinkRect:
    """Кликабельная область ссылки на странице: прямоугольник в пунктах и адрес (FR-02)."""

    x0: float
    y0: float
    x1: float
    y1: float
    url: str


@dataclass
class _Page:
    """Страница: строки текста, готовая графика, ссылки карты и водоём колонтитула."""

    lines: list[_Text] = field(default_factory=list)
    shapes: list[str] = field(default_factory=list)
    links: list[_LinkRect] = field(default_factory=list)
    place: str = ""


def _chart_ops(scene: Scene, scale: float, x: float, y: float) -> str:
    """Операторы графика в координатах страницы: сцена как есть, но перевёрнутая.

    В PDF ``y`` растёт вверх, а вёрстка графиков считает пиксели сверху вниз,
    поэтому вся сцена ставится одним преобразованием ``cm`` с отрицательным
    масштабом по ``y`` — тогда и толщины линий, и штрихи масштабируются вместе с
    картинкой, а не остаются в пикселях.
    """
    body = "".join(_shape_ops(prim) for prim in scene.primitives)
    header = f"q {_num(scale)} 0 0 {_num(-scale)} {_num(x)} {_num(y)} cm"
    return f"{header}\n{body}Q"


def _shape_ops(prim: Primitive) -> str:
    """Примитив вёрстки → операторы PDF: заливка ``f``, штрих ``S``, пути ``m``/``l``."""
    if isinstance(prim, Rect):
        box = f"{_num(prim.x0)} {_num(prim.y0)} {_num(prim.x1 - prim.x0)} {_num(prim.y1 - prim.y0)}"
        return f"{_rgb(prim.color)} rg {box} re f\n"
    if isinstance(prim, Polygon):
        return _path_ops(prim.points, prim.color, fill=True)
    if isinstance(prim, Band):
        points = (*prim.upper, *reversed(prim.lower))
        return _path_ops(points, prim.color, fill=True)
    if isinstance(prim, Line):
        dash = f"[{_num(prim.dash)} {_num(prim.dash)}] 0 d " if prim.dash else "[] 0 d "
        path = _path_ops(((prim.x0, prim.y0), (prim.x1, prim.y1)), prim.color, fill=False)
        return f"{prim.width} w {dash}" + path
    return _text_ops(prim)


def _path_ops(points: Sequence[tuple[float, float]], color: Color, *, fill: bool) -> str:
    """Ломаная или замкнутый контур: цвет, путь и ``f``/``S`` на конце."""
    if not points:
        return ""
    operator = "f" if fill else "S"
    start = f"{_num(points[0][0])} {_num(points[0][1])} m"
    moves = " ".join(f"{_num(x)} {_num(y)} l" for x, y in points[1:])
    return f"{_rgb(color)} {'rg' if fill else 'RG'} {start} {moves} {operator}\n"


def _text_ops(prim: Text) -> str:
    """Подпись графика: тот же штриховой шрифт, что в ``png`` (:mod:`icewizard.report.font`).

    Толщина и узор ставятся здесь, а не наследуются от предыдущей фигуры: ``d`` и
    ``w`` — состояние потока, общее для всех штрихов после них. Без сброса узора
    подпись, нарисованная после пунктирной линии (ноль градусов, пороги, стык),
    печаталась пунктиром: буква выходила наполовину неотпечатанной, «как будто
    чернила кончились» — при том что в ``png`` та же подпись была целой (там холст
    получает узор вместе с каждой линией, :meth:`icewizard.report.raster.Canvas.line`).
    """
    width = prim.size if prim.size > 1 else 1
    parts: list[str] = []
    for x0, y0, x1, y1 in stroke_font.layout(
        prim.text, prim.x, prim.y, size=prim.size, align=prim.align, valign=prim.valign
    ):
        parts.append(
            f"{_rgb(prim.color)} RG {_num(x0)} {_num(y0)} m {_num(x1)} {_num(y1)} l S"
        )
    if not parts:
        return ""
    return f"{width} w [] 0 d\n" + "\n".join(parts) + "\n"


class _Flow:
    """Раскладка блоков отчёта по страницам A4: переносы, таблицы и графики.

    Ширины берутся у готового подмножества (:meth:`EmbeddedFont.width`), а не
    оцениваются «на глаз»: мерить текст одним шрифтом, а печатать другим — верный
    способ не влезть в страницу.
    """

    def __init__(self, font: EmbeddedFont) -> None:
        self._font = font
        self.pages: list[_Page] = []
        self.place = ""
        self._y = 0.0
        self._page = _Page()
        self._open()

    def _open(self) -> None:
        """Начать страницу: курсор встаёт под колонтитул, водоём едет следом."""
        self._page = _Page(place=self.place)
        self.pages.append(self._page)
        self._y = A4[1] - MARGIN_TOP - HEADER_HEIGHT

    def _limit(self) -> float:
        """Ширина набора, пункты: страница без боковых полей."""
        return A4[0] - MARGIN_LEFT - MARGIN_RIGHT

    def _need(self, height: float) -> None:
        """Уйти на новую страницу, если под блок высоты ``height`` места нет."""
        if self._y - height < MARGIN_BOTTOM + FOOTER_HEIGHT:
            self._open()

    def space(self, height: float) -> None:
        """Пропуск между блоками: вертикальный зазор между абзацами и разделами."""
        self._y -= height

    def _put(self, text: str, size: float, shade: float, x: float) -> None:
        """Поставить строку на страницу: пустая строка не рисуется, печатать нечего."""
        if not text.strip():
            return
        self._page.lines.append(
            _Text(x=x, y=self._y - size * BASELINE, size=size, shade=shade, text=text)
        )

    def heading(self, text: str, size: float, *, indent: float = 0.0) -> None:
        """Заголовок: одна строка без переносов, с зазором до и после."""
        self.space(size * 0.5)
        self._need(size * LEADING)
        self._put(text, size, BLACK, MARGIN_LEFT + indent)
        self._y -= size * LEADING
        self.space(size * 0.2)

    def paragraph(
        self,
        text: str,
        size: float = BODY_SIZE,
        *,
        indent: float = 0.0,
        hang: float = 0.0,
        shade: float = BLACK,
        links: Sequence[_Link] = (),
    ) -> None:
        """Абзац с переносами; ``hang`` сдвигает продолжение строки под текст пункта.

        ``links`` — ссылки карты внутри ``text`` (FR-02): под строкой-хозяином
        подчёркиваются их знаки, а поверх ставится кликабельная область ``/URI``
        (:meth:`_link_mark`). Границы ссылок считаны в знаках ``text`` и переносятся в
        строки вёрстки вместе с переносом (:func:`_wrap_offsets`).
        """
        lines = _wrap_offsets(text, self._font, size, self._limit() - indent - hang)
        step = size * LEADING
        for index, (line, start) in enumerate(lines):
            self._need(step)
            x = MARGIN_LEFT + indent + (hang if index else 0.0)
            self._put(line, size, shade, x)
            if links:
                self._link_mark(line, start, x, size, links)
            self._y -= step

    def bullet(self, text: str, *, nested: bool = False, links: Sequence[_Link] = ()) -> None:
        """Пункт списка: маркер в первой строке, продолжение — под текстом пункта.

        ``nested`` — подпункт: ``md`` отступает вложенный список, и вёрстка держит
        тот же отступ (``SUB_INDENT``), иначе список замеров в карточке водоёма
        читался бы как строки фактов одного уровня (1.10). ``links`` приходят из
        строки пункта вместе с маркером (``_links``) и передаются как есть: ``f"- {text}"``
        собирает ту же строку, на которой считаны их границы (FR-02).
        """
        indent = BULLET_INDENT + (SUB_INDENT if nested else 0.0)
        self.paragraph(f"- {text}", BODY_SIZE, indent=indent, hang=BULLET_HANG, links=links)

    def caption(self, text: str) -> None:
        """Подпись к тому, что нарисовать нечем: имя вместо пустого места (P7)."""
        self.paragraph(text, SMALL_SIZE, shade=GRAY)

    def rule(self) -> None:
        """Линейка ``---`` из ``md``: тонкая серая горизонталь по ширине набора."""
        self.space(4.0)
        self._need(6.0)
        self._page.shapes.append(_rule_ops(self._y, MARGIN_LEFT + self._limit()))
        self._y -= 6.0

    def table(self, rows: Sequence[Sequence[str]]) -> None:
        """Таблица ``md``: ширина колонок по ячейкам, кегль ужимается под страницу."""
        grid = [tuple(cells) for cells in rows]
        columns = max(len(row) for row in grid)
        limit = self._limit()
        gaps = TABLE_GAP * (columns - 1)
        size = TABLE_SIZE
        widths = self._column_widths(grid, columns, size)
        natural = sum(widths) + gaps
        if natural > limit:
            size = max(MIN_SIZE, size * (limit - gaps) / (natural - gaps))
            widths = self._column_widths(grid, columns, size)
        self.space(size * 0.7)
        step = size * LEADING
        for index, row in enumerate(grid):
            self._need(step)
            x = MARGIN_LEFT
            for column in range(columns):
                cell = row[column] if column < len(row) else ""
                self._put(cell, size, BLACK, x)
                x += widths[column] + TABLE_GAP
            self._y -= step
            if index in (0, len(grid) - 1):
                self._table_rule(min(sum(widths) + gaps, limit))
        self.space(size * 0.4)

    def _column_widths(
        self, grid: Sequence[Sequence[str]], columns: int, size: float
    ) -> list[float]:
        """Ширины колонок по самой длинной ячейке: столбцы не наезжают друг на друга."""
        widths = [0.0] * columns
        for row in grid:
            for column in range(columns):
                cell = row[column] if column < len(row) else ""
                widths[column] = max(widths[column], self._font.width(cell, size))
        return widths

    def _table_rule(self, width: float) -> None:
        """Линейка шапки и подошвы таблицы: тонкая, чтобы не спорить с текстом."""
        self._need(2.0)
        self._page.shapes.append(_rule_ops(self._y, MARGIN_LEFT + width, shade="0.7 G"))
        self._y -= 2.0

    def fit(self, scene: Scene) -> float:
        """Масштаб сцены на странице: из ширины набора и предела высоты берётся меньший."""
        return min(self._limit() / scene.width, CHART_HEIGHT / scene.height)

    def chart(self, scene: Scene, *, scale: float | None = None) -> None:
        """График векторно: та же сцена, что уходит в ``png``, операторами PDF.

        ``scale`` — готовый масштаб сцены: им вписываются таблицы мест одного отчёта,
        у которых мера одна (:func:`_table_scales`, ICE-120); ``None`` — сцена
        вписывается сама (:meth:`fit`), как график водоёма (FR-30).
        """
        if scale is None:
            scale = self.fit(scene)
        height = scene.height * scale
        self.space(CHART_GAP)
        self._need(height)
        self._page.shapes.append(_chart_ops(scene, scale, MARGIN_LEFT, self._y))
        self._y -= height + CHART_GAP

    def _link_mark(
        self, line: str, start: int, x: float, size: float, links: Sequence[_Link]
    ) -> None:
        """Отметить ссылки строки: подчеркнуть их знаки и записать кликабельную область.

        Границы ссылки даны в знаках абзаца, а строка знает только своё начало ``start``;
        ширина префикса строки до ссылки превращает знаки в пункты (FR-02). Область
        накрывает строку от подчёркивания до верха букв, чтобы щелчок по подписи
        срабатывал, а не только по тонкой линии под ней.
        """
        end = start + len(line)
        baseline = self._y - size * BASELINE
        underline = baseline - size * 0.18
        for link in links:
            left, right = max(link.start, start), min(link.end, end)
            if left >= right:
                continue
            x0 = x + self._font.width(line[: left - start], size)
            x1 = x + self._font.width(line[: right - start], size)
            mark = f"{_num(x0)} {_num(underline)} m {_num(x1)} {_num(underline)} l S"
            self._page.shapes.append(f"0.4 w {LINK_COLOR} {mark}")
            self._page.links.append(
                _LinkRect(x0, underline, x1, baseline + size * 0.75, link.url)
            )


def _wrap_text(text: str, font: EmbeddedFont, size: float, width: float) -> list[str]:
    """Разбить текст по словам; слово шире строки переносится по знакам."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        for piece in _split_word(word, font, size, width):
            probe = f"{current} {piece}" if current else piece
            if font.width(probe, size) <= width:
                current = probe
            else:
                lines.append(current)
                current = piece
    if current:
        lines.append(current)
    return lines or [""]


def _wrap_offsets(
    text: str, font: EmbeddedFont, size: float, width: float
) -> list[tuple[str, int]]:
    """Разбить текст по ширине и вернуть строки вместе со смещением их начала.

    Смещение — место первого знака строки в ``text``; по нему ссылки карты
    (:class:`_Link`) переносятся в координаты строки, а не всего абзаца (FR-02).
    Перенос тот же, что у :func:`_wrap_text`, но слова берутся регэкспом: так у
    каждого известно место в исходной строке, и смещения совпадают с ней знак в знак.
    """
    lines: list[tuple[str, int]] = []
    current = ""
    start = 0
    for match in re.finditer(r"\S+", text):
        word_at = match.start()
        consumed = 0
        for piece in _split_word(match.group(), font, size, width):
            piece_at = word_at + consumed
            consumed += len(piece)
            probe = f"{current} {piece}" if current else piece
            if font.width(probe, size) <= width:
                if not current:
                    start = piece_at
                current = probe
            else:
                lines.append((current, start))
                current = piece
                start = piece_at
    lines.append((current, start))
    return lines


def _split_word(word: str, font: EmbeddedFont, size: float, width: float) -> list[str]:
    """Куски слова, влезающие в строку: длинный ``location_id`` рвётся по знакам."""
    if font.width(word, size) <= width:
        return [word]
    pieces: list[str] = []
    current = ""
    for char in word:
        probe = current + char
        if current and font.width(probe, size) > width:
            pieces.append(current)
            current = char
        else:
            current = probe
    if current:
        pieces.append(current)
    return pieces


def _rule_ops(y: float, end: float, shade: str = "0.75 G") -> str:
    """Горизонтальная линейка страницы: путь из двух точек с тонким штрихом."""
    return f"0.5 w {shade} {_num(MARGIN_LEFT)} {_num(y)} m {_num(end)} {_num(y)} l S"


def render_pdf(report: Report, *, font: str | Path | None = None) -> bytes:
    """Отчёт в PDF байтами: страницы A4, кириллица вложенным подмножеством (ICE-74).

    Формат отдаёт именно байты, а не текст: файл пишется в ``wb`` без перекодировок
    (FR-30), потому что половина файла — сжатые потоки. ``font`` — явный путь к
    TrueType (``delivery.file.font``); без него шрифт берётся из системных путей
    (:func:`~icewizard.report.truetype.load_font`), а если шрифта с кириллицей нет,
    поднимается :class:`~icewizard.report.truetype.FontError` — понять это по
    странице из ромбиков было бы нельзя.

    Содержимое — тот же отчёт, что ``md``: рендер :func:`render_markdown` даёт
    текст, а здесь он раскладывается по страницам (FR-32). Второй сборки отчёта
    нет намеренно: разойдясь, форматы врали бы по-разному (P2).
    """
    scenes = _charts(report)
    text = render_markdown(report, images=_images(report, scenes))
    embedded = subset(load_font(font), _needed(text))
    flow = _Flow(embedded)
    _fill(flow, text, scenes)
    return _document(flow.pages, embedded, report)


def _needed(text: str) -> str:
    """Знаки для подмножества: текст ``md`` без управляющих символов разметки.

    Набор берётся по всему тексту ``md``, а не по нарисованным строкам: ширины
    знаков нужны уже при раскладке (переносы, колонки таблиц), поэтому шрифт
    собирается раньше вёрстки. Разметка ``md`` (``#``, ``|``, ``*``) в подмножество
    тоже попадает — это сотни байт, зато сборка одна. Знаки сортируются, чтобы
    подмножество не зависело от порядка обхода множества (NFR-8).
    """
    return "".join(sorted({char for char in text if char.isprintable()})) + EXTRA_CHARS


def _images(report: Report, scenes: Mapping[str, Scene]) -> dict[str, str]:
    """Ссылки на картинки для ``md``: ключ → имя файла (ICE-73, ICE-79, ICE-119).

    Ссылка ставится только там, где картинка есть: у локации без суток с данными
    пустой оси не рисуют, и ``md`` молчит о графике (P7) — PDF повторяет это как
    есть. У таблиц мест своего ``location_id`` нет, поэтому их ссылки адресуются
    ключами групп (:attr:`~icewizard.report.ranking_chart.RankingTable.key`), а групп
    столько, сколько таблиц в отчёте. Имена нужны ещё и затем, чтобы узнать место
    картинки: картинок в PDF нет, сцена рисуется векторно там, где ``md`` дал ссылку.
    """
    images: dict[str, str] = {}
    for item in report.locations:
        name = chart_name(item)
        if name in scenes:
            images[item.location_id] = name
    for table in ranking_tables(report):
        if table.file_name in scenes:
            images[table.key] = table.file_name
    return images


def _charts(report: Report) -> dict[str, Scene]:
    """Сцены картинок по имени файла: локации без данных и пустые таблицы мест — мимо.

    Таблиц мест столько, сколько групп с сутками (ICE-119): у каждой своё имя файла и
    своя сцена, а рисуется она там, где ``md`` дал ссылку на это имя (P2: вёрстка одна
    на оба вывода — и ``png``, и PDF получают одну и ту же сцену).
    """
    scenes: dict[str, Scene] = {}
    for item in report.locations:
        chart = build_chart(item, model=report.model)
        if chart is not None:
            scenes[chart_name(item)] = chart
    for table in ranking_tables(report):
        scenes[table.file_name] = table.chart
    return scenes


def _table_scales(flow: _Flow, scenes: Mapping[str, Scene]) -> dict[str, float]:
    """Масштаб таблиц мест: один на все таблицы отчёта, по имени файла каждой (ICE-120).

    Сцена вписывается в лист по меньшей из сторон, а таблицы одного отчёта одной ширины и
    разной высоты — строк в группах разное число. Своим масштабом каждая сжалась бы
    по-своему: высокая сильнее, и рядом с ней низкая читалась бы крупнее, хотя лист у них
    один (ICE-120: мера таблиц общая, и они читаются столбец в столбец). Поэтому масштаб у
    таблиц один — самый тесный из их. Графики водоёмов вписываются каждый сам: сцены у них
    разные, и одной меры у них нет (FR-30).

    Имена таблиц узнаются по префиксу (``ranking-<группа>.png``): своего ``location_id`` у
    таблицы нет, и с именем локации её ключ не совпадает именно из-за префикса (ICE-119).
    """
    tables = {
        name: scene
        for name, scene in scenes.items()
        if name.startswith(f"{RANKING_IMAGE_PREFIX}-")
    }
    if not tables:
        return {}
    shared = min(flow.fit(scene) for scene in tables.values())
    return dict.fromkeys(tables, shared)


def _fill(flow: _Flow, text: str, scenes: Mapping[str, Scene]) -> None:
    """Разложить текст ``md`` по страницам: заголовки, пункты, таблицы и графики.

    Разбор идёт строка за строкой: второго рендера отчёта нет (P2), поэтому разметка
    и читается здесь так же просто, как выглядит — заголовки кеглём, таблицы по ``|``,
    графики по ссылке, а вложенный пункт списка — отступом строки. Строка ``###``
    заодно задаёт водоём для колонтитула.

    Масштаб таблиц мест считается до вёрстки (:func:`_table_scales`): он общий у всех
    таблиц отчёта, и узнать его можно только по всем сценам сразу (ICE-120).
    """
    scales = _table_scales(flow, scenes)
    table: list[tuple[str, ...]] = []
    for raw in text.splitlines():
        if raw.startswith(_CELL_SEP):
            cells = _cells(raw)
            if not _divider(cells):
                table.append(cells)
            continue
        if table:
            flow.table(table)
            table = []
        line = " ".join(_plain(raw).split())
        image = _IMAGE.match(line)
        if image:
            _place_chart(flow, scenes, image["alt"], image["path"], scales)
            continue
        line, links = _links(line)
        if not line:
            flow.space(BODY_SIZE * 0.5)
        elif line == "---":
            flow.rule()
        elif line.startswith("#### "):
            flow.heading(line[5:], SUB_SIZE, indent=SUB_INDENT)
        elif line.startswith("### "):
            flow.place = line[4:]
            flow.heading(line[4:], LOCATION_SIZE)
        elif line.startswith("## "):
            flow.heading(line[3:], SECTION_SIZE)
        elif line.startswith("# "):
            flow.heading(line[2:], TITLE_SIZE)
        elif line.startswith("- "):
            # Вложенный пункт ``md`` отступает пробелами, поэтому отступ читается у
            # строки как она есть: разбор снимает его вместе с разметкой (``_plain``).
            flow.bullet(line[2:], nested=raw[:1].isspace(), links=links)
        else:
            flow.paragraph(line, links=links)
    if table:
        flow.table(table)


def _place_chart(
    flow: _Flow, scenes: Mapping[str, Scene], alt: str, path: str, scales: Mapping[str, float]
) -> None:
    """График на месте ссылки; сцены нет — остаётся подпись, а не пустое место (P7).

    Ссылки приходят из :func:`_images`, а он ставит их только на готовые графики,
    поэтому промах здесь возможен лишь у текста, собранного не нами. Терять в этом
    случае строку нельзя: подпись честно говорит, что график был обещан. ``scales`` —
    готовые масштабы таблиц мест: у них мера одна, и вписываются они одним масштабом
    (:func:`_table_scales`, ICE-120), а график водоёма — сам (FR-30).
    """
    name = Path(path).name
    scene = scenes.get(name)
    if scene is None:
        flow.caption(alt)
    else:
        flow.chart(scene, scale=scales.get(name))


def _cells(line: str) -> tuple[str, ...]:
    """Ячейки строки таблицы ``md``: края строки и экранирование ``\\|`` снимаются."""
    text = line.strip().removeprefix(_CELL_SEP).removesuffix(_CELL_SEP)
    return tuple(
        _plain(cell.replace(_ESCAPED_SEP, "\\|"))
        for cell in text.replace("\\|", _ESCAPED_SEP).split(_CELL_SEP)
    )


def _divider(cells: Sequence[str]) -> bool:
    """Строка ``|---|`` задаёт шапку таблицы, данными она не является."""
    return bool(cells) and all("-" in cell and _DIVIDER.match(cell) for cell in cells)


def _document(pages: Sequence[_Page], font: EmbeddedFont, report: Report) -> bytes:
    """Собрать файл PDF: объекты, перекрёстная таблица и метка конца (ISO 32000-1).

    Нумерация объектов считается, а не расставляется руками: страница занимает два
    объекта (сама и её поток), за ней идут по объекту на каждую ссылку карты
    (FR-02), а в конце — пять объектов шрифта. Идентификатор ``ICEWIZ+`` — тег
    подмножества из имени шрифта (9.6.4): по нему читатель видит, что шрифт вложен
    частично, и не ищет его в системе.
    """
    total = len(pages)
    page_ids: list[int] = []
    content_ids: list[int] = []
    annot_ids: list[list[int]] = []
    next_id = 3
    for page in pages:
        page_ids.append(next_id)
        content_ids.append(next_id + 1)
        annot_ids.append(list(range(next_id + 2, next_id + 2 + len(page.links))))
        next_id += 2 + len(page.links)
    font_id = next_id
    cid_id, desc_id, file_id, map_id = font_id + 1, font_id + 2, font_id + 3, font_id + 4
    name = re.sub(r"[^A-Za-z0-9+-]", "", font.name) or "Font"
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        _pages_object(page_ids),
    ]
    for index, page in enumerate(pages):
        objects.append(_page_object(content_ids[index], font_id, annot_ids[index]))
        objects.append(_stream(_content(page, index + 1, total, font, report)))
        objects.extend(_annot_object(link) for link in page.links)
    objects.extend(
        (
            _type0_object(name, cid_id, map_id),
            _cid_object(name, desc_id, font),
            _descriptor_object(name, file_id, font),
            _stream(font.program, extra=f" /Length1 {len(font.program)}"),
            _stream(font.to_unicode()),
        )
    )
    return _assemble(objects)


def _pages_object(page_ids: Sequence[int]) -> bytes:
    """Объект ``/Pages``: дети и счётчик страниц — по ним и проверяется сборка."""
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    return f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")


def _page_object(content_id: int, font_id: int, annot_ids: Sequence[int] = ()) -> bytes:
    """Объект страницы A4: лист, шрифт, поток страницы и ссылки-аннотации (FR-02)."""
    box = " ".join(_num(value) for value in (0.0, 0.0, *A4))
    annots = ""
    if annot_ids:
        refs = " ".join(f"{annot_id} 0 R" for annot_id in annot_ids)
        annots = f" /Annots [{refs}]"
    return (
        f"<< /Type /Page /Parent 2 0 R /MediaBox [{box}]"
        f" /Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R"
        f"{annots} >>"
    ).encode("ascii")


def _annot_object(link: _LinkRect) -> bytes:
    """Объект ссылки-аннотации: прямоугольник и адрес ``/URI`` (FR-02).

    По ней просмотрщик PDF делает координаты кликабельными: щелчок по подписи карты
    открывает Яндекс.Карты или OpenStreetMap. Адрес пишется строкой литералов — в
    адресах карт нет ни скобок, ни обратного слэша, а :func:`_pdf_string` экранирует
    их на всякий случай.
    """
    box = " ".join(_num(value) for value in (link.x0, link.y0, link.x1, link.y1))
    return (
        f"<< /Type /Annot /Subtype /Link /Rect [{box}] /Border [0 0 0]"
        f" /A << /S /URI /URI ({_pdf_string(link.url)}) >> >>"
    ).encode("ascii")


def _pdf_string(text: str) -> str:
    r"""Строка литералов PDF: ``\`` и скобки экранируются (ISO 32000-1, 7.3.4.2)."""
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _type0_object(name: str, cid_id: int, map_id: int) -> bytes:
    """Составной шрифт ``Identity-H``: код знака — CID, CID — номер глифа (Q17)."""
    return (
        f"<< /Type /Font /Subtype /Type0 /BaseFont /{name} /Encoding /Identity-H"
        f" /DescendantFonts [{cid_id} 0 R] /ToUnicode {map_id} 0 R >>"
    ).encode("ascii")


def _cid_object(name: str, desc_id: int, font: EmbeddedFont) -> bytes:
    """``CIDFontType2``: ширины знаков и карта ``/Identity`` — CID и есть номер глифа."""
    last = max(font.widths, default=0)
    widths = " ".join(str(font.widths.get(code, 0)) for code in range(last + 1))
    return (
        f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /{name}"
        " /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >>"
        f" /FontDescriptor {desc_id} 0 R /DW 1000 /W [0 [{widths}]] /CIDToGIDMap /Identity >>"
    ).encode("ascii")


def _descriptor_object(name: str, file_id: int, font: EmbeddedFont) -> bytes:
    """Описание шрифта: метрики, рамка и ссылка на вложенную программу ``FontFile2``."""
    box = " ".join(str(value) for value in font.bbox)
    return (
        f"<< /Type /FontDescriptor /FontName /{name} /Flags 32 /FontBBox [{box}]"
        f" /ItalicAngle 0 /Ascent {font.ascent} /Descent {font.descent}"
        f" /CapHeight {font.cap_height} /StemV 60 /FontFile2 {file_id} 0 R >>"
    ).encode("ascii")


def _stream(data: bytes, *, extra: str = "") -> bytes:
    """Поток PDF: содержимое жмётся ``zlib``, длина берётся у сжатых байт (7.3.8)."""
    packed = zlib.compress(data, 9)
    head = f"<< /Length {len(packed)}{extra} /Filter /FlateDecode >>\nstream\n"
    return head.encode("ascii") + packed + b"\nendstream"


def _assemble(objects: Sequence[bytes]) -> bytes:
    """Собрать файл: заголовок, объекты, перекрёстная таблица, ``startxref``, ``%%EOF``.

    Ни ``/Info``, ни ``/ID`` не пишутся: с текущим временем файл перестал бы
    совпадать байт в байт у двух одинаковых прогонов (NFR-8), а по ``md`` видно,
    что воспроизводимость здесь не украшение, а требование.
    """
    out = bytearray(PDF_HEADER + b"\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, payload in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode("ascii") + payload + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def _content(page: _Page, number: int, total: int, font: EmbeddedFont, report: Report) -> bytes:
    """Поток страницы: колонтитул, подвал, графика и строки отчёта — в этом порядке."""
    parts = [
        *_header(page, number, total, font, report),
        *_footer(font, report),
        *page.shapes,
        *(_line_op(line, font) for line in page.lines),
    ]
    return ("\n".join(parts) + "\n").encode("ascii")


def _text_op(
    text: str, x: float, y: float, size: float, shade: float, font: EmbeddedFont
) -> str:
    """Строка текста операторами PDF: серость, место, кегль и коды знаков ``Identity-H``.

    Коды шестнадцатеричные: в составном шрифте знак занимает два байта, и парсить
    их из строки литералов было бы нельзя (ISO 32000-1, 7.9.2.2).
    """
    codes = font.encode(text).hex().upper()
    return f"BT {shade:.2f} g /F1 {_num(size)} Tf {_num(x)} {_num(y)} Td <{codes}> Tj ET"


def _line_op(line: _Text, font: EmbeddedFont) -> str:
    """Строка отчёта операторами PDF: место, кегль и серость берутся у вёрстки."""
    return _text_op(line.text, line.x, line.y, line.size, line.shade, font)


def _header(
    page: _Page, number: int, total: int, font: EmbeddedFont, report: Report
) -> list[str]:
    """Колонтитул страницы: момент расчёта, водоём и номер (ICE-74).

    Водоём — тот, о котором говорит страница: счёт идёт от последнего заголовка
    локации, поэтому на «переходной» странице стоит тот, с которого она началась.
    """
    baseline = A4[1] - MARGIN_TOP - HEADER_HEIGHT + 4.0
    right = A4[0] - MARGIN_RIGHT
    moment = moment_pair(report.generated_at, report.common_timezone())
    pages_text = f"стр. {number} из {total}"
    ops = [
        _rule_ops(baseline - 4.0, right, shade="0.7 G"),
        _text_op(moment, MARGIN_LEFT, baseline, SMALL_SIZE, GRAY, font),
        _text_op(
            pages_text,
            right - font.width(pages_text, SMALL_SIZE),
            baseline,
            SMALL_SIZE,
            GRAY,
            font,
        ),
    ]
    if page.place:
        centered = (A4[0] - font.width(page.place, SMALL_SIZE)) / 2
        ops.append(_text_op(page.place, centered, baseline, SMALL_SIZE, GRAY, font))
    return ops


def _footer(font: EmbeddedFont, report: Report) -> list[str]:
    """Подвал страницы: дисклеймер FR-38 и сводка источников FR-37 (ICE-91).

    Оговорка печатается на каждой странице, а не только на последней: отчёт
    пересылают и печатают постранично, и страница без дисклеймера читается как
    обещание. Источники идут той же сводкой, что в консоли и ``md`` — одна
    подпись на источник с точками данных прогона, — потому что каждая страница
    должна назвать источник сама. Если строк не хватает, кегль подвала
    уменьшается, но текст не пропадает.
    """
    text = " ".join((DISCLAIMER, CORRIDOR_NOTE if _has_corridor(report) else ""))
    sources = "; ".join(report.source_summary)
    if sources:
        text = f"{text} Источники данных: {sources}"
    width = A4[0] - MARGIN_LEFT - MARGIN_RIGHT
    size = SMALL_SIZE
    lines = _wrap_text(text, font, size, width)
    while size > MIN_SIZE and len(lines) * size * LEADING > FOOTER_HEIGHT - 12.0:
        size *= 0.9
        lines = _wrap_text(text, font, size, width)
    ops = [_rule_ops(MARGIN_BOTTOM + FOOTER_HEIGHT - 2.0, A4[0] - MARGIN_RIGHT, shade="0.7 G")]
    y = MARGIN_BOTTOM + FOOTER_HEIGHT - 10.0
    for line in lines:
        ops.append(_text_op(line, MARGIN_LEFT, y, size, GRAY, font))
        y -= size * LEADING
    return ops


def _has_corridor(report: Report) -> bool:
    """Коридор пресетов посчитан хотя бы у одной локации (FR-40): оговорка нужна."""
    return any(item.corridor is not None for item in report.locations)


def page_count(data: bytes) -> int:
    """Число страниц файла: сколько объектов ``/Type /Page``, без ``/Pages``.

    Страницы собираются как обычные объекты (не в потоке), поэтому счёт по файлу
    остаётся самым простым способом поймать потерянную страницу в тестах (ICE-74).
    """
    return len(re.findall(rb"/Type\s*/Page(?![s])", data))


def stream_text(data: bytes) -> str:
    """Текст страниц из потоков: разжать ``zlib`` и перевести коды по ``ToUnicode``.

    Тесты этим и проверяют главное обещание кириллицы: подписи лежат в файле
    словами, а не ромбиками. Коды берутся из карты ``ToUnicode`` вложенного шрифта —
    если она не сошлась бы с содержимым, на месте знаков встали бы ``?``.
    """
    chars: dict[int, str] = {}
    streams: list[bytes] = []
    for packed in _STREAM.findall(data):
        try:
            body = zlib.decompress(packed)
        except zlib.error:
            body = packed
        if b"beginbfchar" in body:
            for code, value in _BFCHAR.findall(body):
                chars[int(code, 16)] = bytes.fromhex(value.decode("ascii")).decode("utf-16-be")
        if b"Tf" in body and b"Tj" in body:
            streams.append(body)
    shown: list[str] = []
    for body in streams:
        for item in _SHOW.findall(body):
            codes = item.decode("ascii")
            chunk = (int(codes[at : at + 4], 16) for at in range(0, len(codes), 4))
            shown.append("".join(chars.get(code, "?") for code in chunk))
    return " ".join(shown)

