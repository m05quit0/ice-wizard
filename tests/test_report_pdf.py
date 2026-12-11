"""Проверки отчёта в PDF: настоящий файл, страницы A4, кириллица и вложенный шрифт (ICE-74).

Формат проверяется как файл, а не как картинка: подпись ``%PDF``, метка ``%%EOF``, счёт
страниц по объектам ``/Type /Page``, лист A4 в ``/MediaBox`` и потоки после
``zlib.decompress``. Главное обещание Q17 — кириллица словами, а не ромбиками — читается
через карту ``ToUnicode``: :func:`~icewizard.report.pdf.stream_text` переводит коды страниц
обратно в текст, и в нём стоят имена водоёмов, подписи отчёта, дисклеймер FR-38 и
атрибуция FR-37. Отдельно проверяется, что знаков ``?`` на месте букв нет: они появились
бы, разойдись карта ``ToUnicode`` с содержимым страниц.

Ошибки шрифта — тоже часть обещания: нет файла или в шрифте нет кириллицы, значит
поднимается понятное ``FontError`` с путём и списком знаков (FR-35, код 2), а не страница
из пустых клеток. Для этого собирается подмножество из одной латиницы.

Ссылки карт (FR-02) проверяются как аннотации ``/Link`` с ``/URI``: щелчок по подписи
обязан открывать карту у просмотрщика, а адрес на странице читался бы мусором.

Вёрстка здесь не пересчитывается: страницы собирает :mod:`icewizard.report.pdf` из того же
текста ``md``, что отдаёт :func:`render_markdown` (P2), поэтому проверки идут по готовому
файлу — так, как его прочитает просмотрщик PDF.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from icewizard import __version__
from icewizard.models import PRESET_MODELS
from icewizard.models.base import IceState
from icewizard.providers import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import (
    DEFAULT_COMFORTABLE_ICE_M,
    RankingInput,
    RankingThresholds,
    rank_locations,
)
from icewizard.report import (
    CORRIDOR_NOTE,
    DISCLAIMER,
    DroppedLocation,
    LocationMeta,
    LocationReport,
    Report,
    build_chart,
    build_location_report,
    build_report,
    render,
    render_markdown,
    render_pdf,
)
from icewizard.report.pdf import (
    A4,
    BODY_SIZE,
    BULLET_INDENT,
    LINK_COLOR,
    MARGIN_LEFT,
    PDF_HEADER,
    SUB_INDENT,
    _charts,
    _fill,
    _Flow,
    _images,
    _plain,
    _table_scales,
    _wrap_offsets,
    _wrap_text,
    page_count,
    stream_text,
)
from icewizard.report.ranking_chart import ranking_tables
from icewizard.report.truetype import SUBSTITUTES, FontError, load_font, subset
from icewizard.snow import SnowParams
from icewizard.state import StateSeries, integrate

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
GENERATED = datetime(2025, 1, 5, 6, tzinfo=UTC)
ARCHIVE_HOURS = 48
FORECAST_HOURS = 96
MOSCOW = "Europe/Moscow"
ATTRIBUTION = "rp5.ru, станция ВМО 27612 — данные ООО «Расписание Погоды»"
FORECAST_ATTRIBUTION = "Open-Meteo.com — CC BY 4.0 (ссылка на источник обязательна)"
#: Короткая подпись архива (ICE-91) и сводка источников так, как их собирает конвейер:
#: та же лицензия, но без точки данных — точку называет сводка, а не подпись источника.
SOURCE_SHORT = "rp5.ru — данные ООО «Расписание Погоды»"
SOURCE_SUMMARY = f"{SOURCE_SHORT}; {FORECAST_ATTRIBUTION}"
INITIAL = "замер 2024-12-01 (9 см)"
POINT = "станция ВМО 27612"
#: Координаты водоёма теста (FR-02): с ними карточка даёт пункт «Координаты», а в нём —
#: ссылки на Яндекс.Карты и OpenStreetMap: их адреса уходят в аннотации ``/URI``.
#: Без координат пункта нет, поэтому проверкам ссылок нужен свой отчёт.
LAT = 56.20000
LON = 36.95000

#: Локации отчёта: их имена обязаны оказаться на страницах словами (FR-32).
PLACES: tuple[tuple[str, str], ...] = (
    ("senezh", "Озеро Сенеж"),
    ("ivan", "Иваньковское вдхр"),
    ("pirogovo", "Пироговское вдхр"),
    ("kazanka", "Озеро Казанка"),
    ("kavgolovskoe", "Кавголовское озеро"),
    ("engozero", "Энгозеро"),
)

#: Колонтитул страницы: по нему страницы и разделяются между собой (ICE-74).
_PAGE_BREAK = re.compile(r"стр\. \d+ из \d+")

#: Поток PDF по границам ``stream``/``endstream`` — та же разметка, что у писателя.
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)

#: Операторы графики по порядку: узор пунктира ``[5.00 5.00] 0 d`` (``[] 0 d`` — сплошная
#: линия) или штрих отрезка ``x0 y0 m x1 y1 l S`` — так писатель рисует и линии, и буквы вёрстки.
_CHART_OP = re.compile(
    rb"\[(?P<dash>[0-9. ]*)\] 0 d"
    rb"|(?P<x0>[0-9.\-]+) (?P<y0>[0-9.\-]+) m (?P<x1>[0-9.\-]+) (?P<y1>[0-9.\-]+) l S"
)

#: Короче этого штриха буква вёрстки графика не бывает: кегль 2 даёт 18 пикселей сцены,
#: а линии графика идут через всю дорожку — сотни пикселей (``chart.py``).
_SHORT_STROKE = 100.0

#: Постановка сцены на страницу: ``q <масштаб> 0 0 -<масштаб> <x> <y> cm`` … ``Q``
#: (``_chart_ops``). По блокам видно и число нарисованных графиков, и масштаб пикселей
#: сцены: внутри блока координаты — пиксели, уменьшенные ровно в ``масштаб`` раз.
_SCENE = re.compile(
    rb"q (?P<scale>[0-9.]+) 0 0 -[0-9.]+ [0-9.]+ [0-9.]+ cm\n(?P<block>.*?)\nQ",
    re.DOTALL,
)


@dataclass(frozen=True)
class _Case:
    """Локация отчёта: ряд для ранжирования и паспорт для страницы (FR-27, FR-32)."""

    location_id: str
    name: str
    h_ice_m: float = 0.10
    temp_c: float = -10.0
    hours: int = ARCHIVE_HOURS + FORECAST_HOURS
    #: Порог комфорта локации: он даёт строке пометку ``ice_below_comfortable``
    #: (FR-39) — без неё проверке раздела «Предупреждения» нечего было бы искать.
    comfortable_ice_m: float = DEFAULT_COMFORTABLE_ICE_M
    #: Средняя глубина водоёма (FR-02): по ней таблица мест попадает в свою группу
    #: (ICE-119); у всех локаций проверки она одна, поэтому таблица в отчёте одна.
    depth_m: float | None = 6.5
    #: Координаты водоёма (FR-02): с ними карточка печатает пункт «Координаты» со
    #: ссылками на карты. ``None`` — паспорт без записи конфига, и пункта нет (P7).
    lat: float | None = None
    lon: float | None = None

    def series(self) -> HourlySeries:
        """Часовой ряд от :data:`START`: ровный мороз, стык архива с прогнозом на 48 ч."""
        points = [
            HourlyPoint(
                time_utc=START + timedelta(hours=index),
                temp_c=self.temp_c,
                wind_ms=3.0,
                cloud_fraction=0.5,
            )
            for index in range(self.hours)
        ]
        return HourlySeries.from_points(
            points,
            source=ATTRIBUTION,
            kind=SeriesKind.MERGED,
            seams=(START + timedelta(hours=ARCHIVE_HOURS),),
        )

    def states(self) -> StateSeries:
        """Ряд состояний: та же модель и тот же старт, что у конвейера (1.8.D)."""
        return integrate(
            self.series().to_forcing(),
            model="energy",
            init_state=IceState(h_ice_m=self.h_ice_m),
            snow=SnowParams(),
        )

    def rank_input(self) -> RankingInput:
        """Вход ранжирования: ряд, состояния, пороги и начало прогноза (FR-26)."""
        return RankingInput(
            location_id=self.location_id,
            name=self.name,
            series=self.series(),
            states=self.states(),
            thresholds=RankingThresholds(comfortable_ice_m=self.comfortable_ice_m),
            forecast_from=START + timedelta(hours=ARCHIVE_HOURS),
            timezone=MOSCOW,
        )

    def meta(self) -> LocationMeta:
        """Паспорт локации: источник, точка, координаты, глубина, сводка, старт сезона."""
        return LocationMeta(
            location_id=self.location_id,
            name=self.name,
            timezone=MOSCOW,
            provider_id="rp5",
            provider_type="rp5",
            point=POINT,
            lat=self.lat,
            lon=self.lon,
            depth_m=self.depth_m,
            archive_attribution=ATTRIBUTION,
            forecast_attribution=FORECAST_ATTRIBUTION,
            source_summary=SOURCE_SUMMARY,
            initial_state=INITIAL,
        )


def _presets(case: _Case) -> dict[str, StateSeries]:
    """Ряды пресетов по тому же ряду и тому же старту: коридор — разница моделей (ICE-50)."""
    series = case.series()
    return {
        name: integrate(
            series.to_forcing(),
            model=name,
            init_state=IceState(h_ice_m=case.h_ice_m),
            snow=SnowParams(),
        )
        for name in PRESET_MODELS
    }


def _report(
    *,
    places: int = 3,
    corridor: bool = True,
    dropped: Sequence[DroppedLocation] = (),
    comfortable_ice_m: float = DEFAULT_COMFORTABLE_ICE_M,
    depths: Sequence[float | None] | None = None,
    coordinates: bool = False,
) -> Report:
    """Отчёт по нескольким локациям — так же, как его собирает конвейер (шаги 6 и 7).

    ``places`` берёт первые локации списка :data:`PLACES`, поэтому и короткий, и
    «длинный» отчёт собираются одним и тем же кодом: разница только в числе водоёмов.
    ``dropped`` — локации, по которым прогон не состоялся (ICE-83): строки у них нет.
    ``comfortable_ice_m`` — порог комфорта: тем же числом живут и строки, и шапка
    отчёта, поэтому поднятый порог даёт пометку и не расходится с «Порогами».
    ``depths`` — средние глубины локаций по порядку (:data:`PLACES`): по ним отчёт
    делится на таблицы мест (ICE-119), и разными глубинами проверяется, что мера
    таблиц одна (ICE-120).
    ``coordinates`` — координаты водоёма (:data:`LAT`, :data:`LON`) в паспортах
    локаций: с ними карточка печатает пункт «Координаты», а в нём — ссылки на карты
    (FR-02); без них пункта нет, и проверять ссылки было бы не на чем.
    """
    cases: list[_Case] = []
    for index, (location_id, name) in enumerate(PLACES[:places]):
        cases.append(
            _Case(
                location_id,
                name,
                h_ice_m=0.10 - 0.01 * index,
                temp_c=-8.0 - index,
                comfortable_ice_m=comfortable_ice_m,
                depth_m=6.5 if depths is None else depths[index],
                lat=LAT if coordinates else None,
                lon=LON if coordinates else None,
            )
        )
    inputs = [case.rank_input() for case in cases]
    ranking = rank_locations(inputs)
    by_id = {item.location_id: item for item in inputs}
    details: dict[str, LocationReport] = {}
    for entry in ranking.entries:
        case = next(item for item in cases if item.location_id == entry.location_id)
        item = by_id[entry.location_id]
        details[entry.location_id] = build_location_report(
            case.meta(),
            series=item.series,
            states=item.states,
            entry=entry,
            forecast_from=item.forecast_from,
            corridor_states=_presets(case) if corridor else None,
        )
    return build_report(
        generated_at=GENERATED,
        model="energy",
        step_seconds=3600.0,
        ranking=ranking,
        thresholds=RankingThresholds(comfortable_ice_m=comfortable_ice_m),
        details=details,
        model_params={"h_bulk_w_m2k": 2.0},
        dropped=dropped,
    )


def _empty_report() -> Report:
    """Отчёт без локаций: страница всё равно обязана быть читаемой и с дисклеймером."""
    return Report(
        generated_at=GENERATED,
        model="energy",
        step_seconds=3600.0,
        thresholds=RankingThresholds(),
        locations=(),
    )


# --- Разбор готового файла ------------------------------------------------------


def _skeleton(data: bytes) -> bytes:
    """Файл без потоков: словари объектов, перекрёстная таблица и метка конца.

    Слова ищутся здесь, а не в сырых байтах: в сжатом потоке случайно может встретиться
    любая последовательность, и проверка «слова нет» стала бы лотереей.
    """
    return _STREAM.sub(b"", data)


def _unpacked(data: bytes) -> tuple[bytes, ...]:
    """Разжатые потоки файла: в них видно текст и графику, а не сжатые байты."""
    return tuple(zlib.decompress(part) for part in _STREAM.findall(data))


def _page_texts(data: bytes) -> tuple[str, ...]:
    """Текст по страницам: границей служит колонтитул следующей страницы.

    В колонтитуле идут момент расчёта, номер страницы и водоём, а за ними — дисклеймер,
    атрибуция и текст самой страницы (см. ``_content``), поэтому кусок после ``N``-го
    колонтитула и есть ``N``-я страница.
    """
    return tuple(_PAGE_BREAK.split(stream_text(data))[1:])


def _system_font() -> str:
    """Путь годного системного шрифта — тот же, что найдёт и сам рендер (ICE-74, Q17)."""
    try:
        return str(load_font().path)
    except FontError:  # в системе нет TrueType с кириллицей — проверять нечего
        pytest.skip("в системе нет TrueType-шрифта с кириллицей")


# --- Файл: подпись, страницы A4 и метка конца (ICE-74, FR-30) --------------------


def test_pdf_is_a_real_file_with_pages() -> None:
    """Файл — настоящий PDF: подпись, каталог, страницы и метка конца (ICE-74)."""
    data = render_pdf(_report())
    total = page_count(data)
    skeleton = _skeleton(data)
    assert data.startswith(PDF_HEADER)
    assert data.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in skeleton and b"/Type /Pages" in skeleton
    assert b"startxref" in skeleton
    assert total >= 2  # отчёт по трём локациям на одну страницу не влезает
    assert f"/Count {total}".encode("ascii") in skeleton  # счёт /Pages сходится
    assert len(_page_texts(data)) == total


def test_two_runs_give_the_same_bytes() -> None:
    """Ни времени сборки, ни идентификатора: два прогона одного отчёта совпадают (NFR-8)."""
    report = _report()
    data = render_pdf(report)
    assert render_pdf(report) == data
    skeleton = _skeleton(data)
    assert b"/Info" not in skeleton and b"/ID" not in skeleton


def test_render_gives_bytes_for_pdf() -> None:
    """``render(format="pdf")`` отдаёт байты: файл пишется в ``wb`` без перекодировок (FR-30)."""
    report = _report(places=1)
    font = _system_font()
    data = render(report, format="pdf", font=font)
    assert isinstance(data, bytes)
    assert data.startswith(PDF_HEADER)
    assert data == render_pdf(report, font=font)


def test_every_page_is_a4_with_header_and_footer() -> None:
    """Страницы A4, а колонтитул и подвал — на каждой: дисклеймер FR-38 постранично."""
    data = render_pdf(_report())
    total = page_count(data)
    pages = _page_texts(data)
    assert data.count(b"/MediaBox [0 0 595.28 841.89]") == total
    assert len(pages) == total
    assert _PAGE_BREAK.findall(stream_text(data)) == [
        f"стр. {number} из {total}" for number in range(1, total + 1)
    ]
    # Оговорка FR-38 и сводка источников FR-37 стоят на каждой странице, а не только
    # на последней. Источники — сводкой прогона (ICE-91): одна подпись на источник
    # с точками данных, иначе лицензия повторялась бы в карточке каждого водоёма.
    opening = " ".join(DISCLAIMER.split()[:6])
    with_corridor = CORRIDOR_NOTE.split()[0]
    for page in pages:
        assert opening in page
        assert "rp5.ru" in page
        assert f"Источники данных: {SOURCE_SUMMARY} (точки данных: {POINT})" in page
        assert ATTRIBUTION not in page  # полной подписи с точкой внутри подписи нет
        assert with_corridor in page  # коридор посчитан, оговорка Q7 обязательна
    names = [name for _, name in PLACES[:3]]
    text = stream_text(data)
    for name in names:
        assert name in text


def test_empty_report_still_has_a_page() -> None:
    """Локаций нет — страница всё равно собирается: подписи и дисклеймер на месте (P7)."""
    data = render_pdf(_empty_report())
    assert page_count(data) == 1
    text = stream_text(data)
    assert "?" not in text  # ни одного знака без карты ToUnicode
    assert DISCLAIMER.split()[0] in text


def _unmarked(text: str) -> str:
    """Текст ``md`` без разметки — в том виде, в каком его печатает PDF (``_plain``).

    Сравнивать форматы можно только в одном виде: ``md`` несёт ``**`` и обратные
    кавычки, а на странице их нет — PDF снимает разметку перед вёрсткой.
    """
    return text.replace("**", "").replace("`", "")


def test_pages_hold_the_same_report_as_markdown() -> None:
    """Содержимое — тот же отчёт, что ``md``: заголовки локаций те же слова (FR-32, P2)."""
    report = _report(places=2)
    text = stream_text(render_pdf(report))
    headings = [
        _unmarked(line[4:])
        for line in render_markdown(report).splitlines()
        if line.startswith("### ")
    ]
    assert headings
    for heading in headings:
        assert heading in text


def test_head_names_the_build() -> None:
    """Шапка называет сборку и на странице: PDF верстает тот же ``md`` (FR-32, P2).

    Число приходит из ``__version__`` — того же, что печатает ``--version``, — и стоит
    пунктом возле модели: отпечатанный и пересланный документ говорит, чем он посчитан.
    Байт в байт при этом ничего не теряется: число — константа сборки, а не время её
    сборки, и два прогона одной сборки по-прежнему совпадают (NFR-8).
    """
    report = _report(places=1)
    assert f"Сборка: {__version__}" in _unmarked(render_markdown(report))
    assert f"Сборка: {__version__}" in stream_text(render_pdf(report))


def test_pdf_prints_locations_that_did_not_get_data() -> None:
    """Выпавшая локация названа и на странице: PDF печатает тот же отчёт, что ``md`` (FR-32).

    Страница режется переносами, поэтому фраза сравнивается без пробелов: слова
    остаются целыми, а где именно строка переломилась — дело вёрстки.
    """
    report = _report(
        places=1,
        dropped=(DroppedLocation("gone", "Озеро Пропавшее", "станция не отдала наблюдений"),),
    )
    text = stream_text(render_pdf(report))
    assert "НЕ ВОШЛИ В ОТЧЁТ" in text
    squashed = "".join(text.split())
    assert "ОзероПропавшее(gone)—станциянеотдаланаблюдений" in squashed
    # В обычном отчёте раздела нет: пустой список выпавших печатать нечего (P7).
    assert "НЕ ВОШЛИ В ОТЧЁТ" not in stream_text(render_pdf(_report(places=1)))


def test_pdf_has_no_warning_section() -> None:
    """Раздела «Предупреждения» на странице нет: пометка стоит пунктом карточки (ICE-117).

    ``pdf`` печатает тот же ``md`` (P2), поэтому проверяются оба: сводки на прогон
    нет ни в тексте, ни на страницах, а сам повод читается в карточке того
    водоёма, чьих чисел он касается.
    """
    report = _report(places=1, comfortable_ice_m=0.60)
    assert report.warning_lines  # без пометки искать в отчёте было бы нечего
    assert "## Предупреждения" not in render_markdown(report)
    text = stream_text(render_pdf(report))
    assert "Предупреждения" not in text
    assert "Предупреждение:" in text


def test_table_separator_is_not_printed_as_data() -> None:
    """Строка разметки ``|---|`` задаёт шапку таблицы, а не строку данных (1.10)."""
    text = stream_text(render_pdf(_report(places=1)))
    # Ячейка разделителя — сплошные дефисы с двоеточием по краю; в данных таких
    # заборов нет, а вот строка разметки в тексте отчёта выглядела бы именно так.
    assert not re.search(r"-{3,}", text)
    assert not re.search(r"[-:]{4,}", text)


def test_nested_bullet_keeps_its_indent() -> None:
    """Подпункт списка вёрстки — с отступом: замеры карточки не сливаются с фактами (1.10).

    ``md`` отступает вложенный список пробелами (хроника замеров — один пункт
    «Замеры» со списком), и разбор читает этот отступ, а не снимает его вместе с
    разметкой: иначе подпункты встали бы на один уровень с фактами карточки, и
    список замеров читался бы как ещё несколько фактов водоёма.
    """
    markdown = (
        "- **Замеры:**\n"
        "  - 2026-11-24 09:00 MSK — снег 2.0 см, лёд 6.0 см\n"
        "- **Данные:** 168 ч, покрытие 100%\n"
    )
    # Шрифт собирается под тот же текст без разметки: вёрстка кодирует знаки из
    # подмножества, и знака, которого в нём нет, она не выдумывает (Q17).
    font = subset(load_font(_system_font()), " ".join(_plain(markdown).split()))
    flow = _Flow(font)
    _fill(flow, markdown, {})
    group, measurement, fact = flow.pages[0].lines
    assert group.text == "- Замеры:"
    assert group.x == MARGIN_LEFT + BULLET_INDENT
    assert measurement.text == "- 2026-11-24 09:00 MSK — снег 2.0 см, лёд 6.0 см"
    assert measurement.x == group.x + SUB_INDENT
    # Факт карточки стоит на уровне пункта: отступ получил подпункт, а не всё после него.
    assert fact.text == "- Данные: 168 ч, покрытие 100%"
    assert fact.x == group.x


def test_charts_are_drawn_as_vectors() -> None:
    """Графики ICE-73 в PDF векторные: ни картинок, ни форм в файле нет (FR-30)."""
    report = _report(places=1)
    assert build_chart(report.locations[0]) is not None
    data = render_pdf(report)
    body = b"\n".join(_unpacked(data))
    assert b"/Image" not in data and b"/XObject" not in data
    assert re.search(rb"q [0-9.]+ 0 0 -[0-9.]+ ", body)  # сцена перевёрнута по y
    assert b" re f" in body  # заливки графика на месте


def _dashed_strokes(body: bytes) -> tuple[int, int]:
    """Пунктирные штрихи файла: сколько их и сколько из них короче буквы (в пикселях сцены).

    Сцена ставится на страницу со своим масштабом, поэтому мерить штрихи можно
    только в её пикселях: у таблицы мест масштаб втрое меньше, чем у графика
    водоёма, и тамошний пунктир суток был бы «короче буквы» в пунктах страницы.
    """
    dashed = 0
    letters = 0
    for scene in _SCENE.finditer(body):
        scale = float(scene["scale"])
        dash = b""
        for found in _CHART_OP.finditer(scene["block"]):
            if (pattern := found.group("dash")) is not None:
                dash = pattern.strip()
                continue
            if not dash:  # штрих под сплошным узором: линии графика и сброс перед буквами
                continue
            dashed += 1
            x0, y0, x1, y1 = (float(found.group(name)) for name in ("x0", "y0", "x1", "y1"))
            if max(abs(x1 - x0), abs(y1 - y0)) / scale < _SHORT_STROKE:
                letters += 1
    return dashed, letters


def test_chart_labels_are_not_printed_dashed() -> None:
    """Узор ``d`` не наследуется подписями: буквы печатаются сплошными (ICE-78, FR-30).

    ``d`` — состояние потока, а не свойство фигуры: подпись, нарисованная после
    пунктирной линии (ноль градусов, пороги, стык прогноза), выходила наполовину
    неотпечатанной — как будто чернила кончились, — хотя в PNG та же подпись была
    целой. Проверка идёт по готовому файлу: штрихи при непустом узоре обязаны быть
    линиями графика, а не буквами вёрстки.
    """
    body = b"\n".join(_unpacked(render_pdf(_report(places=2))))
    dashed, letters = _dashed_strokes(body)
    assert dashed  # пунктир остался пунктиром: стык прогноза на графиках и сутки расчёта
    assert letters == 0  # а букв под унаследованным узором нет ни одной


def test_rating_image_is_drawn_where_markdown_links_it() -> None:
    """Рейтинг приходит в PDF картинками мест, разделом «Рейтинг» (ICE-80, FR-30).

    ``md`` ставит ссылку на ``ranking-<группа>.png`` в разделе «Рейтинг», а писатель
    рисует на месте ссылки ту же сцену, что уходит в ``png``: картинок в PDF нет (P2).
    Сцен ровно столько, сколько ссылок — по одной на водоём и по одной на таблицу мест;
    для готового графика подписи-заглушки не бывает, иначе читатель видел бы имя файла
    вместо таблицы. Таблиц мест в PDF нет: рейтинг печатается один раз.
    """
    report = _report(places=2)
    tables = ranking_tables(report)
    assert tables  # у локаций проверки есть группа и сутки
    data = render_pdf(report)
    body = b"\n".join(_unpacked(data))
    for table in tables:
        assert table.file_name.encode("ascii") not in body  # ссылка стала графикой
    assert len(_SCENE.findall(body)) == len(report.locations) + len(tables)  # водоёмы и рейтинг
    text = stream_text(data)
    assert "Рейтинг" in text  # заголовок раздела ``md`` напечатан
    assert "Рейтинг: места водоёмов по суткам" not in text  # а подписи вместо графика нет
    assert "Лёд сегодня, см" not in text  # и таблицы мест рядом с картинкой нет


def test_ranking_scene_is_the_one_the_png_gets() -> None:
    """Сцены мест в PDF — те же, что уходят в ``png``, и ссылки ведут на них (ICE-79, P2).

    Вёрстка одна на оба вывода: PDF рисует ровно те сцены, что собрал
    :func:`ranking_tables`, и достаёт их из ``_charts`` по именам файлов. Ссылка ``md``
    адресуется ключом группы (``ranking-medium``), а не ``location_id``: иначе картинка
    мест искала бы локацию с таким именем.
    """
    report = _report(places=2)
    scenes = _charts(report)
    tables = ranking_tables(report)
    assert tables
    for table in tables:
        assert scenes[table.file_name] == table.chart
    images = _images(report, scenes)
    for table in tables:
        assert images[table.key] == table.file_name
    assert set(images.values()) == set(scenes)  # у каждой сцены есть своя ссылка


def test_ranking_tables_are_drawn_with_one_scale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Таблицы мест в PDF вписаны одним масштабом: мера у них одна (ICE-120).

    Сцена вписывается в лист по меньшей из сторон, а таблицы одного отчёта одной ширины и
    разной высоты — строк в группах разное число. Своим масштабом высокая сжалась бы
    сильнее, и рядом с низкой читалась бы мельче, хотя мера у листов одна. Подписей под
    таблицей у картинки нет (ICE-121), и лист её стал коротким: на настоящем пределе
    высоты (:data:`~icewizard.report.pdf.CHART_HEIGHT`) таблицы держит ширина, и своим
    масштабом они вписались бы точно так же. Поэтому предел здесь уронен — тогда высоту
    высокой таблицы лист не вмещает, и её собственный масштаб меньше. Общий масштаб виден
    и по сценам (:func:`_table_scales`), и по готовому файлу.
    """
    report = _report(places=5, depths=(4.0, 4.0, 4.0, 4.0, 40.0))
    tables = ranking_tables(report)
    assert len(tables) > 1  # глубины разошлись по группам: таблиц в отчёте две
    scenes = _charts(report)
    flow = _Flow(subset(load_font(_system_font()), "таблица мест рейтинг группа"))
    # Предел высоты — ниже высокой таблицы (316 пикселей), но выше низкой (196).
    monkeypatch.setattr("icewizard.report.pdf.CHART_HEIGHT", 150.0)
    fits = {table.file_name: flow.fit(table.chart) for table in tables}
    assert len(set(fits.values())) > 1  # своим масштабом таблицы вписались бы по-разному
    scales = _table_scales(flow, scenes)
    shared = min(fits.values())
    assert set(scales) == set(fits)  # масштаб выдан каждой таблице отчёта
    assert set(scales.values()) == {shared}  # и он у них один — самый тесный из их
    # И в готовом файле: блоков с этим масштабом ровно столько, сколько таблиц. Масштаб
    # написан в потоке с двумя знаками (``_num``), поэтому сверка идёт по этой записи.
    body = b"\n".join(_unpacked(render_pdf(report)))
    written = round(shared, 2)
    drawn = [float(match["scale"]) for match in _SCENE.finditer(body)]
    assert sum(1 for scale in drawn if abs(scale - written) < 1e-9) == len(tables)


