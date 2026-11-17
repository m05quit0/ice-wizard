"""Отчёт (шаг 7 конвейера 1.8.F): консоль, ``md``, ``csv`` и ``json`` (FR-27…FR-38).

Пакет делит работу на слои: :mod:`~iceradar.report.model` собирает данные отчёта из
ранжирования и паспортов локаций, :mod:`~iceradar.report.texts` держит формулировки
(дисклеймер FR-38, короткие подписи статусов), а рендереры превращают данные в
текст нужного формата. Точка входа — :func:`render`: по имени формата отдаётся
готовый текст, который доставка (ICE-44) печатает или пишет в файл.

Здесь же лежит список форматов (:data:`FILE_FORMATS`): схема конфигурации берёт
его как ``delivery.file.format`` — один источник правды по форматам (Q11).
"""

from __future__ import annotations

from collections.abc import Mapping

from .chart import Chart, Track, build_chart, chart_name, chart_png
from .console import render_console, render_table
from .csv_out import render_csv
from .json_out import render_json, report_dict
from .markdown import render_markdown
from .model import (
    DASH,
    DailyBreakdown,
    DailyCorridor,
    LocationMeta,
    LocationReport,
    ModelCorridor,
    Report,
    ReportError,
    as_local,
    build_location_report,
    build_report,
    cm_text,
    cm_value,
    day_columns,
    iso_moment,
    moment_pair,
    number_text,
    thresholds_line,
)
from .texts import (
    CHART_NOTE,
    CORRIDOR_NOTE,
    DISCLAIMER,
    SHORT_REASONS,
    status_label,
    target_day_note,
)

#: Форматы файла отчёта (FR-30): ``md`` — человеку, ``csv``/``json`` — анализу.
FILE_FORMATS: frozenset[str] = frozenset({"md", "csv", "json"})

#: Формат по умолчанию: ``delivery.file.format`` и ``--out file:PATH`` без суффикса.
DEFAULT_FORMAT = "md"

#: Рендереры форматов: имя формата → функция «отчёт → текст» (FR-30).
RENDERERS = {
    "md": render_markdown,
    "csv": render_csv,
    "json": render_json,
}

__all__ = [
    "CHART_NOTE",
    "CORRIDOR_NOTE",
    "DASH",
    "DEFAULT_FORMAT",
    "DISCLAIMER",
    "FILE_FORMATS",
    "RENDERERS",
    "SHORT_REASONS",
    "Chart",
    "DailyBreakdown",
    "DailyCorridor",
    "LocationMeta",
    "LocationReport",
    "ModelCorridor",
    "Report",
    "ReportError",
    "Track",
    "as_local",
    "build_chart",
    "build_location_report",
    "build_report",
    "chart_name",
    "chart_png",
    "cm_text",
    "cm_value",
    "day_columns",
    "iso_moment",
    "moment_pair",
    "number_text",
    "render",
    "render_console",
    "render_csv",
    "render_json",
    "render_markdown",
    "render_table",
    "report_dict",
    "status_label",
    "target_day_note",
    "thresholds_line",
]


def render(
    report: Report, *, format: str = DEFAULT_FORMAT, images: Mapping[str, str] | None = None
) -> str:
    """Текст отчёта в нужном формате (FR-30).

    ``console`` — не формат файла, а способ вывода, но рендер консоли живёт здесь
    же, чтобы ``cli.py`` (ICE-44) не собирал отчёт двумя разными путями.
    ``images`` — картинки-спутники ``md`` (ICE-73): ``location_id`` → путь
    относительно файла отчёта. В ``csv``/``json``/консоли графиков нет (FR-30):
    это машинные и текстовые каналы, ссылка на картинку в них не имеет смысла, а
    сама картинка живёт рядом с ``md``.
    Неизвестный формат — ошибка настроек, а не пустой файл: молча терять отчёт
    нельзя (FR-35, код 2 разберёт вызывающий).
    """
    if format == "console":
        return render_console(report)
    if format == "md":
        return render_markdown(report, images=images)
    renderer = RENDERERS.get(format)
    if renderer is None:
        known = ", ".join(sorted((*RENDERERS, "console")))
        raise ReportError(f"неизвестный формат отчёта {format!r}: ожидается {known}")
    return renderer(report)
