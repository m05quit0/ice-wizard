"""Отчёт (шаг 7 конвейера 1.8.F): консоль, ``md``, ``csv``, ``json`` и ``pdf`` (FR-27…FR-38).

Пакет делит работу на слои: :mod:`~icewizard.report.model` собирает данные отчёта из
ранжирования и паспортов локаций, :mod:`~icewizard.report.texts` держит формулировки
(дисклеймер FR-38, короткие подписи статусов), а рендереры превращают данные в
нужный результат. Точка входа — :func:`render`: по имени формата отдаётся готовый
текст (``md``/``csv``/``json``) или байты (``pdf``) — доставка (ICE-44) печатает или
пишет их в файл.

Здесь же лежит список форматов (:data:`FILE_FORMATS`): схема конфигурации берёт
его как ``delivery.file.format`` — один источник правды по форматам (Q11).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from .chart import Chart, Track, build_chart, chart_name, chart_png
from .console import render_console, render_table
from .csv_out import render_csv
from .json_out import render_json, report_dict
from .markdown import render_markdown
from .model import (
    DASH,
    DailyBreakdown,
    DailyCorridor,
    DroppedLocation,
    LocationMeta,
    LocationReport,
    MeasurementRecord,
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
    moment_text,
    named_slush_depth_m,
    number_text,
    snow_layer_text,
    thresholds_line,
)
from .pdf import render_pdf
from .ranking_chart import (
    DEPTH_GROUP_TITLES,
    RANKING_IMAGE_PREFIX,
    RankingChart,
    RankingRow,
    RankingTable,
    depth_group,
    ranking_png,
    ranking_tables,
)
from .texts import (
    CHART_NOTE,
    CORRIDOR_NOTE,
    DISCLAIMER,
    SHORT_REASONS,
    status_label,
)

#: Форматы файла отчёта (FR-30): ``md`` — человеку, ``csv``/``json`` — анализу,
#: ``pdf`` — тому же человеку, но страницами: его печатают и пересылают как файл.
FILE_FORMATS: frozenset[str] = frozenset({"md", "csv", "json", "pdf"})

#: Формат по умолчанию: ``delivery.file.format`` и ``--out file:PATH`` без суффикса.
DEFAULT_FORMAT = "md"

#: Рендереры текстовых форматов: имя формата → функция «отчёт → текст» (FR-30).
#: ``pdf`` здесь нет намеренно: он отдаёт байты, а не текст, и вызывается отдельно
#: (см. :func:`render`) — приведение байт к строке испортило бы половину файла.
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
    "DEPTH_GROUP_TITLES",
    "DISCLAIMER",
    "FILE_FORMATS",
    "RANKING_IMAGE_PREFIX",
    "RENDERERS",
    "SHORT_REASONS",
    "Chart",
    "DailyBreakdown",
    "DailyCorridor",
    "DroppedLocation",
    "LocationMeta",
    "LocationReport",
    "MeasurementRecord",
    "ModelCorridor",
    "Report",
    "ReportError",
    "RankingChart",
    "RankingRow",
    "RankingTable",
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
    "depth_group",
    "iso_moment",
    "moment_pair",
    "moment_text",
    "named_slush_depth_m",
    "number_text",
    "ranking_png",
    "ranking_tables",
    "render",
    "render_console",
    "render_csv",
    "render_json",
    "render_markdown",
    "snow_layer_text",
    "render_pdf",
    "render_table",
    "report_dict",
    "source_summary",
    "status_label",
    "thresholds_line",
]


def render(
    report: Report,
    *,
    format: str = DEFAULT_FORMAT,
    images: Mapping[str, str] | None = None,
    font: str | Path | None = None,
) -> str | bytes:
    """Отчёт в нужном формате: текст для ``md``/``csv``/``json``, байты для ``pdf`` (FR-30).

    ``console`` — не формат файла, а способ вывода, но рендер консоли живёт здесь
    же, чтобы ``cli.py`` (ICE-44) не собирал отчёт двумя разными путями.
    ``images`` — картинки-спутники ``md`` (ICE-73): ``location_id`` → путь
    относительно файла отчёта. В ``csv``/``json``/консоли графиков нет (FR-30):
    это машинные и текстовые каналы, ссылка на картинку в них не имеет смысла, а
    сама картинка живёт рядом с ``md``.
    ``pdf`` идёт мимо :data:`RENDERERS`, потому что отдаёт байты: файл пишется в
    ``wb``, а графики ICE-73 рисуются в нём векторно — картинок-спутников у ``pdf``
    нет, поэтому ``images`` ему не нужны. ``font`` — путь к системному TrueType
    (``delivery.file.font``): без него шрифт с кириллицей ищется сам (Q17).
    Неизвестный формат — ошибка настроек, а не пустой файл: молча терять отчёт
    нельзя (FR-35, код 2 разберёт вызывающий).
    """
    if format == "console":
        return render_console(report)
    if format == "md":
        return render_markdown(report, images=images)
    if format == "pdf":
        return render_pdf(report, font=font)
    renderer = RENDERERS.get(format)
    if renderer is None:
        known = ", ".join(sorted((*RENDERERS, "console", "pdf")))
        raise ReportError(f"неизвестный формат отчёта {format!r}: ожидается {known}")
    return renderer(report)