def test_streams_are_deflated_and_numbers_are_plain() -> None:
    """Потоки жмутся ``zlib``, а числа в них пишутся без экспоненты (ICE-74, 7.3.8)."""
    data = render_pdf(_report(places=1))
    streams = _unpacked(data)
    assert len(streams) == len(_STREAM.findall(data)) == data.count(b"/Filter /FlateDecode")
    content = [part for part in streams if b"Tj" in part]
    assert content  # потоки страниц различимы по операторам текста
    assert len(content) == page_count(data)
    for part in content:
        assert not re.search(rb"[0-9]e[-+][0-9]", part)


# --- Ссылки карт: координаты кликабельны (FR-02) --------------------------------


def test_coordinates_are_clickable_map_links() -> None:
    """Координаты в PDF ведут на карты: подписи ссылок и аннотации ``/URI`` (FR-02).

    Щелчок по подписи открывает карту у просмотрщика, а не заставляет искать адрес
    глазами в тексте: ссылка живёт аннотацией ``/Link`` с ``/URI``, которую
    просмотрщик находит по ``/Annots`` страницы. Печатается при этом одна подпись, а
    адрес уходит в аннотацию — длинный адрес посреди карточки читался бы мусором, а
    выжившая разметка ``md`` выглядела бы опечаткой.
    """
    report = _report(places=1, coordinates=True)
    data = render_pdf(report)
    text = stream_text(data)
    assert "Яндекс.Карты" in text
    assert "OpenStreetMap" in text
    assert "http" not in text  # адрес не печатается: он живёт в аннотации
    assert "](" not in text  # и разметки ссылок на странице тоже нет
    # Две ссылки пункта — две аннотации, и обе приписаны странице: локация в отчёте одна.
    assert data.count(b"/Subtype /Link") == 2
    assert data.count(b"/Annots [") == 1
    yandex = f"https://yandex.ru/maps/?pt={LON:.5f},{LAT:.5f}&z=15&l=map"
    osm = (
        f"https://www.openstreetmap.org/?mlat={LAT:.5f}&mlon={LON:.5f}"
        f"#map=15/{LAT:.5f}/{LON:.5f}"
    )
    assert f"/URI ({yandex})".encode("ascii") in data
    assert f"/URI ({osm})".encode("ascii") in data
    # Область щелчка целиком на листе: за краем страницы ссылка была бы не кликабельна.
    rects = re.findall(rb"/Rect \[([0-9. \-]+)\]", data)
    assert len(rects) == 2
    for rect in rects:
        x0, y0, x1, y1 = (float(value) for value in rect.decode("ascii").split())
        assert 0.0 < x0 < x1 < A4[0]
        assert 0.0 < y0 < y1 < A4[1]
    # Подчёркивание подписи — цветом ссылки: текст отличим от обычной подписи карточки.
    assert LINK_COLOR.encode("ascii") in b"\n".join(_unpacked(data))


