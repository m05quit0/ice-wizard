"""Машинный формат ``json`` (FR-30): отчёт целиком, для веб-этапа и анализа.

Структура повторяет ``md``: шапка прогона (модель, параметры, пороги, окно),
список локаций с паспортом, пометками, величинами, хроникой замеров и
сутками, а также дисклеймер FR-38 и источники данных FR-37. Рядом с локациями
стоит ``dropped`` — локации, по которым прогон не состоялся (FR-35, ICE-83):
машинному читателю пропажа водоёма так же небезразлична, как человеку. Отличие
от ``csv`` — в записанных связях: пометка о пригодности и причина, по которой
места нет, приходят вместе с кодом и текстом, замер — флагами и словами о том,
что он сделал с расчётом, а сводка источников — списком строк, а не парой
столбцов.

Атрибуция стоит на верхнем уровне (``sources``) и повторяет сводку человеческих
форматов: одна строка на источник, точки данных прогона — при ней (ICE-91). В
карточке локации её нет: точка данных осталась в ``provider.point``, а лицензия
и условия источника одни на прогон — печатать их у каждой локации значило бы
повторить один и тот же текст столько раз, сколько водоёмов в отчёте.

Байты не фиксируются здесь: кодировку и перевод строки задаёт доставка (ICE-44),
но текст всегда UTF-8-совместим (``ensure_ascii=False``, NFR-5).
"""

from __future__ import annotations

import json
from typing import Any

from ..ranking import RankingNote
from .model import (
    DailyBreakdown,
    DroppedLocation,
    LocationReport,
    MeasurementRecord,
    ModelCorridor,
    Report,
    iso_moment,
)
from .texts import CORRIDOR_NOTE, DISCLAIMER, status_label

__all__ = ["render_json", "report_dict"]


def report_dict(report: Report) -> dict[str, Any]:
    """Отчёт как словарь: то же содержимое, что в ``md``, но структурой (FR-30)."""
    return {
        "generated_at_utc": iso_moment(report.generated_at),
        "model": report.model,
        "model_params": {name: value for name, value in sorted(report.model_params.items())},
        "step_hours": report.step_hours,
        "thresholds": _thresholds(report),
        "window": report.window_text(),
        "disclaimer": DISCLAIMER,
        "sources": list(report.source_summary),
        "locations": [_location(item) for item in report.locations],
        "dropped": [_dropped(item) for item in report.dropped],
    }


def _dropped(item: DroppedLocation) -> dict[str, str]:
    """Локация без данных: имя, идентификатор и причина (FR-32, FR-35, ICE-83).

    Строки отчёта у неё нет, поэтому и величин нет — только то, чем она была
    задана и почему не посчиталась: веб-странице нужно показать пропажу, а не
    умолчать о ней.
    """
    return {"location_id": item.location_id, "name": item.name, "message": item.message}


def _thresholds(report: Report) -> dict[str, float]:
    """Пороги прогона (FR-39) — по ним читаются статусы локаций."""
    thresholds = report.thresholds
    return {
        "min_ice_m": thresholds.min_ice_m,
        "comfortable_ice_m": thresholds.comfortable_ice_m,
        "snow_max_m": thresholds.snow_max_m,
    }


def _location(item: LocationReport) -> dict[str, Any]:
    """Локация отчёта: паспорт, величины, причины, данные и сутки (FR-32).

    Величины к целевому моменту выгружаются только при самом моменте: у строки
    «нет данных» они ``null``, а не ``0`` — ноль читался бы как измеренный лёд
    (FR-25, P7). Качество ряда (часы, покрытие) остаётся числом: это факт о ряде.
    Источника данных в карточке нет: лицензия и условия одни на прогон и стоят в
    ``sources`` отчёта (ICE-91), а точка данных остаётся в ``provider.point``.
    ``forecast_note`` — причина, по которой в окне нет часов прогноза (FR-16):
    это факт локации, и он выгружается, пока прогноза нет.
    ``measurements`` — хроника полевых замеров по времени (1.6, 1.10): она
    выгружается целиком, а не только последним замером, потому что по ней видно,
    чем ряд подтверждён и чего в нём не хватает (P7). ``report_start_utc`` и
    ``report_end_utc`` — окно отчёта (ICE-77): по нему строится ось суток, и у
    всех локаций прогона сутки одни (ICE-94), поэтому машинный читатель может
    выровнять ряды по датам, не собирая их объединение сам. ``None`` — окно не
    названо (отчёт собран без конвейера), и ось идёт по суткам разбивки.
    """
    entry, meta = item.entry, item.meta
    known = entry.target_time is not None
    return {
        "location_id": item.location_id,
        "name": item.name,
        "rank": entry.rank,
        "status": entry.status.value,
        "status_label": status_label(entry),
        "is_ranked": entry.is_ranked,
        "exclusions": [_note(note) for note in entry.exclusions],
        "warnings": [_note(note) for note in entry.warnings],
        "hazards": list(entry.hazards),
        "target_time_utc": None if entry.target_time is None else iso_moment(entry.target_time),
        "h_ice_m": entry.h_ice_m if known else None,
        "h_ice_start_m": entry.h_ice_start_m,
        "dh_24h_m": entry.dh_24h_m if known else None,
        "m_snow_kg_m2": entry.m_snow_kg_m2 if known else None,
        "h_snow_m": entry.h_snow_m if known else None,
        "atdd_c_day": entry.atdd_c_day if known else None,
        "frost_hours": entry.frost_hours if known else None,
        "coverage": item.coverage,
        "provider": {
            "id": meta.provider_id,
            "type": meta.provider_type,
            "point": meta.point,
            "timezone": meta.timezone,
        },
        "initial_state": meta.initial_state,
        "forecast_note": "" if item.forecast_from is not None else meta.forecast_attribution,
        "corridor": _corridor(item.corridor),
        "measurements": [_measurement(record) for record in item.measurements],
        "report_start_utc": None if item.report_start is None else iso_moment(item.report_start),
        "report_end_utc": None if item.report_end is None else iso_moment(item.report_end),
        "data": _data(item),
        "daily": [_day(day) for day in item.daily],
    }


