"""Проверки ранжирования водоёмов (1.4.E, FR-24…FR-27).

Ранжирование — последний шаг конвейера 1.8.F перед отчётом: оно выбирает целевой
момент (FR-24), отбрасывает непригодные локации вместе с причиной (FR-25), а
остальные ставит по толщине льда с предсказуемыми тай-брейкерами (FR-26) и
готовит данные для таблицы отчёта (FR-27). Ряды для проверок считает тот же
интегратор, что и в прогоне, — ранжирование проверяется на настоящих состояниях,
а не на выдуманных числах.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone

import pytest
from icewizard.models.base import IceState
from icewizard.providers import HourlyPoint, HourlySeries, SeriesKind
from icewizard.ranking import (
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
    RankingError,
    RankingInput,
    RankingParams,
    RankingStatus,
    RankingThresholds,
    rank_locations,
    sort_key,
    target_index,
)
from icewizard.snow import SnowParams
from icewizard.state import integrate
from icewizard.units import m_to_cm

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
ARCHIVE_HOURS = 168  #: неделя архива
FORECAST_HOURS = 96  #: четверо суток прогноза
FROST_C = -10.0


def _hour(index: int, temp_c: float | None, snowfall_kg_m2: float = 0.0) -> HourlyPoint:
    """Час ряда от :data:`START` с шагом 1 ч: 3 м/с и половина неба, как в 1.8.D."""
    return HourlyPoint(
        time_utc=START + timedelta(hours=index),
        temp_c=temp_c,
        wind_ms=3.0,
        cloud_fraction=0.5,
        snowfall_kg_m2=snowfall_kg_m2 if snowfall_kg_m2 > 0.0 else None,
    )


def _per_hour(value: float | Sequence[float], hours: int) -> list[float]:
    """Снегопад по часам: одно число на весь ряд или своя величина каждому часу."""
    if isinstance(value, (int, float)):
        return [float(value)] * hours
    falls = [float(item) for item in value]
    if len(falls) != hours:
        raise ValueError(f"снегопад задан на {len(falls)} ч, а ряд — на {hours} ч")
    return falls


def _run(
    *,
    location_id: str = "lake-x",
    name: str = "Озеро X",
    temps: Sequence[float | None] | None = None,
    hours: int = ARCHIVE_HOURS + FORECAST_HOURS,
    temp_c: float = FROST_C,
    snowfall_kg_m2: float | Sequence[float] = 0.0,
    h_ice_m: float = 0.10,
    forecast_from_hour: int | None = ARCHIVE_HOURS,
    min_ice_m: float = 0.07,
    comfortable_ice_m: float = 0.10,
    snow_max_m: float = 0.05,
    hazards: tuple[str, ...] = (),
    timezone: str = "UTC",
    now: datetime | None = None,
) -> RankingInput:
    """Прогон локации так, как его собирает конвейер 1.8.F: ряд → интегратор → пороги."""
    if temps is None:
        temps = [temp_c] * hours
    falls = _per_hour(snowfall_kg_m2, len(temps))
    points = [
        _hour(index, temp, fall)
        for index, (temp, fall) in enumerate(zip(temps, falls, strict=True))
    ]
    series = HourlySeries.from_points(points, source="тест", kind=SeriesKind.MERGED)
    states = integrate(
        series.to_forcing(), model="energy", init_state=IceState(h_ice_m=h_ice_m), snow=SnowParams()
    )
    return RankingInput(
        location_id=location_id,
        name=name,
        series=series,
        states=states,
        thresholds=RankingThresholds(
            min_ice_m=min_ice_m, comfortable_ice_m=comfortable_ice_m, snow_max_m=snow_max_m
        ),
        hazards=hazards,
        forecast_from=(
            None if forecast_from_hour is None else START + timedelta(hours=forecast_from_hour)
        ),
        now=now,
        timezone=timezone,
    )


def _entry(
    location_id: str = "lake",
    h_ice_m: float = 0.10,
    m_snow_kg_m2: float = 0.0,
    atdd_c_day: float = 0.0,
    frost_hours: int = 10,
    hazards: tuple[str, ...] = (),
) -> RankingEntry:
    """Готовая строка рейтинга: поля тай-брейкеров FR-26 задаются напрямую."""
    return RankingEntry(
        location_id=location_id,
        name="Озеро",
        status=RankingStatus.OK,
        h_ice_m=h_ice_m,
        target_index=0,
        target_time=START,
        m_snow_kg_m2=m_snow_kg_m2,
        atdd_c_day=atdd_c_day,
        frost_hours=frost_hours,
        hazards=hazards,
    )


# --- Целевой момент (FR-24) ---------------------------------------------------


def test_target_is_noon_of_the_next_day() -> None:
    """Цель — полдень ближайших суток по часам локации (FR-24).

    Прогон собран 08.01 в 20:00, значит цель — 09.01 в 12:00: владелец выезжает на
    лёд к полудню, и толщина в отчёте отвечает на вопрос «каким лёд будет к тому
    часу», а не «каким он будет в конце суток».
    """
    item = _run(now=START + timedelta(hours=ARCHIVE_HOURS + 20))
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.target_index == ARCHIVE_HOURS + 36  # 09.01 12:00 UTC
    assert entry.target_time == START + timedelta(hours=ARCHIVE_HOURS + 36)
    assert entry.target_day == date(2025, 1, 9)
    assert entry.h_ice_m == pytest.approx(item.states.points[entry.target_index].h_ice_m)
    assert entry.status is RankingStatus.OK
    assert entry.rank == 1


def test_target_before_dawn_is_todays_noon() -> None:
    """Ночной отчёт целится в сегодняшний полдень: поехать ещё успевают сегодня (FR-24).

    Ночь считается по часам локации: 04:00 — уже не ночь, и цель сдвигается на
    завтрашний полдень. Для водоёма в другом поясе ночь наступает по его часам, а
    не по UTC: в 02:00 UTC у Москвы (05:00 МСК) ночь кончилась, а у UTC — нет.
    """
    hours = _run().series.points
    assert target_index(hours, now=START + timedelta(hours=ARCHIVE_HOURS + 3)) == (
        ARCHIVE_HOURS + 12
    )  # 08.01 03:00 — ночь: цель 08.01 12:00
    assert target_index(hours, now=START + timedelta(hours=ARCHIVE_HOURS + 4)) == (
        ARCHIVE_HOURS + 36
    )  # 08.01 04:00 — ночь кончилась: цель 09.01 12:00
    night = rank_locations([_run(now=START + timedelta(hours=ARCHIVE_HOURS + 3))]).best
    moscow = rank_locations(
        [_run(now=START + timedelta(hours=ARCHIVE_HOURS + 2), timezone="Europe/Moscow")]
    ).best
    assert night is not None and moscow is not None
    assert night.target_time == START + timedelta(hours=ARCHIVE_HOURS + 12)  # 08.01 12:00 UTC
    assert moscow.target_time == START + timedelta(hours=ARCHIVE_HOURS + 33)  # 09.01 09:00 UTC


def test_target_counts_from_the_moment_of_the_run() -> None:
    """Отсчёт идёт от момента прогона, а не от стыка архива и прогноза (FR-24).

    Ряд несёт неделю архива перед прогнозом: отсчитай цель от начала ряда, и она
    стала бы архивным днём, которого прогноз не касается вовсе. Стык бывает раньше
    момента прогона (ряд собирается из нескольких источников), поэтому и он цель не
    задаёт: без момента прогона отсчёт идёт от стыка, а без обоих — от первого часа
    ряда.
    """
    hours = _run().series.points
    forecast_from = START + timedelta(hours=ARCHIVE_HOURS)
    now = START + timedelta(hours=ARCHIVE_HOURS + 5)
    assert target_index(hours, now=now) == ARCHIVE_HOURS + 36
    # Стык раньше момента прогона цель не двигает: она считается от прогона.
    assert target_index(hours, now=now, forecast_from=START) == ARCHIVE_HOURS + 36
    # Без момента прогона «сейчас» — стык (08.01, ночь) — полдень сегодняшний.
    assert target_index(hours, forecast_from=forecast_from) == ARCHIVE_HOURS + 12
    # Без момента прогона и стыка «сегодня» — сутки первого часа ряда: 01.01.
    assert target_index(hours) == 12


def test_target_beyond_the_series_keeps_last_hour() -> None:
    """Цели за рядом нет — берётся последний его час: отчёт назовёт фактический (FR-24)."""
    hours = _run(hours=192).series.points
    now = START + timedelta(hours=ARCHIVE_HOURS + 20)
    assert target_index(hours, now=now) == 191


def test_target_noon_is_local_to_the_location() -> None:
    """Полдень цели — местный: у водоёма с поясом UTC+3 он наступает в 09:00 UTC.

    Пояс тот же, в котором отчёт считает сутки разбивки (ICE-73): цель — час по
    часам локации, а не по UTC, иначе у водоёма с другим поясом она стояла бы в
    чужом часе.
    """
    now = START + timedelta(hours=ARCHIVE_HOURS + 20)
    utc = rank_locations([_run(now=now)]).best
    moscow = rank_locations([_run(now=now, timezone="Europe/Moscow")]).best
    assert utc is not None and moscow is not None
    assert utc.target_time == START + timedelta(hours=ARCHIVE_HOURS + 36)  # 09.01 12:00 UTC
    assert moscow.target_time == START + timedelta(hours=ARCHIVE_HOURS + 33)  # 09.01 09:00 UTC
    assert utc.target_day == moscow.target_day == date(2025, 1, 9)


def test_daily_ice_uses_location_timezone() -> None:
    """Сутки разбивки — календарные в поясе локации, а не UTC (ICE-73, FR-27).

    Целевое окно начинается в 03:00 МСК, поэтому московских суток в окне больше:
    первые сутки окна короче, а последний час UTC попадает в следующие сутки МСК.
    """
    item = _run(timezone="Europe/Moscow")
    utc = rank_locations([_run()]).best
    moscow = rank_locations([item]).best
    assert utc is not None and moscow is not None
    assert [day for day, _ in utc.h_ice_daily_m] == [
        date(2025, 1, 8),
        date(2025, 1, 9),
        date(2025, 1, 10),
        date(2025, 1, 11),
    ]
    assert [day for day, _ in moscow.h_ice_daily_m] == [
        date(2025, 1, 8),
        date(2025, 1, 9),
        date(2025, 1, 10),
        date(2025, 1, 11),
        date(2025, 1, 12),
    ]
    # Толщина на конец суток — в последнем часе суток: 08.01 МСК кончается в 20:00 UTC,
    # это 20-й час целевого окна (окно открывается в 00:00 UTC 08.01).
    assert moscow.h_ice_daily_m[0][1] == pytest.approx(
        item.states.points[ARCHIVE_HOURS + 20].h_ice_m
    )


def test_daily_ice_skips_a_day_without_temperature() -> None:
    """Суток без единого часа с температурой в столбцах «+N» нет: расчёта по ним не было (ICE-90).

    Так выглядит хвост живого прогноза: часы в ряду есть, а величин в них нет. Шаг
    модели по таким часам пропущен, поэтому толщина суток была бы перенесённой с
    прошлых суток: столбцы таблицы показывали бы сутки прогноза, которых в ряду не
    было, а с ними разъехались бы и разбивка отчёта, и ось картинки. Целевые сутки
    считаются по часам ряда, а не по столбцам (FR-24): пропуск часов в сутках
    целевого момента не сдвигает, а величина берётся из состояния (P7).
    """
    temps: list[float | None] = [FROST_C] * (ARCHIVE_HOURS + FORECAST_HOURS - 24) + [None] * 24
    item = _run(temps=temps)
    entry = rank_locations([item]).best
    assert entry is not None
    assert [day for day, _ in entry.h_ice_daily_m] == [
        date(2025, 1, 8),
        date(2025, 1, 9),
        date(2025, 1, 10),
    ]
    assert entry.ice_on(date(2025, 1, 11)) is None  # суток без расчёта в столбцах нет
    assert entry.target_day == date(2025, 1, 8)  # а целевые сутки — ближайшие (FR-24)
    assert entry.h_ice_m == pytest.approx(item.states.points[entry.target_index].h_ice_m)
    # Сутки, где хоть один час с температурой есть, остаются: пропуск часов внутри
    # них — не повод убрать сутки (P7).
    partly = _run(temps=[FROST_C] * (ARCHIVE_HOURS + FORECAST_HOURS - 6) + [None] * 6)
    partial = rank_locations([partly]).best
    assert partial is not None
    assert len(partial.h_ice_daily_m) == FORECAST_HOURS // 24


def test_target_index_rejects_empty_series() -> None:
    """Пустой ряд: целевой момент не определить."""
    with pytest.raises(RankingError, match="ряд пуст"):
        target_index([])


def test_params_validate_cutoff() -> None:
    """Параметры проверяются при сборке: поведение отсечки снега (FR-23…FR-25)."""
    with pytest.raises(RankingError, match=r"snow\.cutoff"):
        RankingParams(snow_cutoff="skip")
    assert RankingParams(snow_cutoff="flag").snow_cutoff == "flag"


# --- Жёсткие фильтры (FR-25) --------------------------------------------------


def test_thin_ice_is_excluded_with_reason() -> None:
    """Толщина ниже ``safety.min_ice_m`` — вне рейтинга, с причиной в сантиметрах (FR-25)."""
    result = rank_locations(
        [
            _run(
                location_id="thin",
                name="Озеро X",
                hours=12,
                h_ice_m=0.03,
                min_ice_m=0.10,
                comfortable_ice_m=0.15,
            ),
            _run(
                location_id="solid",
                name="Озеро Y",
                hours=12,
                h_ice_m=0.12,
                min_ice_m=0.10,
                comfortable_ice_m=0.15,
            ),
        ]
    )
    assert [entry.location_id for entry in result.ranked] == ["solid"]
    thin = result.excluded[0]
    assert thin.status is RankingStatus.EXCLUDED
    assert thin.rank is None
    assert thin.exclusion is not None
    assert thin.exclusion.code == EXCLUSION_ICE_BELOW_MIN
    assert f"{m_to_cm(thin.h_ice_m):.1f} см" in thin.exclusion.text
    assert "порога 10.0 см" in thin.exclusion.text
    assert result.exclusion_lines == (f"Озеро X — {thin.exclusion.text}",)


def test_ice_below_comfortable_is_warning() -> None:
    """Лёд выше безопасного порога, но ниже комфортного — предупреждение, не исключение (FR-39)."""
    item = _run(hours=12, h_ice_m=0.12, min_ice_m=0.10, comfortable_ice_m=0.15)
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.status is RankingStatus.WARN
    assert entry.rank == 1
    assert [note.code for note in entry.warnings] == [WARNING_ICE_BELOW_COMFORTABLE]
    assert "ниже комфорта" in entry.warnings[0].text


def test_no_ice_is_excluded() -> None:
    """Льда к целевому моменту нет: отдельная причина, а не «тонкий лёд» (FR-25)."""
    result = rank_locations([_run(temps=[5.0] * 24, h_ice_m=0.0)])
    assert result.ranked == ()
    entry = result.excluded[0]
    assert entry.h_ice_m == pytest.approx(0.0)
    assert [note.code for note in entry.exclusions] == [EXCLUSION_NO_ICE]


def test_coverage_below_minimum_is_excluded() -> None:
    """Покрытие ряда ниже ``data.min_coverage`` — исключение с долей в тексте (FR-25)."""
    temps: list[float | None] = [None if 6 <= index < 12 else FROST_C for index in range(24)]
    result = rank_locations([_run(temps=temps)])
    entry = result.excluded[0]
    assert entry.exclusion is not None
    assert entry.exclusion.code == EXCLUSION_COVERAGE_LOW
    assert entry.coverage == pytest.approx(0.75)
    assert "75%" in entry.exclusion.text
    assert "90%" in entry.exclusion.text


def test_snow_cutoff_exclude_and_flag() -> None:
    """Снег глубже отсечки: ``exclude`` — вне рейтинга, ``flag`` — пометка (FR-23, FR-25).

    Отсечка смотрит в целевое окно — часы прогноза (FR-23), а ряд в проверке длиннее
    прогноза, поэтому окно это настоящая часть ряда. Снегопада 0.5 кг/м² в час хватает,
    чтобы слой перерос отсечку: лёд под ним толще, чем нужно, чтобы слой утопить, и снег
    копится.
    """
    item = _run(location_id="snowy", name="Снежное", hours=264, snowfall_kg_m2=0.5)
    assert item.states.max_h_snow_m > item.thresholds.snow_max_m

    excluded = rank_locations([item]).excluded
    assert [entry.location_id for entry in excluded] == ["snowy"]
    assert excluded[0].exclusion is not None
    assert excluded[0].exclusion.code == SNOW_BLOCKED

    flagged = rank_locations([item], params=RankingParams(snow_cutoff="flag"))
    entry = flagged.best
    assert entry is not None
    assert entry.status is RankingStatus.WARN
    assert SNOW_BLOCKED in [note.code for note in entry.warnings]
    assert flagged.warning_lines == (f"Снежное: {entry.warnings[0].text}",)


def test_snow_on_thin_ice_goes_into_snow_ice() -> None:
    """Снег на тонком льду идёт в лёд снежурой, а не в отсечку (1.8.E п.9).

    Снегопад 1 кг/м² в час по 5 см льда: лёд держит над водой лишь ``(ρ_w − ρ_ice)·h``
    ≈ 4 кг/м² (п.9), и на пятом часу слой его топит. Дальше снегопада нет, но лёд
    намерзает: первой мёрзнет вода пор, и за сорок морозных часов весь слой — вода
    вместе с унесённым ею снегом — уходит в лёд «снежным льдом» (п.9). Поэтому за серию
    слой перерастал отсечку (``max_h_snow_m`` ≈ 10 см), а к целевому часу снега на льду
    нет. Отсечка читает целевое окно, а не весь ряд (FR-23), — и рейтинг этих двух
    фактов не путает: локация остаётся в зачёте.
    """
    item = _run(
        location_id="snowy",
        name="Снежное",
        hours=96,
        h_ice_m=0.05,
        snowfall_kg_m2=[1.0] * 12 + [0.0] * 84,
    )
    assert item.states.slush_hours > 0  # слой пропитывался водой
    assert item.states.max_h_snow_m > item.thresholds.snow_max_m
    assert item.states.points[-1].h_snow_m == pytest.approx(0.0)  # снежура домёрзла в лёд
    assert rank_locations([item]).excluded == ()


def test_thawing_in_last_24h_is_warning_or_exclusion() -> None:
    """Таяние за последние сутки: предупреждение, а с ``exclude_thawing`` — исключение (FR-25)."""
    item = _run(temps=[FROST_C] * 48 + [5.0] * 24)
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.status is RankingStatus.WARN
    assert WARNING_MELT_24H in [note.code for note in entry.warnings]

    excluded = rank_locations([item], params=RankingParams(exclude_thawing=True)).excluded
    assert excluded[0].exclusion is not None
    assert excluded[0].exclusion.code == EXCLUSION_THAWING_NOW


def test_above_zero_in_forecast_is_warning_or_exclusion() -> None:
    """Оттепель в окне: предупреждение, а с ``exclude_above_zero`` — исключение (FR-25, FR-39)."""
    item = _run(hours=48, temp_c=0.5)
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.h_ice_m >= item.thresholds.min_ice_m
    assert entry.status is RankingStatus.WARN
    assert [note.code for note in entry.warnings] == [WARNING_THAW_IN_FORECAST]

    excluded = rank_locations([item], params=RankingParams(exclude_above_zero=True)).excluded
    assert excluded[0].exclusion is not None
    assert excluded[0].exclusion.code == EXCLUSION_THAW_IN_FORECAST


def test_no_data_is_excluded() -> None:
    """Данных нет вовсе — исключение с причиной, а не падение прогона (FR-25)."""
    result = rank_locations([_run(hours=0)])
    assert result.ranked == ()
    assert result.best is None
    assert result.warning_lines == ()
    entry = result.excluded[0]
    assert entry.status is RankingStatus.EXCLUDED
    assert entry.target_time is None
    assert entry.exclusion is not None
    assert entry.exclusion.code == EXCLUSION_NO_DATA


def test_input_series_and_states_must_align() -> None:
    """Ряды данных и состояний обязаны совпадать по индексам: иначе целевой час — чужой."""
    item = _run(hours=24)
    short = integrate(
        item.series.to_forcing()[:12], model="energy", init_state=IceState(h_ice_m=0.10)
    )
    with pytest.raises(RankingError, match="совпадать"):
        RankingInput(location_id="x", name="Озеро X", series=item.series, states=short)


# --- Сортировка (FR-26) -------------------------------------------------------


def test_rank_order_is_by_ice_thickness() -> None:
    """Толщина льда — первый ключ порядка: толще лёд — выше место (FR-26)."""
    result = rank_locations(
        [
            _run(location_id="thin", name="Тонкое", hours=48, h_ice_m=0.08),
            _run(location_id="thick", name="Толстое", hours=48, h_ice_m=0.14),
            _run(location_id="middle", name="Среднее", hours=48, h_ice_m=0.11),
        ]
    )
    assert [entry.location_id for entry in result.ranked] == ["thick", "middle", "thin"]
    assert [entry.rank for entry in result.ranked] == [1, 2, 3]
    assert result.best is not None
    assert result.best.rank == 1


def test_sort_key_tie_breakers() -> None:
    """Тай-брейкеры FR-26 по порядку: снег, ATDD, морозные часы, ``hazards``, ``id``."""
    assert sort_key(_entry(h_ice_m=0.12)) < sort_key(_entry(h_ice_m=0.10))
    assert sort_key(_entry(m_snow_kg_m2=1.0)) < sort_key(_entry(m_snow_kg_m2=5.0))
    assert sort_key(_entry(atdd_c_day=0.5)) < sort_key(_entry(atdd_c_day=3.0))
    assert sort_key(_entry(frost_hours=20)) < sort_key(_entry(frost_hours=2))
    assert sort_key(_entry()) < sort_key(_entry(hazards=("родники",)))
    assert sort_key(_entry(location_id="a-lake")) < sort_key(_entry(location_id="b-lake"))


def test_hazards_tie_breaker_in_run() -> None:
    """При равном льде выше идёт локация без риск-флагов ``hazards`` (FR-26)."""
    result = rank_locations(
        [
            _run(location_id="risky", name="Родниковое", hours=48, hazards=("родники",)),
            _run(location_id="clean", name="Чистое", hours=48),
        ]
    )
    assert [entry.location_id for entry in result.ranked] == ["clean", "risky"]
    assert result.ranked[0].h_ice_m == pytest.approx(result.ranked[1].h_ice_m)
    assert result.ranked[1].hazards == ("родники",)


def test_full_tie_keeps_stable_order() -> None:
    """Полное равенство — порядок по ``location_id``: прогон воспроизводим (NFR-8)."""
    result = rank_locations([_run(location_id="b-lake"), _run(location_id="a-lake")])
    assert [entry.location_id for entry in result.ranked] == ["a-lake", "b-lake"]


def test_excluded_locations_keep_input_order_after_ranking() -> None:
    """Отчёт печатает рейтинг, а исключённые — после него, в порядке конфигурации (1.10)."""
    solid = _run(location_id="solid", name="Озеро Y", hours=12, h_ice_m=0.12)
    thin = _run(location_id="thin", name="Озеро X", hours=12, h_ice_m=0.03, min_ice_m=0.10)
    result = rank_locations([thin, solid])
    assert [entry.location_id for entry in result.entries] == ["solid", "thin"]
    assert [entry.rank for entry in result.ranked] == [1]
    assert not result.excluded[0].is_ranked


# --- Целевое окно и данные отчёта (FR-23, FR-26, FR-27) -----------------------


def test_window_metrics_and_daily_ice() -> None:
    """ATDD и суточная разбивка — по прогнозу, прирост — за последние сутки (FR-26, FR-27)."""
    item = _run()
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.atdd_c_day == pytest.approx(0.0)
    # Окно ранжирования — от начала прогноза до целевого часа (FR-24): стык без
    # момента прогона стоит на 08.01 в 00:00, это ещё ночь, значит цель — полдень
    # тех же суток, и морозных часов в окне 13 из 96.
    assert entry.target_day == date(2025, 1, 8)
    assert entry.frost_hours == 13
    assert entry.dh_24h_m == pytest.approx(
        entry.h_ice_m - item.states.points[entry.target_index - 24].h_ice_m
    )
    assert entry.dh_24h_m is not None and entry.dh_24h_m > 0.0
    assert len(entry.h_ice_daily_m) == FORECAST_HOURS // 24
    assert entry.ice_on(date(2025, 1, 8)) is not None
    assert entry.ice_on(date(2025, 1, 1)) is None  # архив в целевое окно не входит
    assert entry.h_ice_mm == pytest.approx(m_to_cm(entry.h_ice_m) * 10.0)
    assert entry.m_snow_kg_m2 == pytest.approx(0.0)


def test_forecast_from_narrows_the_target_window() -> None:
    """Без начала прогноза окном считается весь ряд: оттепель архива тоже видна (FR-23, FR-26)."""
    temps = [5.0] * 24 + [FROST_C] * 24
    whole = rank_locations([_run(temps=temps, forecast_from_hour=None)]).best
    forecast = rank_locations([_run(temps=temps, forecast_from_hour=24)]).best
    assert whole is not None and forecast is not None
    assert whole.atdd_c_day > 0.0
    assert WARNING_THAW_IN_FORECAST in [note.code for note in whole.warnings]
    assert forecast.atdd_c_day == pytest.approx(0.0)
    assert WARNING_THAW_IN_FORECAST not in [note.code for note in forecast.warnings]
    # «Последние сутки» перед полуднем заходят в тёплую часть ряда: таяние видно,
    # хотя в целевом окне оттепели уже нет (FR-25).
    assert [note.code for note in forecast.warnings] == [WARNING_MELT_24H]
    assert forecast.frost_hours == 13


def test_today_ice_is_end_of_archive() -> None:
    """«Лёд сегодня» — толщина на последнем часу архива, а не в целевой момент (FR-27).

    Колонка FR-27 показывает, насколько обстановка изменилась за прогноз, поэтому
    её величина обязана относиться к «сегодня» прогона: суточные итоги начинаются
    с первых суток окна, а толщина «до окна» берётся отдельно. Целевой момент при
    этом — ближайшие сутки от прогона (FR-24), то есть середина окна, а не его конец.
    """
    item = _run()
    result = rank_locations([item])
    entry = result.best
    assert entry is not None
    assert entry.target_index == ARCHIVE_HOURS + 12
    assert entry.h_ice_start_m == pytest.approx(item.states.points[ARCHIVE_HOURS - 1].h_ice_m)
    assert entry.h_ice_m == pytest.approx(item.states.points[entry.target_index].h_ice_m)
    assert entry.h_ice_start_m is not None
    assert entry.h_ice_start_m < entry.h_ice_m  # в мороз лёд к целевому моменту нарастает
    assert entry.h_ice_daily_m[0][0] == date(2025, 1, 8)  # сутки окна, не архивные
    assert entry.ice_on(date(2025, 1, 7)) is None  # последние сутки архива в окно не входят


def test_today_ice_absent_without_archive_before_window() -> None:
    """Окно с первого часа ряда: толщины «до окна» в ряду нет — ``None``, а не ноль (P7)."""
    item = _run(forecast_from_hour=None)
    entry = rank_locations([item]).best
    assert entry is not None
    assert entry.h_ice_start_m is None
    assert entry.h_ice_m > 0.0
    assert entry.h_ice_daily_m[0][0] == START.date()