def test_coordinates_without_map_links_are_not_invented() -> None:
    """Паспорт без координат: пункта нет, значит нет и аннотаций ссылок (P7).

    Пустая подпись ссылки была бы хуже её отсутствия: щелчок открывал бы карту
    «нигде», а карточка обещала бы то, чего в паспорте не было.
    """
    data = render_pdf(_report(places=1))
    assert b"/Subtype /Link" not in data
    assert b"/Annots [" not in data


def test_wrap_offsets_point_at_the_start_of_each_line() -> None:
    """``_wrap_offsets``: смещение строки — место её первого знака в абзаце (FR-02).

    Границы ссылок заданы в знаках абзаца, поэтому подчёркивание находит их по
    смещению строки: ошибись оно хотя бы на знак — и подчёркивание уехало бы на
    соседнее слово, а щелчок открывал бы карту не там. Заодно проверяется, что
    перенос остался прежним: строки совпадают с :func:`_wrap_text`, которым
    набирается подвал страницы.
    """
    text = "Координаты: 56.20000, 36.95000 — Яндекс.Карты, OpenStreetMap"
    font = subset(load_font(_system_font()), text)
    size = BODY_SIZE
    # Предел ширины — по первое тире: на нём строка рвётся, и знаков в ней меньше,
    # чем в абзаце, поэтому смещение второй строки не ноль.
    width = font.width("Координаты: 56.20000, 36.95000 —", size)
    lines = _wrap_offsets(text, font, size, width)
    assert len(lines) > 1  # абзац переносится, иначе проверять было бы нечего
    assert [line for line, _start in lines] == _wrap_text(text, font, size, width)
    assert lines[0][1] == 0  # первая строка начинается с начала абзаца
    for line, start in lines:
        assert text[start : start + len(line)] == line