def _measurement(record: MeasurementRecord) -> dict[str, Any]:
    """Полевой замер: момент, что измерено и что из этого взял расчёт (1.6, 1.10).

    Величины выгружаются как измерены: ``ice_thickness_m = null`` — «толщина льда
    не измерена», а не ноль (P7). ``slush = true`` — владелец увидел пропитанный
    водой снег: место слоя называет лёд (есть — снежура на льду, ноль — в воде,
    1.8.E п.9). ``slush_depth_m`` — сколько именно мокрого (ICE-132): толщина
    пропитанного низа слоя, а ``snow_depth_m`` рядом остаётся толщиной слоя целиком,
    поэтому ``{snow_depth_m: 0.08, slush_depth_m: 0.03}`` читается «8 см снега, из них
    нижние 3 мокрые». Ноль — замер о таком не говорил: слой либо сухой, либо (при
    ``slush = true``) пропитан целиком. ``applied_at_utc = null`` — замер остался вне
    часов расчёта, и почему именно — сказано в ``effect``: машинному читателю причина
    нужна словами, а выводить её из флагов значило бы переписать словарь отчёта в
    другом модуле. В ``md``, консоли и ``csv`` этого следа нет: строка замера называет
    одни измеренные величины (1.6, 1.10).
    """
    return {
        "moment_utc": iso_moment(record.moment),
        "snow_depth_m": record.snow_depth_m,
        "slush_depth_m": record.slush_depth_m,
        "ice_thickness_m": record.ice_thickness_m,
        "slush": record.slush,
        "applied_at_utc": None if record.applied_at is None else iso_moment(record.applied_at),
        "applied": record.applied,
        "starts": record.starts,
        "ice_reset": record.ice_reset,
        "snow_reset": record.snow_reset,
        "effect": record.effect_text,
    }


def _note(note: RankingNote) -> dict[str, str]:
    """Повод без места или пометка: код и текст рядом (FR-25, FR-39)."""
    return {"code": note.code, "text": note.text}


def _corridor(corridor: ModelCorridor | None) -> dict[str, Any] | None:
    """Коридор эмпирических методов в целевом моменте (ICE-50); ``None`` — не считался.

    Границы и разброс лежат рядом с самими значениями: машинному читателю нужны и
    они (сравнения, графики), и состав коридора — какая модель дала какую толщину.
    Оговорка идёт тем же полем, что и у человека в ``md`` (FR-38).
    """
    if corridor is None:
        return None
    return {
        "low_m": corridor.low_m,
        "high_m": corridor.high_m,
        "spread_m": corridor.spread_m,
        "models": {name: value for name, value in corridor.values},
        "note": CORRIDOR_NOTE,
    }


def _data(item: LocationReport) -> dict[str, Any]:
    """Качество ряда локации: объём, покрытие, пропуски и стык (FR-10)."""
    return {
        "hours": item.hours,
        "coverage": item.coverage,
        "gap_hours": item.gap_hours,
        "no_temp_hours": item.no_temp_hours,
        "seams": [iso_moment(moment) for moment in item.seams],
        "first_utc": None if item.first_utc is None else iso_moment(item.first_utc),
        "last_utc": None if item.last_utc is None else iso_moment(item.last_utc),
        "forecast_from_utc": (
            None if item.forecast_from is None else iso_moment(item.forecast_from)
        ),
    }


def _day(day: DailyBreakdown) -> dict[str, Any]:
    """Сутки отчёта: величины, что были в ряду, и число часов (P7).

    Осадки идут парой: сумма суток числом и вид осадков строкой (те же значения
    ``PrecipType``, что у часа, — ICE-87). ``null`` вместо нуля значит «не
    измерялось», ``"none"`` и ``0.0`` — измеренное «не выпадало».
    """
    return {
        "day": day.day.isoformat(),
        "h_ice_m": day.h_ice_m,
        "dh_m": day.dh_m,
        "m_snow_kg_m2": day.m_snow_kg_m2,
        "h_snow_m": day.h_snow_m,
        "temp_min_c": day.temp_min_c,
        "temp_avg_c": day.temp_avg_c,
        "temp_max_c": day.temp_max_c,
        "wind_ms": day.wind_ms,
        "cloud_fraction": day.cloud_fraction,
        "precip_kg_m2": day.precip_kg_m2,
        "precip_type": None if day.precip_type is None else day.precip_type.value,
        "atdd_c_day": day.atdd_c_day,
        "hours": day.hours,
        "gaps": day.gaps,
    }


def render_json(report: Report, *, indent: int = 2) -> str:
    """Собрать ``json`` целиком: UTF-8 без экранирования кириллицы (NFR-5).

    ``sort_keys`` выключен осознанно: порядок полей — порядок чтения отчёта.
    ``allow_nan=False`` превращает случайный ``NaN`` в исключение, а не в
    невалидный JSON: молча испорченная выгрузка хуже понятной ошибки (P7).
    """
    payload = report_dict(report)
    return json.dumps(payload, ensure_ascii=False, indent=indent, allow_nan=False) + "\n"
