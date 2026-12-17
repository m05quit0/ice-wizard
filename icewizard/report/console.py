"""Консольный отчёт (формат 1.10) и общая таблица рейтинга.

Содержимое — то же, что в ``md``-файле (FR-30), но рассчитанное на взгляд в
терминале: шапка прогона, таблица рейтинга с толщиной «сегодня» и по суткам,
раздел «Замеры» с хроникой полевых замеров (1.6), раздел «НЕТ ДАННЫХ» — водоёмы,
по которым считать нечего, — пометки о пригодности FR-25/FR-39 и подвал
с дисклеймером FR-38 и источниками данных FR-37.
Раздел «Предупреждения» (ICE-117) печатает только консоль: карточек водоёмов у
неё нет, а в столбце «Статус» стоит лишь первая пометка короткой подписью — без
раздела повод остался бы без числа и порога. В ``md``/``pdf`` тот же повод стоит
пунктом карточки своего водоёма.
Источники называются один раз, в подвале (ICE-91):
сводка идёт строкой «имя источника — лицензия и условия (точки данных: …)» —
точку выбирает локация (FR-03), поэтому в подписи источника она повторялась бы
столько раз, сколько водоёмов в прогоне. Таблица выравнивается по фактической
ширине ячеек: длинные названия водоёмов не ломают столбцы, а ``--quiet``
(FR-33) просто не печатает результат.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date

from .. import __version__
from .model import DASH, LocationReport, Report, cm_text, cm_value, moment_pair, thresholds_line
from .texts import DISCLAIMER, status_label

__all__ = ["day_cells", "day_days", "day_labels", "render_console", "render_table", "table_rows"]

#: Разделитель столбцов в консольной таблице: два пробела, как в примере 1.10.
COLUMN_GAP = "  "


def day_days(report: Report) -> tuple[date, ...]:
    """Сутки, которые показывает таблица: самый полный набор из строк отчёта.

    Ранжирование даёт каждой локации свои сутки окна (``h_ice_daily_m``); для
    таблицы нужен один набор столбцов. Берётся самый длинный — он же самый
    информативный, — а недостающие значения строк выводятся прочерком (P7).
    """
    daily = max((item.entry.h_ice_daily_m for item in report.locations), key=len, default=())
    return tuple(day for day, _ in daily)


def day_labels(days: Sequence[date]) -> tuple[str, ...]:
    """Подписи столбцов суток: ``+1`` — первые сутки окна, ``+7`` — седьмые (1.10).

    Отсчёт идёт от первых суток окна: «Лёд сегодня» — последний час архива, а
    ``+N`` — полдень N-х суток прогноза. Даты целиком есть в ``md``/``csv``/``json``,
    поэтому подпись может быть короткой.
    """
    if not days:
        return ()
    base = days[0]
    return tuple(f"+{(day - base).days + 1}" for day in days)


def day_cells(item: LocationReport, days: Sequence[date]) -> tuple[str, ...]:
    """Толщина льда локации по столбцам таблицы; ``None`` в ряду — прочерк (P7)."""
    cells: list[str] = []
    for day in days:
        value = item.entry.ice_on(day)
        cells.append(DASH if value is None else cm_value(value))
    return tuple(cells)


def table_rows(report: Report, days: Sequence[date]) -> tuple[tuple[str, ...], ...]:
    """Строки таблицы «# / Водоём / Лёд сегодня / +N / Снег / Статус» (1.10, FR-27).

    «Лёд сегодня» — толщина на конец архива (:attr:`RankingEntry.h_ice_start_m`),
    а ``+N`` — толщина на полдень N-х суток окна: в примере 1.10 столбцы от
    «сегодня» растут. Нет толщины на начало окна — прочерк, а не ноль (P7).
    """
    rows: list[tuple[str, ...]] = []
    for item in report.locations:
        entry = item.entry
        known = entry.target_time is not None
        daily = (DASH,) * len(days) if not known else day_cells(item, days)
        today = DASH if entry.h_ice_start_m is None else f"{cm_value(entry.h_ice_start_m)} см"
        rows.append(
            (
                item.rank_text,
                item.name,
                today,
                *daily,
                cm_text(entry.h_snow_m) if known else DASH,
                status_label(entry),
            )
        )
    return tuple(rows)


def render_table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """Выровнять таблицу по столбцам: числа справа, тексты слева (1.10).

    Ширина столбца — по самой широкой ячейке, включая заголовок: так таблица не
    разъезжается на кириллических названиях и длинных статусах.
    """
    body = [tuple(row) for row in rows]
    widths = [len(cell) for cell in header]
    for row in body:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], len(cell))
    align_right = _right_aligned(len(header))
    lines = [_line(header, widths, align_right)]
    lines.extend(_line(row, widths, align_right) for row in body)
    return "\n".join(lines)


def _right_aligned(columns: int) -> tuple[bool, ...]:
    """Какие столбцы прижимаются вправо: место, толщина, сутки и снег (1.10)."""
    return tuple(index == 0 or 2 <= index < columns - 1 for index in range(columns))


def _line(cells: Sequence[str], widths: Sequence[int], align_right: Sequence[bool]) -> str:
    """Собрать строку таблицы по ширинам столбцов."""
    parts: list[str] = []
    for index, cell in enumerate(cells):
        width = widths[index] if index < len(widths) else len(cell)
        parts.append(cell.rjust(width) if align_right[index] else cell.ljust(width))
    return COLUMN_GAP.join(parts).rstrip()


def render_console(report: Report) -> str:
    """Отчёт для консоли: шапка, таблица, замеры, нет данных, пометки, дисклеймер.

    Возвращается текст с завершающим переводом строки: его печатает консоль, а
    тот же отчёт (в виде ``md``) пишется в файл (FR-30).
    """
    blocks = [_header(report), _rating(report)]
    measurements = _measurements(report)
    if measurements:
        blocks.append(measurements)
    no_data = _no_data(report)
    if no_data:
        blocks.append(no_data)
    warnings = _warnings(report)
    if warnings:
        blocks.append(warnings)
    blocks.append(_footer(report))
    return "\n\n".join(blocks) + "\n"


def _header(report: Report) -> str:
    """Шапка прогона: сборка, момент расчёта, модель, шаг и пороги (FR-32).

    Сборка стоит при имени продукта («ice-wizard 1 | …»): отчёт отчуждают —
    печатают, пересылают и хранят, — и по шапке видно, какой сборкой он посчитан.
    Число берётся из :data:`icewizard.__version__`, а не из настроек прогона: это
    не факт локации и не ключ конфига, а имя самой сборки, а настроек вёрстка не
    знает (P2). Источников здесь нет: их называет подвал, и по одному разу
    (ICE-91) — сводка с точками данных прогона. Целевого дня в шапке тоже нет:
    цель — полдень ближайших суток (FR-24), и называть нечего.
    """
    tz_name = report.common_timezone()
    lines = [
        " | ".join(
            (
                f"ice-wizard {__version__}",
                f"расчёт: {moment_pair(report.generated_at, tz_name)}",
                f"модель: {report.model}",
                f"шаг: {_step_text(report)}",
            )
        ),
        _limits(report),
    ]
    start = _common_initial_state(report)
    if start:
        lines.append(f"Старт: {start}")
    return "\n".join(line for line in lines if line)


def _step_text(report: Report) -> str:
    """Шаг расчёта: ``1 ч`` или ``0.5 ч`` — без хвостового нуля."""
    return f"{report.step_hours:g} ч"


def _sources(report: Report) -> str:
    """Строка источников: сводка отчёта — одна подпись на источник (FR-37, ICE-91).

    Пусто — источников в отчёте нет (ни одна локация не назвала источник):
    пустой подписи в подвале не бывает (P7).
    """
    summary = report.source_summary
    return "" if not summary else "Источники данных: " + "; ".join(summary)


def _limits(report: Report) -> str:
    """Строка порогов и целевого окна (FR-39, FR-23)."""
    limits = f"Пороги: {thresholds_line(report.thresholds)}"
    window = report.window_text()
    return limits if window is None else f"{limits} | окно: {window}"


def _common_initial_state(report: Report) -> str:
    """Общее происхождение начального состояния; пусто — у локаций оно разное."""
    states = {item.meta.initial_state for item in report.locations if item.meta.initial_state}
    return states.pop() if len(states) == 1 else ""


def _rating(report: Report) -> str:
    """Таблица рейтинга: строки без данных стоят в ней тоже, места у них нет (1.10)."""
    days = day_days(report)
    header = ("#", "Водоём", "Лёд сегодня", *day_labels(days), "Снег", "Статус")
    return render_table(header, table_rows(report, days))


def _measurements(report: Report) -> str:
    """Раздел «Замеры»: хроника полевых замеров по локациям (1.6, 1.10).

    Замеры называются все, а не только задавший старт (P7): по списку видно, чем
    ряд подтверждён и чего в нём не хватает. Замеров нет — раздела нет: пустая
    строка сказала бы «замеров не было», а это уже сказано таблицей.
    """
    lines = report.measurement_lines
    if not lines:
        return ""
    return "\n".join(["Замеры:", *(f"  - {line}" for line in lines)])


def _no_data(report: Report) -> str:
    """Раздел «НЕТ ДАННЫХ»: локация и причина, по которой места нет (FR-25, 1.10)."""
    if not report.excluded:
        return ""
    return "\n".join(["НЕТ ДАННЫХ:", *(f"  - {line}" for line in report.no_data_lines)])


def _warnings(report: Report) -> str:
    """Раздел «Предупреждения»: пометки о пригодности и риск-флаги локаций (FR-25, FR-39).

    Единственное место со сводным списком прогона (ICE-117): в ``md``/``pdf`` тот
    же повод стоит пунктом карточки своего водоёма, у консоли карточек нет.
    """
    lines = list(report.warning_lines)
    lines.extend(
        f"{item.name}: отмечены риск-флаги (hazards): {', '.join(item.entry.hazards)}"
        for item in report.locations
        if item.entry.hazards
    )
    if not lines:
        return ""
    return "\n".join(["Предупреждения:", *(f"  - {line}" for line in lines)])


def _footer(report: Report) -> str:
    """Подвал отчёта: дисклеймер FR-38 и сводка источников FR-37 (ICE-91)."""
    lines = [DISCLAIMER, _sources(report)]
    return "\n".join(line for line in lines if line)