# --- Шрифт: подмножество, карта ``ToUnicode`` и вложенная программа (Q17) -------


def test_font_is_embedded_as_a_subset() -> None:
    """Шрифт вложен подмножеством: ``FontFile2``, тег ``ICEWIZ+`` и карта ``ToUnicode``."""
    font = load_font(_system_font())
    data = render_pdf(_report(places=1))
    skeleton = _skeleton(data)
    assert data.count(b"/FontFile2") == 1 and data.count(b"/ToUnicode") == 1
    assert b"/Subtype /Type0" in skeleton and b"/Subtype /CIDFontType2" in skeleton
    assert b"/Encoding /Identity-H" in skeleton and b"/CIDToGIDMap /Identity" in skeleton
    assert f"/BaseFont /{font.base_font()}".encode("ascii") in skeleton
    programs = [
        part for part in _unpacked(data) if part[:4] == b"\x00\x01\x00\x00" and b"glyf" in part
    ]
    assert len(programs) == 1  # вложена одна программа, и это настоящий TrueType


def test_font_from_config_path_reaches_the_file() -> None:
    """``delivery.file.font`` доходит до файла: в PDF стоит именно этот шрифт (ICE-74)."""
    path = _system_font()
    name = load_font(path).base_font()
    data = render_pdf(_report(places=1), font=path)
    assert f"/BaseFont /{name}".encode("ascii") in data
    assert name.startswith("ICEWIZ+")  # тег подмножества из ISO 32000-1, 9.6.4


