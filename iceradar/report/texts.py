"""Тексты отчёта: дисклеймер, подписи статуса и целевого момента (FR-32, FR-38).

Строки собраны в одном месте, потому что их печатают все каналы (консоль, ``md``,
``csv``, ``json``), а формулировка «расчёт — не измерение» обязана совпадать везде
(FR-38). Чисел и вёрстки здесь нет: подстановку величин делают рендереры.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..ranking import (
    EXCLUSION_COVERAGE_LOW,
    EXCLUSION_ICE_BELOW_MIN,
    EXCLUSION_NO_DATA,
    EXCLUSION_NO_ICE,
    EXCLUSION_THAW_IN_FORECAST,
    EXCLUSION_THAWING_NOW,
    SNOW_BLOCKED,
    WARNING_ICE_BELOW_COMFORTABLE,
    WARNING_MELT_24H,
    WARNING_THAW_IN_FORECAST,
    RankingEntry,
    RankingStatus,
    TargetDay,
    TargetKind,
)

__all__ = [
    "CHART_NOTE",
    "CORRIDOR_NOTE",
    "DISCLAIMER",
    "SHORT_REASONS",
    "status_label",
    "target_day_note",
]

#: Дисклеймер в каждом отчёте (FR-38): расчёт ≠ измерение; лёд неоднороден
#: (родники, течение, устья, аэраторы); лёд проверяет человек перед выходом.
DISCLAIMER = (
    "Расчёт основан на моделях (Стефан/Эштон/Айне; источники формул — lakeice.org, "
    "Ashton 1989), а не на измерении. Лёд неоднороден (родники, течение, устья, "
    "аэраторы) и держится неравномерно; перед выходом на лёд проверяйте его "
    "самостоятельно."
)

#: Короткая оговорка для картинки графика (ICE-73, FR-38): картинку отчуждают
#: отдельно от отчёта — её пересылают и показывают без ``md``, поэтому расчёт
#: обязан назвать себя и на ней. Длинный :data:`DISCLAIMER` целиком занял бы
#: пол-листа, но суть та же: это модель, а не измерение.
CHART_NOTE = (
    "Расчёт моделей, а не измерение: лёд неоднороден, перед выходом на лёд "
    "проверяйте его самостоятельно."
)

#: Подпись «коридора» эмпирических методов (ICE-50, решение Q7): те же данные,
#: посчитанные пресетами ``stefan``/``ashton``/``ajne``. Формулировка одна на все
#: каналы — как у дисклеймера.
CORRIDOR_NOTE = (
    "Коридор — те же данные, посчитанные эмпирическими пресетами (Стефан, Эштон, "
    "Айне). Пресеты грубее ядра: не учитывают часть физики, поэтому их разброс — "
    "грубая оценка неопределённости, а не второй прогноз."
)

#: Короткие подписи причин для столбца «Статус» (1.10: ``WARN (лёд ниже комфорта)``).
#: Полные формулировки остаются в разделах «ИСКЛЮЧЕНЫ» и «Предупреждения».
SHORT_REASONS: Mapping[str, str] = {
    EXCLUSION_NO_DATA: "нет данных",
    EXCLUSION_NO_ICE: "льда нет",
    EXCLUSION_ICE_BELOW_MIN: "лёд ниже порога",
    SNOW_BLOCKED: "снег глубже отсечки",
    EXCLUSION_COVERAGE_LOW: "мало данных",
    EXCLUSION_THAWING_NOW: "идёт таяние",
    EXCLUSION_THAW_IN_FORECAST: "оттепель в прогнозе",
    WARNING_ICE_BELOW_COMFORTABLE: "лёд ниже комфорта",
    WARNING_MELT_24H: "таяние за сутки",
    WARNING_THAW_IN_FORECAST: "оттепель в прогнозе",
}


def status_label(entry: RankingEntry) -> str:
    """Столбец «Статус» (FR-27): ``OK``, ``WARN (…)`` или ``EXCLUDED (…)``.

    В ячейке — только первая причина и коротко: все причины целиком печатают
    разделы «ИСКЛЮЧЕНЫ» и «Предупреждения», чтобы таблица осталась читаемой.
    Неизвестный код (новый фильтр) показывается как есть — отчёт не соврёт
    выдуманной подписью.
    """
    note = entry.exclusion or (entry.warnings[0] if entry.warnings else None)
    if note is None:
        return RankingStatus.OK.value
    return f"{entry.status.value} ({SHORT_REASONS.get(note.code, note.code)})"


def target_day_note(target_day: str) -> str:
    """Подпись целевого момента для шапки отчёта (FR-24).

    ``last`` → «последние сутки прогноза», ``+Nd`` → «через N сут от начала
    прогноза», ``date:…`` → «дата ГГГГ-ММ-ДД». Разбор — тот же, что у
    ранжирования: одна запись ``ranking.target_day`` читается один раз.
    """
    target = TargetDay.parse(target_day)
    if target.kind is TargetKind.OFFSET:
        return f"через {target.days} сут от начала прогноза"
    if target.kind is TargetKind.DATE and target.day is not None:
        return f"дата {target.day.isoformat()}"
    return "последние сутки прогноза"
