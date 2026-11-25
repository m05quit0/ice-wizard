"""Машинный формат ``csv`` (FR-30): одна строка на локацию плюс сутки.

Файл предназначен анализу и калибровке (Q10), поэтому величины — в СИ (P1), а
пустое значение отличается от нуля: пропуск в ряду даёт пустую ячейку, а не
``0`` (P7). Суточные столбцы строятся по объединению суток всех локаций, поэтому
таблица читается в любой электронной таблице без перестановки колонок.

Атрибуция источников здесь остаётся столбцами строки (FR-37), а не сводкой в
конце файла, как в остальных форматах (ICE-91): таблицу читают построчно, и
строка обязана быть самодостаточной — сводка в конце сломала бы разбор, ради
которого файл и делается. Точка данных при этом не повторяется: она и так стоит
своим столбцом (FR-03). По той же причине хроника замеров идёт своим столбцом
(1.6, 1.10): замеров у локации может быть несколько, и собранные в одну ячейку
«момент — что измерено; что из этого взял расчёт», они читаются построчно.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from datetime import date

from .model import LocationReport, Report, iso_moment, number_text
from .texts import status_label

__all__ = ["all_days", "columns", "render_csv", "row_for"]

#: Постоянные столбцы отчёта: паспорт, величины, качество ряда и атрибуция.
BASE_COLUMNS: tuple[str, ...] = (
    "location_id",
    "name",
    "rank",
    "status",
    "exclusions",
    "warnings",
    "hazards",
    "timezone",
    "provider_id",
    "provider_type",
    "point",
    "initial_state",
    "measurements",
    "target_time_utc",
    "forecast_from_utc",
    "h_ice_m",
    "h_ice_start_m",
    "dh_24h_m",
    "m_snow_kg_m2",
    "h_snow_m",
    "coverage",
    "atdd_c_day",
    "frost_hours",
    "data_hours",
    "data_gap_hours",
    "data_no_temp_hours",
    "archive_attribution",
    "forecast_attribution",
)


def all_days(report: Report) -> tuple[date, ...]:
    """Сутки столбцов ``h_ice_*``: оси локаций, по возрастанию (устойчиво, NFR-8).

    Берётся ось каждой локации (:meth:`~icewizard.report.model.LocationReport.axis_days`) —
    всё окно отчёта вместе с сутками, в которых данных не нашлось: столбцы
    ``h_ice_*`` обязаны покрывать те же сутки, что таблица ``md`` и график, ось
    которого тоже строится по окну (ICE-73, ICE-94), иначе выгрузка и картинка
    разошлись бы. Не путать с :func:`icewizard.report.model.day_columns`: тот
    выбирает, какие сутки показать человеку в консольной таблице.
    """
    days = {day for item in report.locations for day in item.axis_days()}
    return tuple(sorted(days))


def columns(report: Report) -> tuple[str, ...]:
    """Заголовок ``csv``: постоянные столбцы плюс ``h_ice_<дата>`` и ``dh_<дата>``."""
    daily = tuple(
        name
        for day in all_days(report)
        for name in (f"h_ice_{day.isoformat()}", f"dh_{day.isoformat()}")
    )
    return BASE_COLUMNS + daily


def row_for(item: LocationReport, days: Iterable[date]) -> tuple[str, ...]:
    """Строка локации: значения в СИ, пустая ячейка — «в ряду нет» (P7).

    Величины к целевому моменту печатаются только там, где сам момент есть: у
    строки «нет данных» их нет вовсе, поэтому ячейки пусты, а не нулевые —
    ноль здесь читался бы как измеренный лёд (FR-25, P7).
    """
    entry = item.entry
    meta = item.meta
    known = entry.target_time is not None
    base = (
        item.location_id,
        item.name,
        item.rank_text if entry.rank is not None else "",
        status_label(entry),
        " ".join(note.code for note in entry.exclusions),
        " ".join(note.code for note in entry.warnings),
        " ".join(entry.hazards),
        meta.timezone,
        meta.provider_id,
        meta.provider_type,
        meta.point,
        meta.initial_state,
        item.measurements_text,
        iso_moment(entry.target_time) if entry.target_time is not None else "",
        iso_moment(item.forecast_from) if item.forecast_from is not None else "",
        number_text(entry.h_ice_m) if known else "",
        _number(entry.h_ice_start_m),
        _number(entry.dh_24h_m) if known else "",
        number_text(entry.m_snow_kg_m2) if known else "",
        number_text(entry.h_snow_m) if known else "",
        number_text(item.coverage),
        number_text(entry.atdd_c_day) if known else "",
        str(entry.frost_hours) if known else "",
        str(item.hours),
        str(item.gap_hours),
        str(item.no_temp_hours),
        meta.archive_attribution,
        meta.forecast_attribution,
    )
    daily: list[str] = []
    for day in days:
        row = next((item_day for item_day in item.daily if item_day.day == day), None)
        daily.append(_number(None if row is None else row.h_ice_m))
        daily.append(_number(None if row is None else row.dh_m))
    return base + tuple(daily)


def _number(value: float | None) -> str:
    """Число или пустая ячейка: ``None`` — величины в ряду нет (P7)."""
    return "" if value is None else number_text(value)


def render_csv(report: Report) -> str:
    """Собрать ``csv`` целиком: заголовок и строка каждой локации (UTF-8, NFR-5)."""
    days = all_days(report)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns(report))
    for item in report.locations:
        writer.writerow(row_for(item, days))
    return buffer.getvalue()