def test_to_unicode_map_leads_to_cyrillic() -> None:
    """Карта ``ToUnicode`` ведёт к русским буквам: текст из PDF читается словами (Q17)."""
    body = b"\n".join(_unpacked(render_pdf(_report(places=1))))
    pairs = re.findall(rb"<([0-9A-F]{4})> <([0-9A-F]{4})>", body)
    assert pairs
    letters = {bytes.fromhex(value.decode("ascii")).decode("utf-16-be") for _, value in pairs}
    assert set(PLACES[0][1]) <= letters  # имя водоёма на странице есть по буквам
    codes = [code for code, _ in pairs]
    assert len(codes) == len(set(codes))  # у знака подмножества ровно один код


def test_system_font_covers_the_report_text() -> None:
    """Системный шрифт знает все знаки отчёта или имеет им двойника (Q17, P7)."""
    face = load_font(_system_font())
    missing = [
        char for char in face.missing(render_markdown(_report(places=1))) if char.isprintable()
    ]
    assert [char for char in missing if char not in SUBSTITUTES] == []


def test_missing_font_file_is_a_clear_error(tmp_path: Path) -> None:
    """Файла шрифта нет — понятная ошибка с путём, а не страница из пустых клеток (FR-35)."""
    missing = tmp_path / "нет-такого.ttf"
    with pytest.raises(FontError, match="не найден"):
        render_pdf(_report(places=1), font=missing)


def test_font_without_cyrillic_is_rejected(tmp_path: Path) -> None:
    """Шрифт без кириллицы отвергается: отчёт не превращается в пустые клетки (Q17)."""
    program = subset(load_font(_system_font()), "Ice report 2025").program
    latin = tmp_path / "latin-only.ttf"
    latin.write_bytes(program)
    with pytest.raises(FontError, match="кириллиц"):
        render_pdf(_report(places=1), font=latin)
