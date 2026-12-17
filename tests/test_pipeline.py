"""Проверки конвейера 1.8.F: архив → состояние → прогноз → ранжирование → отчёт.

Конвейер собирает готовые части (источники 1.7, ядро 1.8.C, ранжирование 1.4.E,
отчёт шага 7) и добавляет к ним то, чего нет ни у одной части: раздельные точки
архива и прогноза (FR-03), старт расчёта по 1.8.A, окно отчёта (FR-15), стык
архива с прогнозом (FR-10, FR-16) и изоляцию сбоев (FR-32, FR-35). Источник в
проверках — заглушка, а момент прогона задаётся аргументом: сеть и «сейчас» в
тестах не участвуют (NFR-8).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from icewizard.config import Config, ProviderConfig, parse_config
from icewizard.models import PRESET_MODELS
from icewizard.pipeline import (
    LocationRun,
    PipelineError,
    PipelineNoDataError,
    RunOutcome,
    RunSettings,
    run_pipeline,
)
from icewizard.providers.base import (
    HourlyPoint,
    HourlySeries,
    NoDataError,
    ProviderError,
    ProviderPoint,
    SeriesKind,
    WeatherProvider,
    hour_key,
)
from icewizard.ranking import WARNING_SNOW_BLOCKED, RankingStatus
from icewizard.report import (
    CORRIDOR_NOTE,
    Report,
    build_chart,
    ranking_tables,
    render,
)
from icewizard.report.csv_out import all_days

UTC = timezone.utc
#: Момент прогона в проверках: позже даты замера примера конфига (2024-12-01).
NOW = datetime(2025, 1, 10, 9, 30, tzinfo=UTC)
EXAMPLE = Path(__file__).resolve().parent.parent / "config.example.yaml"
WIND_MS = 3.0
CLOUD = 0.5
WARM_C = 3.0
FROST_C = -12.0


# --- Конфиг и настройки -------------------------------------------------------


def _data() -> dict[str, Any]:
    """Пример конфига (1.6) как словарь: варианты собираются правкой полей."""
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _config(data: dict[str, Any] | None = None) -> Config:
    """Разобрать конфиг из словаря (путь до ошибок помечается как ``тест``)."""
    return parse_config(_data() if data is None else data, source="тест")


def _settings(**overrides: Any) -> RunSettings:
    """Настройки ``run``: трое суток от :data:`NOW`, архив глубиной 120 суток.

    Горизонт архива по умолчанию выключен: проверки окна отчёта говорят о самом
    окне, а горизонт включается поимённо — ``report_history_days`` (ICE-77).
    """
    arguments: dict[str, Any] = {
        "now": NOW,
        "days": 3,
        "history_days": 120,
        "report_history_days": 0,
    }
    arguments.update(overrides)
    return RunSettings.for_run(**arguments)


def _add_provider(data: dict[str, Any], provider_id: str) -> None:
    """Добавить источник-двойник в раздел ``providers``: тот же тип, другой ``id`` (FR-32).

    Вложенное описание принадлежит одному водоёму, поэтому второй источник (и сбой на нём)
    описывается в разделе: локация берёт его строкой ``provider: <id>``.
    """
    entry = dict(data["locations"][0]["provider"])
    entry["id"] = provider_id
    data.setdefault("providers", []).append(entry)


def _share_station(data: dict[str, Any], provider_id: str = "vdnh_shared") -> str:
    """Вынести источник первой локации в раздел ``providers`` и вернуть его ``id``.

    Так описывается одна станция на несколько водоёмов (FR-03): источник строится один раз,
    а локации ссылаются на него строкой.
    """
    entry = dict(data["locations"][0].pop("provider"))
    entry["id"] = provider_id
    data.setdefault("providers", []).append(entry)
    data["locations"][0]["provider"] = provider_id
    return provider_id


def _add_location(
    data: dict[str, Any],
    *,
    provider: str,
    location_id: str = "second",
    ice_thickness_m: float | None = None,
) -> None:
    """Добавить вторую локацию на источник ``provider`` из раздела ``providers`` (FR-03, FR-32)."""
    location = dict(data["locations"][0])
    location.update(id=location_id, name="Второе озеро", provider=provider)
    if ice_thickness_m is not None:
        location["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": ice_thickness_m}
    data["locations"].append(location)


def _report(outcome: RunOutcome) -> Report:
    """Отчёт прогона: успешный прогон отчёт всегда собирает (``Report | None`` — на сбой)."""
    report = outcome.report
    assert report is not None
    return report


# --- Заглушки источника и часов ------------------------------------------------


class _StubProvider:
    """Источник-заглушка: часы по расписанию, запись вызовов, сбой по требованию (FR-06).

    Архив отдаётся по запрошенному интервалу от ``t_from`` (``archive_skip_hours``
    сдвигает начало — так проверяется ограниченное покрытие), прогноз — от часа
    :attr:`now` на запрошенное число часов. Оба ряда сплошные: пропуски и
    десятиминутное разрешение rp5 проверяются в шагах источника (1.7).
    """

    id = "stub"
    type = "stub"
    attribution = "заглушка (тест)"
    #: Короткая подпись того же источника для сводки отчёта (FR-37, ICE-91): точка
    #: данных у каждого водоёма своя (FR-03), поэтому в общую подпись она не идёт.
    source_short = "заглушка — условия теста"

    def __init__(
        self,
        *,
        now: datetime = NOW,
        archive_temp_c: float = FROST_C,
        forecast_temp_c: float = FROST_C,
        archive_temp: Callable[[int], float | None] | None = None,
        archive_skip_hours: int = 0,
        forecast_hours: int | None = None,
        snowfall_kg_m2: float = 0.0,
        archive_error: Exception | None = None,
        forecast_error: Exception | None = None,
    ) -> None:
        self.now = now
        self.calls: list[tuple[str, ProviderPoint, datetime, datetime]] = []
        self._archive_temp = archive_temp if archive_temp is not None else _constant(archive_temp_c)
        self._forecast_temp = _constant(forecast_temp_c)
        self._archive_skip_hours = archive_skip_hours
        self._forecast_hours = forecast_hours
        self._snowfall_kg_m2 = snowfall_kg_m2
        self._archive_error = archive_error
        self._forecast_error = forecast_error

    def _point(self, time_utc: datetime, temp_c: float | None) -> HourlyPoint:
        """Час ряда: ветер и небо — как в проверках ранжирования (1.4.E)."""
        return HourlyPoint(
            time_utc=time_utc,
            temp_c=temp_c,
            wind_ms=WIND_MS,
            cloud_fraction=CLOUD,
            snowfall_kg_m2=self._snowfall_kg_m2 if self._snowfall_kg_m2 > 0.0 else None,
        )

    def fetch_archive(self, point: ProviderPoint, t_from: datetime, t_to: datetime) -> HourlySeries:
        """Архив с ``t_from`` (со сдвигом) до ``t_to`` включительно."""
        self.calls.append(("archive", point, t_from, t_to))
        if self._archive_error is not None:
            raise self._archive_error
        start = hour_key(t_from) + timedelta(hours=self._archive_skip_hours)
        hours = int((hour_key(t_to) - start).total_seconds() // 3600) + 1
        points = [
            self._point(start + timedelta(hours=index), self._archive_temp(index))
            for index in range(max(0, hours))
        ]
        if not points:
            raise NoDataError("заглушка: архива за интервал нет")
        return HourlySeries.from_points(
            points,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.ARCHIVE,
        )

    def fetch_forecast(self, point: ProviderPoint, hours: int) -> HourlySeries:
        """Прогноз от часа прогона на ``hours`` часов вперёд."""
        start = hour_key(self.now)
        last = start + timedelta(hours=max(0, hours - 1))
        self.calls.append(("forecast", point, start, last))
        if self._forecast_error is not None:
            raise self._forecast_error
        count = hours if self._forecast_hours is None else self._forecast_hours
        points = [
            self._point(start + timedelta(hours=index), self._forecast_temp(index))
            for index in range(max(0, count))
        ]
        if not points:
            raise NoDataError("заглушка: прогноза нет")
        return HourlySeries.from_points(
            points,
            source=self.attribution,
            source_short=self.source_short,
            kind=SeriesKind.FORECAST,
        )


def _constant(temp_c: float) -> Callable[[int], float]:
    """Расписание температуры-константы: ``index`` часа → температура."""
    return lambda index: temp_c


def _factory(
    providers: Mapping[str, WeatherProvider],
) -> Callable[[ProviderConfig], WeatherProvider]:
    """Фабрика источников по ``id`` записи конфига: прогон кэширует их по этому ключу."""
    return lambda config: providers[config.id]


def _warm_then_frost(index: int) -> float:
    """Температура архива: двадцать тёплых суток, дальше мороз — ледостав на 21-е сутки (1.8.B)."""
    return WARM_C if index < 20 * 24 else FROST_C


def _clock(*moments: datetime) -> Callable[[], datetime]:
    """Часы прогона: моменты выдаются по порядку, последний повторяется (NFR-8)."""
    remaining = list(moments)
    state = {"last": moments[-1]}

    def now() -> datetime:
        if remaining:
            state["last"] = remaining.pop(0)
        return state["last"]

    return now


# --- Обычный прогон -----------------------------------------------------------


def test_run_builds_ranked_report() -> None:
    """``run``: архив с даты замера, прогноз до конца окна, строка рейтинга и шапка отчёта."""
    config = _config()
    provider = _StubProvider()
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    assert outcome.generated_at == NOW
    assert outcome.failures == ()
    assert outcome.needs_attention is False
    report = _report(outcome)
    assert report.model.startswith("energy")  # ядро из general.model (+ ветвь таяния, 1.8.D)
    assert report.step_seconds == pytest.approx(3600.0)
    assert len(report.locations) == 1
    row = report.locations[0]
    assert row.meta.name == "Озеро Сенеж"
    assert row.meta.provider_id == "senezh"
    assert row.meta.provider_type == "rp5"
    assert row.meta.archive_attribution == provider.attribution
    assert report.thresholds.min_ice_m == pytest.approx(config.safety.min_ice_m)
    assert report.thresholds.snow_max_m == pytest.approx(config.snow.max_depth_m)
    assert "effective_temperature" not in report.model_params
    assert "conductance_base_w_m2k" in report.model_params
    # Архив просится с даты замера (1.8.A) и кончается часом прогона (FR-10).
    assert provider.calls[0] == (
        "archive",
        ProviderPoint(station_code="27612", latitude=55.83135, longitude=37.62204),
        datetime(2024, 12, 1, tzinfo=UTC),
        hour_key(NOW),
    )
    # Прогноз — своей точкой: пункт и координаты прогноза отличаются от станции (FR-03).
    kind, point, _, forecast_to = provider.calls[1]
    assert kind == "forecast"
    assert point.settlement == "Москва (ВДНХ)"
    assert (point.latitude, point.longitude) == (55.75583, 37.61778)
    assert forecast_to == datetime(2025, 1, 12, 23, tzinfo=UTC)
    assert "архив 55.83135/37.62204" in row.meta.point
    assert "прогноз 55.75583/37.61778" in row.meta.point
    assert row.meta.initial_state == "начальное состояние из конфига: лёд 8.0 см, дата 2024-12-01"
    assert row.meta.forecast_attribution == provider.attribution
    # Сводка источников (ICE-91) — короткой подписью и один раз: архив и прогноз здесь от
    # одной записи источника (один водоём — одна запись, FR-03), поэтому его имя и условия
    # стоят в отчёте единожды, а не дважды («архив + прогноз»), и без полной подписи ряда.
    assert row.meta.source_summary == provider.source_short
    assert provider.attribution not in row.meta.source_summary


def test_wind_drift_threshold_reaches_the_report_only_with_drift_on() -> None:
    """Порог сноса отчёт получает тогда, когда снос включён, и молчит о нём, когда выключен (P7).

    Порог сноса рисует картинка (1.8.E п.10, ICE-135), а берёт она его у отчёта:
    отчёт кладёт в строку локации порог её настроек снега — ``snow.wind_blow_threshold_ms``,
    — и рисует вёрстка только тот порог, который ей дан (P2). У прогона без сноса порога
    нет: линия обещала бы правило, которого прогон не применяет.
    """
    data = _data()
    plain = _report(
        run_pipeline(
            _config(data),
            _config(data).locations,
            settings=_settings(),
            provider_factory=_factory({"senezh": _StubProvider()}),
            clock=_clock(NOW),
        )
    )
    assert plain.locations[0].wind_blow_threshold_ms is None
    data["snow"]["wind_blow"] = True
    config = _config(data)
    assert config.snow.wind_blow is True
    blown = _report(
        run_pipeline(
            config,
            config.locations,
            settings=_settings(),
            provider_factory=_factory({"senezh": _StubProvider()}),
            clock=_clock(NOW),
        )
    )
    threshold = config.snow.wind_blow_threshold_ms
    assert threshold > 0.0
    assert blown.locations[0].wind_blow_threshold_ms == pytest.approx(threshold)


def test_report_window_covers_whole_run_window() -> None:
    """В отчёт попадает окно ``run`` целиком, а разогрев состояния до окна — нет (FR-15, ICE-73).

    Сутки разбивки — календарные в поясе локации, а окно задано сутками UTC:
    крайние сутки окна попадают в разбивку частично, и это видно по числу часов.
    """
    config = _config()
    provider = _StubProvider()
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    row = run.report
    assert row.first_utc == datetime(2025, 1, 10, tzinfo=UTC)
    assert row.last_utc == datetime(2025, 1, 12, 23, tzinfo=UTC)
    assert row.hours == 3 * 24
    assert row.gap_hours == 0
    assert row.coverage == pytest.approx(1.0)
    assert [day.day for day in row.daily] == [
        datetime(2025, 1, 10, tzinfo=UTC).date(),
        datetime(2025, 1, 11, tzinfo=UTC).date(),
        datetime(2025, 1, 12, tzinfo=UTC).date(),
        datetime(2025, 1, 13, tzinfo=UTC).date(),
    ]
    assert [day.hours for day in row.daily] == [21, 24, 24, 3]
    # Состояние заведено за 40 суток до окна — ранжирование видит те же часы, что отчёт.
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.start_estimated is False
    assert run.coverage_limited is False
    assert run.forecast_missing is False
    # Целевой час — полдень ближайших суток (FR-24): прогон начат 10.01 по МСК, значит
    # цель — полдень 11.01, то есть 11.01 09:00 UTC.
    assert run.entry.target_time == datetime(2025, 1, 11, 9, tzinfo=UTC)
    assert run.entry.h_ice_m > 0.0
    assert run.entry.rank == 1
    assert len(run.series.points) == run.states.steps == row.hours


def test_report_horizon_shows_archive_before_the_window() -> None:
    """Горизонт архива: отчёт и графики начинаются левее окна прогона (ICE-77).

    Окно прогона при этом не двигается: ``--days`` и целевой момент те же, растёт
    только показ слева, поэтому на графиках видно, как вёл себя лёд в предыдущие
    сутки. Сутки горизонта — те же календарные сутки разбивки, а часы ряда и
    состояния остаются одной длины (FR-15, FR-27, Q19).
    """
    config = _config()
    provider = _StubProvider()
    settings = _settings(report_history_days=3)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=settings,
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    run = outcome.runs[0]
    assert settings.report_text() == "2025-01-07…2025-01-12"
    assert settings.date_text() == "2025-01-10…2025-01-12"  # окно прогона прежнее
    row = run.report
    assert row.first_utc == datetime(2025, 1, 7, tzinfo=UTC)
    assert row.last_utc == datetime(2025, 1, 12, 23, tzinfo=UTC)
    assert [day.day for day in row.daily] == [
        date(2025, 1, day) for day in range(7, 14)
    ]
    assert [day.hours for day in row.daily] == [21, 24, 24, 24, 24, 24, 3]
    assert len(run.series.points) == run.states.steps == row.hours
    # Целевой час — полдень ближайших суток (FR-24), а не конец показа: ранжирование
    # смотрит на 11.01 по МСК (её полдень — 11.01 09:00 UTC), хотя на графике справа
    # видно и 12.01.
    assert run.entry.target_time == datetime(2025, 1, 11, 9, tzinfo=UTC)
    # На таблице мест те же сутки: подписи слева названы первой колонкой окна,
    # список справа — последней (ICE-100).
    tables = ranking_tables(_report(outcome))
    assert len(tables) == 1  # у локации прогона группа глубины одна
    chart = tables[0].chart
    assert chart.days[0] == date(2025, 1, 7)
    assert chart.days[chart.start_index] == date(2025, 1, 7)
    assert chart.days[chart.end_index] == chart.days[-1]


def test_chart_axis_covers_the_report_window() -> None:
    """Ось суток — окно отчёта: замер внутри окна не сдвигает столбцы (ICE-94).

    Ряд локации заводится часом замера (1.8.A), поэтому первые сутки окна
    остаются без часов вовсе, и в разбивке их нет (ICE-90). До ICE-94 ось картинки
    шла от первых суток разбивки: у этой локации она была короче окна, и её график
    сдвинулся бы относительно графиков остальных водоёмов прогона. Сутки без
    данных остаются пустыми столбцами (P7), а сутки оси у всех локаций одни.
    """
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2025-01-11", "ice_thickness_m": 0.08}
    config = _config(data)
    now = datetime(2025, 1, 12, 9, 30, tzinfo=UTC)
    provider = _StubProvider(now=now)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(now=now, start_date=date(2025, 1, 10)),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(now),
    )
    run = outcome.runs[0]
    row = run.report
    assert row.first_utc == datetime(2025, 1, 11, tzinfo=UTC)  # 11.01 03:00 МСК
    assert row.daily[0].day == date(2025, 1, 11)  # суток 10.01 в разбивке нет
    assert row.report_start == _settings(now=now, start_date=date(2025, 1, 10)).report_start
    assert row.report_end == _settings(now=now, start_date=date(2025, 1, 10)).window_end
    # Ось картинок и столбцы выгрузки покрывают всё окно: 10.01…13.01 пояса локации.
    assert row.axis_days() == tuple(date(2025, 1, day) for day in range(10, 14))
    chart = build_chart(row)
    assert chart is not None
    assert chart.days == row.axis_days()
    assert all_days(_report(outcome)) == row.axis_days()
    tables = ranking_tables(_report(outcome))
    assert len(tables) == 1  # сутки окна у локации прогона есть — таблица одна
    assert tables[0].chart.days[0] == date(2025, 1, 10)


def test_history_run_keeps_the_period_the_human_chose() -> None:
    """``history``: период называет человек, поэтому горизонт к нему не добавляется (ICE-77)."""
    settings = RunSettings.for_history(
        now=NOW, history_days=120, from_date=date(2025, 1, 1), to_date=date(2025, 1, 5)
    )
    assert settings.report_history_days == 0
    assert settings.report_start == settings.window_start
    assert settings.report_text() == settings.date_text() == "2025-01-01…2025-01-05"


def test_report_horizon_wider_than_history_digs_deeper() -> None:
    """Горизонт шире ``history_days``: архив просится глубже, правило ``min`` прежнее."""
    settings = _settings(days=1, history_days=2, report_history_days=5)
    assert settings.fetch_floor == datetime(2025, 1, 8, 9, tzinfo=UTC)
    assert settings.report_start == datetime(2025, 1, 5, tzinfo=UTC)
    assert settings.floor == datetime(2025, 1, 5, tzinfo=UTC)


def test_negative_report_horizon_is_settings_error() -> None:
    """Горизонт в сутках не бывает отрицательным (ICE-77)."""
    with pytest.raises(PipelineError, match="горизонт архива"):
        _settings(report_history_days=-1)


def test_corridor_matches_core_when_model_is_preset() -> None:
    """Модель прогона — пресет: его число в коридоре равно строке рейтинга (ICE-50, P7)."""
    data = _data()
    data["general"]["model"] = "stefan"
    config = _config(data)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    )
    run = outcome.runs[0]
    item = run.report
    corridor = item.corridor
    assert corridor is not None
    assert tuple(name for name, _ in corridor.values) == PRESET_MODELS
    # Тот же ряд, то же состояние старта, те же параметры — совпадение обязано быть точным.
    assert dict(corridor.values)["stefan"] == pytest.approx(item.entry.h_ice_m)
    assert item.entry.h_ice_m == pytest.approx(run.entry.h_ice_m)


def test_corridor_keeps_the_presets_over_warm_water() -> None:
    """Коридор не гаснет у водоёма, который ещё не остыл: пресеты воду не знают (ICE-123).

    Ядро спрашивает воду (1.8.B): в морозные сутки, пока ``T_w > 0``, лёд не встаёт, и в
    строке рейтинга стоит ноль. Пресеты — формулы роста по температуре воздуха (1.8.C):
    водного столба у них нет, и они растут с первого мороза. С гейтом коридор показывал
    бы ноли у каждого неостывшего водоёма — а он для того и считается, чтобы разброс
    моделей был виден (ICE-50, решение Q7).
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    # «Деревенская» стратегия называет дату по одному морозу (04.11), а вода доходит до
    # нуля только 05.11: до него мороз лёд не морозит (ворота 1.8.B, ICE-112).
    data["onset"]["strategy"] = "air_temp_negative"
    config = _config(data)
    now = datetime(2024, 11, 3, 9, 30, tzinfo=UTC)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(now=now, days=4, start_date=date(2024, 11, 3)),
        provider_factory=_factory(
            {"senezh": _StubProvider(now=now, archive_temp=_warm_then_frost)}
        ),
        clock=_clock(now),
    ).runs[0]
    # Целевой час — полдень ближайших суток по часам локации (FR-24): 04.11 09:00 UTC.
    assert run.entry.target_time == datetime(2024, 11, 4, 9, tzinfo=UTC)
    assert run.entry.h_ice_m == pytest.approx(0.0)  # ядру морозить нечего: вода тёплая
    corridor = run.report.corridor
    assert corridor is not None
    values = dict(corridor.values)
    assert tuple(values) == PRESET_MODELS
    assert all(h_ice_m > 0.0 for h_ice_m in values.values())  # а пресеты растут по морозу


def test_corridor_reaches_markdown_and_json() -> None:
    """Коридор доходит до ``md`` и ``json`` прогона, а консоль остаётся 1.10 (ICE-50)."""
    config = _config()
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    )
    report = _report(outcome)
    item = report.locations[0]
    corridor = item.corridor
    assert corridor is not None
    assert corridor.low_m <= corridor.high_m
    assert item.corridor_text == f"{corridor.range_text} ({corridor.models_text})"

    markdown = render(report, format="md")
    assert f"- **Коридор эмпирических методов:** {item.corridor_text}" in markdown
    assert CORRIDOR_NOTE in markdown

    payload = json.loads(render(report, format="json"))
    saved = payload["locations"][0]["corridor"]
    assert saved is not None
    assert set(saved["models"]) == set(PRESET_MODELS)
    assert saved["note"] == CORRIDOR_NOTE

    assert "Коридор" not in render(report, format="console")


def test_history_uses_archive_only() -> None:
    """``history``: прогноза нет, окно — запрошенный период, архив — до его конца (FR-16)."""
    config = _config()
    provider = _StubProvider()
    settings = RunSettings.for_history(
        now=NOW, history_days=120, from_date=date(2025, 1, 1), to_date=date(2025, 1, 5)
    )
    outcome = run_pipeline(
        config,
        config.locations,
        settings=settings,
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    assert [call[0] for call in provider.calls] == ["archive"]
    assert provider.calls[0][3] == datetime(2025, 1, 5, 23, tzinfo=UTC)
    row = _report(outcome).locations[0]
    assert row.first_utc == datetime(2025, 1, 1, tzinfo=UTC)
    assert row.last_utc == datetime(2025, 1, 5, 23, tzinfo=UTC)
    assert row.hours == 5 * 24
    assert row.forecast_from is None
    assert outcome.runs[0].forecast_from is None
    assert outcome.runs[0].forecast_missing is False
    assert outcome.needs_attention is False


def test_two_locations_share_one_station() -> None:
    """Две локации одной станции: источник строится один раз, рейтинг — по льду (FR-03, FR-26).

    Одна станция на два водоёма описывается в разделе ``providers``, а локации берут её
    строкой: у вложенного описания свой ``id`` был бы у каждой локации, и источник строился
    бы дважды.
    """
    data = _data()
    shared = _share_station(data)
    _add_location(data, provider=shared, ice_thickness_m=0.20)
    config = _config(data)
    provider = _StubProvider()
    built: list[str] = []

    def factory(provider_config: ProviderConfig) -> WeatherProvider:
        built.append(provider_config.id)
        return provider

    outcome = run_pipeline(
        config, config.locations, settings=_settings(), provider_factory=factory, clock=_clock(NOW)
    )
    assert built == [shared]  # источник построен один раз на две локации
    assert [call[0] for call in provider.calls] == ["archive", "forecast", "archive", "forecast"]
    rows = _report(outcome).locations
    assert [row.location_id for row in rows] == ["second", "senezh"]
    assert [row.entry.rank for row in rows] == [1, 2]
    # Ряд отчёта идёт по рейтингу, а ``runs`` — в порядке конфига (1.10).
    assert [run.location.id for run in outcome.runs] == ["senezh", "second"]
    assert [stats.location_id for stats in outcome.day_stats()] == ["senezh", "second"]
    assert outcome.day_stats()[1].min_ice_m == pytest.approx(0.07)


# --- Покрытие, стык и прогноз (FR-10, FR-15, FR-16, R-6) -----------------------


def test_history_depth_clamps_seed_and_marks_coverage() -> None:
    """Замер глубже ``general.history_days``: старт обрезан, покрытие ограничено (R-6)."""
    config = _config()
    provider = _StubProvider()
    settings = _settings(history_days=1)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=settings,
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    run = outcome.runs[0]
    assert settings.floor == datetime(2025, 1, 9, 9, tzinfo=UTC)
    assert provider.calls[0][2] == settings.floor  # архив просится не глубже глубины истории
    assert run.state_start == settings.floor
    assert run.coverage_limited is True
    assert "покрытие архива ограничено" in run.initial_note
    assert outcome.coverage_limited is True
    assert outcome.needs_attention is True
    assert "senezh: старт" in outcome.limited_text()


def test_archive_starting_late_limits_coverage() -> None:
    """Источник отдал архив позже запрошенного: расчёт начат с первого часа данных (R-6)."""
    config = _config()
    provider = _StubProvider(archive_skip_hours=72)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    assert provider.calls[0][2] == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.state_start == datetime(2024, 12, 4, tzinfo=UTC)
    assert run.coverage_limited is True
    assert run.initial_note.endswith("расчёт с 2024-12-04T00:00:00+00:00")


def test_short_forecast_clips_the_window() -> None:
    """Прогноз короче окна: отчёт кончается последним часом ряда, но прогноз не «пропал» (FR-16)."""
    config = _config()
    provider = _StubProvider(forecast_hours=12)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    assert run.forecast_from == datetime(2025, 1, 10, 10, tzinfo=UTC)
    assert run.report.first_utc == datetime(2025, 1, 10, tzinfo=UTC)
    assert run.report.last_utc == datetime(2025, 1, 10, 20, tzinfo=UTC)
    assert run.forecast_missing is False
    assert run.entry.target_time == datetime(2025, 1, 10, 20, tzinfo=UTC)


def test_missing_forecast_keeps_run_alive() -> None:
    """Прогноза нет: локация считается по архиву, отчёт собирается, прогон помечен (FR-16)."""
    config = _config()
    provider = _StubProvider(forecast_error=NoDataError("на пункт нет прогноза"))
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    assert outcome.failures == ()
    assert outcome.forecast_missing is True
    assert outcome.needs_attention is True
    assert [call[0] for call in provider.calls] == ["archive", "forecast"]
    run = outcome.runs[0]
    assert run.forecast_missing is True
    assert run.forecast_from is None
    assert "прогноза нет: на пункт нет прогноза" in run.report.meta.forecast_attribution
    # Источником окна прогноз не стал (FR-16): сводка называет только архив, а причина
    # пропажи прогноза остаётся оговоркой локации — это два разных факта.
    assert run.report.meta.source_summary == provider.source_short
    assert "прогноза нет" not in run.report.meta.source_summary
    assert run.report.first_utc == datetime(2025, 1, 10, tzinfo=UTC)
    assert run.report.last_utc == hour_key(NOW)
    assert run.report.hours == 10  # 00:00…09:00 UTC
    assert run.entry.target_time == hour_key(NOW)


# --- Сбои и остановка прогона (FR-32, FR-34, FR-35) ---------------------------


def test_failed_location_does_not_stop_run() -> None:
    """Сбой одного источника не срывает прогон: локация — в сбоях, остальные считаются (FR-32)."""
    data = _data()
    _add_provider(data, "broken")
    _add_location(data, provider="broken")
    config = _config(data)
    good = _StubProvider()
    broken = _StubProvider(archive_error=NoDataError("станция не отдала наблюдений"))
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": good, "broken": broken}),
        clock=_clock(NOW),
    )
    assert outcome.partial is True
    assert outcome.needs_attention is True
    assert [run.location.id for run in outcome.runs] == ["senezh"]
    assert [row.location_id for row in _report(outcome).locations] == ["senezh"]
    failure = outcome.failures[0]
    assert (failure.location_id, failure.name) == ("second", "Второе озеро")
    assert "станция не отдала наблюдений" in failure.text()
    assert "Второе озеро (second)" in outcome.failures_text()
    # Сбой уходит и в отчёт: по нему видно, что водоём не «не посчитан», а потерян (ICE-83).
    dropped = _report(outcome).dropped
    assert [(item.location_id, item.name) for item in dropped] == [("second", "Второе озеро")]
    assert "станция не отдала наблюдений" in dropped[0].message
    assert "НЕ ВОШЛИ В ОТЧЁТ" in render(_report(outcome), format="md")
    assert "Второе озеро (second) — станция не отдала наблюдений" in render(
        _report(outcome), format="md"
    )


def test_no_data_at_all_raises() -> None:
    """Ни одной посчитанной локации: ``PipelineNoDataError`` с причинами по локациям (FR-35)."""
    data = _data()
    _add_provider(data, "broken")
    _add_location(data, provider="broken")
    config = _config(data)
    broken = _StubProvider(archive_error=ProviderError("источник молчит"))
    with pytest.raises(PipelineNoDataError) as error:
        run_pipeline(
            config,
            config.locations,
            settings=_settings(),
            provider_factory=_factory({"senezh": broken, "broken": broken}),
            clock=_clock(NOW),
        )
    assert "данных нет ни по одной" in str(error.value)
    assert len(error.value.failures) == 2
    assert "источник молчит" in error.value.details()


def test_empty_location_list_is_error() -> None:
    """Пустой список локаций — ошибка настроек, а не пустой отчёт (FR-02)."""
    with pytest.raises(PipelineError, match="список локаций пуст"):
        run_pipeline(_config(), (), settings=_settings(), clock=_clock(NOW))


def test_max_runtime_stops_remaining_locations() -> None:
    """``--max-runtime``: не успевшая локация попадает в сбои, посчитанная остаётся (FR-34)."""
    data = _data()
    _add_provider(data, "second_vdnh")
    _add_location(data, provider="second_vdnh")
    config = _config(data)
    provider = _StubProvider()
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider, "second_vdnh": provider}),
        clock=_clock(NOW, NOW + timedelta(seconds=600)),
        max_runtime_s=1.0,
    )
    assert [run.location.id for run in outcome.runs] == ["senezh"]
    assert outcome.partial is True
    assert outcome.failures[0].location_id == "second"
    assert "остановлен по --max-runtime" in outcome.failures[0].message
    assert outcome.generated_at == NOW + timedelta(seconds=600)


# --- Рейтинг и переключатели отчёта (FR-23, FR-26, FR-27, 1.8.D) ---------------


def test_snow_deeper_than_cutoff_keeps_location_in_ranking() -> None:
    """Снег глубже отсечки: локация остаётся в рейтинге с пометкой (FR-23, ICE-116)."""
    config = _config()
    provider = _StubProvider(snowfall_kg_m2=2.0)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    row = _report(outcome).locations[0]
    assert row.entry.rank == 1
    assert row.rank_text == "1"
    assert row.entry.status is RankingStatus.WARN
    assert WARNING_SNOW_BLOCKED in [note.code for note in row.entry.warnings]
    assert row.daily[-1].h_snow_m > config.snow.max_depth_m
    # Статистика суток про снег не знает и считает только лёд (A-9): пометка о снеге
    # места не отнимает, и счётчик суток тот же. Сутки целевого окна — календарные в
    # поясе локации: их четыре, а не три (ICE-73).
    assert outcome.runs[0].day_stats().text() == "4 из 4 суток (лёд ≥ 7.0 см)"


def test_no_melt_switch_keeps_growth_only_model() -> None:
    """``--no-melt``: ядро считает только рост, ветвь таяния не подключается (1.8.D)."""
    config = _config()
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(with_melt=False),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    )
    assert _report(outcome).model == "energy"


# --- Рендер отчёта (шаг 7 конвейера) -------------------------------------------


def test_report_renders_in_all_formats() -> None:
    """Отчёт конвейера печатается всеми форматами шага 7 без доработок на месте (FR-30)."""
    config = _config()
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    )
    for format in ("console", "md", "csv", "json"):
        text = render(_report(outcome), format=format)
        assert "Сенеж" in text or "senezh" in text


# --- Начальное состояние (1.8.A) ----------------------------------------------


def test_auto_start_names_onset_and_keeps_the_row_from_the_season() -> None:
    """``initial_state: auto``: ряд идёт от начала сезона, а найденный ледостав назван (1.8.A).

    Ледостав ряд не заводит (ICE-111): у локации без замера суток до него не было
    вовсе — на графике левее ледостава стояла пустая бумага, а в таблице рейтинга
    пустые клетки. Вода приходит в расчёт из своего ряда остывания (``_water_column``
    тянет его по всему архиву), поэтому рост начинается в тот же час, что нашёл
    ``find_onset``, — ряд просто длиннее, а лёд тот же.
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["onset"]["strategy"] = "air_temp_negative"
    config = _config(data)
    # Двадцать тёплых суток, дальше мороз: суточная средняя переходит через ноль на 21-е сутки.
    provider = _StubProvider(archive_temp=_warm_then_frost)
    outcome = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    )
    run = outcome.runs[0]
    # Архив просится с начала сезона: раньше ледостава искать нечего (1.6).
    assert provider.calls[0][2] == datetime(2024, 10, 15, tzinfo=UTC)
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    assert "ледостав 2024-11-04" in run.initial_note
    assert "начальное состояние оценено" in run.initial_note
    assert run.start_estimated is True
    assert run.coverage_limited is False
    assert run.entry.h_ice_m > 0.0


def test_auto_start_counts_the_days_before_onset() -> None:
    """Сутки до найденного ледостава в ряду есть — с погодой и разбивкой, а не дырой (ICE-111).

    Горизонт архива показывает окно шире прогона, и вместе с ним — дни до ледостава.
    Раньше ряд начинался ледоставом, и у локации без замера этих суток не было вовсе:
    в разбивке отчёта и в таблице рейтинга на их месте стояли дыры. В этих данных до
    ледостава тепло (+3 °C), поэтому лёд в тех сутках нулевой, а в мороз он идёт за
    водой (ICE-112): «деревенская» стратегия ``air_temp_negative`` называет дату по
    одному морозу и воду не спрашивает, а лёд её слушается — столб 1.8.B доходит до
    нуля 05.11, рост начинается с того часа. Сутки читаются полднем, поэтому в полдень
    05.11 льда ещё нет, а с полудня 06.11 он виден.
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["onset"]["strategy"] = "air_temp_negative"
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        # Окно прогона (05.11…10.11) позже ледостава, а горизонт отчёта (5 суток)
        # показывает и дни до него: 31.10…10.11.
        settings=_settings(
            now=datetime(2024, 11, 12, 9, 30, tzinfo=UTC),
            days=6,
            start_date=date(2024, 11, 5),
            report_history_days=5,
        ),
        provider_factory=_factory({"senezh": _StubProvider(archive_temp=_warm_then_frost)}),
        clock=_clock(datetime(2024, 11, 12, 9, 30, tzinfo=UTC)),
    ).runs[0]
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    assert run.series.first_utc == datetime(2024, 10, 31, tzinfo=UTC)
    # Сутки до ледостава посчитаны и стоят в разбивке: льда в них нет, а не «данных нет».
    days = {row.day: row for row in run.report.daily}
    assert len(days) == 12  # 31.10…11.11: окно отчёта и последний его час
    assert min(days) == date(2024, 10, 31)
    assert max(days) == date(2024, 11, 11)
    assert days[date(2024, 10, 31)].h_ice_m == pytest.approx(0.0)
    assert days[date(2024, 11, 3)].h_ice_m == pytest.approx(0.0)
    # И в мороз лёд стоит нулём, пока вода теплее нуля (1.8.B, ICE-112): морозить нечего,
    # новый лёд вода отняла бы тут же. Стратегия назвала дату по одному морозу, вода
    # дошла до нуля позже — и с её часа лёд пошёл.
    assert "ледостав 2024-11-04" in run.initial_note
    assert days[date(2024, 11, 4)].h_ice_m == pytest.approx(0.0)
    # Сутки читаются полднем: вода доходит до нуля 05.11 днём, и в полдень 05.11 льда
    # ещё нет — рост виден с полудня 06.11.
    assert days[date(2024, 11, 5)].h_ice_m == pytest.approx(0.0)
    assert days[date(2024, 11, 6)].h_ice_m > 0.0
    # Снизу лёд в этих данных не теряет: как только он встал, столб уже у нуля (1.8.D).
    assert run.states.ice_melted_in_water_m == pytest.approx(0.0)


def test_measurement_returns_ice_to_measured_thickness() -> None:
    """Наблюдение до окна возвращает лёд к измеренному, а до него идёт расчёт (1.6, 1.8.A).

    Ряд заводится раньше наблюдения (``initial_state``) — по тем же данным, что и без
    замеров: наблюдение важнее состояния, но только с своего часа. Поэтому замер в
    отчёте назван не началом ряда, а возвратом к измеренной толщине, и часы до него
    посчитаны: по ним и видно, что модель успела насчитать (P7).
    """
    data = _data()
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.03, "ice_thickness_m": 0.11},
        {"date": "2025-01-20", "snow_depth_m": 0.05, "ice_thickness_m": 0.25},  # позже окна
    ]
    config = _config(data)
    provider = _StubProvider()
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    # Архив просится с начального состояния, а не с часа замера: ряд идёт своим ходом (1.8.A).
    assert provider.calls[0][2] == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert "начальное состояние из конфига: лёд 8.0 см" in run.initial_note
    assert "замер 2024-12-20 09:00 MSK (лёд 11.0 см, снег 3.0 см)" in run.initial_note
    assert "расчёт до него идёт своим ходом" in run.initial_note
    assert run.start_estimated is False
    # Хроника замеров: замер вернул лёд к измеренному, а замер января остался вне окна.
    assert run.report.measurements[0].starts is False
    assert run.report.measurements[0].ice_reset is True
    assert run.report.measurements[0].applied_at == datetime(2024, 12, 20, 6, tzinfo=UTC)
    assert "2024-12-20 09:00 MSK — снег 3.0 см, лёд 11.0 см" in run.report.measurements_text
    assert run.report.measurements[1].applied is False
    assert run.report.measurements[1].applied_at is None
    assert "2025-01-20 00:00 MSK — снег 5.0 см, лёд 25.0 см" in run.report.measurements_text
    # Следа в расчёте строка не несёт: запись называет одни данные (1.10).
    assert "не вошёл" not in run.report.measurements_text


def test_ice_at_the_start_keeps_the_water_at_zero() -> None:
    """Лёд на воде — вода под ним у нуля, а не 4 °C (1.8.B, ICE-112).

    Столб 1.8.B начинается температурой своего ряда остывания, а раньше ряда — оценкой
    ``onset.water_temp_start_c`` (4 °C после осеннего перемешивания); обе описывают воду
    **без** льда. У локации со льдом в ``initial_state`` эта вода ела бы уже стоящий лёд
    снизу (1.8.D): под льдом она у нуля, и лёд не тает — расчёт начинается с той же
    толщины, что задал конфиг.
    """
    config = _config()
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(report_history_days=45),  # окно заходит за начало ряда
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    ).runs[0]
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.states.points[0].water_temp_c == pytest.approx(0.0)
    assert run.states.ice_melted_in_water_m == pytest.approx(0.0)
    assert run.states.points[0].h_ice_m >= 0.08  # лёд не тоньше заданного: снизу не съеден


def test_measurement_in_the_middle_keeps_the_water_at_zero() -> None:
    """Замер внутри ряда возвращает столб к нулю, а не только старт (1.6, 1.8.A, 1.8.B).

    Ряд заведён авто-стартом от начала сезона, а наблюдение встаёт в него своим часом
    (ICE-111). Столб 1.8.B ведёт ряд остывания воды **без** льда: у глубокого водоёма
    он теплее нуля ещё недели после ледостава, и без возврата к нулю вода ела бы
    измеренный лёд снизу (1.8.D). Замер важнее расчёта (1.6), поэтому с его часа вода
    под льдом у нуля: лёд не тает, а идёт своим ходом.
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.0, "ice_thickness_m": 0.10}
    ]
    config = _config(data)
    hour = datetime(2024, 12, 20, 6, tzinfo=UTC)  # 09:00 MSK
    # До замера тепло (вода ещё не отдала теплоту), с его часа — мороз.
    warm_until = int((hour - datetime(2024, 10, 15, tzinfo=UTC)).total_seconds() // 3600)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(report_history_days=25),  # окно отчёта заходит за замер (ICE-77)
        provider_factory=_factory(
            {
                "senezh": _StubProvider(
                    archive_temp=lambda index: WARM_C if index < warm_until else FROST_C
                )
            }
        ),
        clock=_clock(NOW),
    ).runs[0]
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    index = next(i for i, point in enumerate(run.series.points) if point.time_utc == hour)
    assert run.states.points[index - 1].h_ice_m == pytest.approx(0.0)  # до замера лёд не встал
    assert run.states.points[index].water_temp_c == pytest.approx(0.0)
    assert run.states.points[index].ice_melted_in_water_m == pytest.approx(0.0)
    assert run.states.ice_melted_in_water_m == pytest.approx(0.0)  # снизу не съедено ничего
    assert run.states.points[index].h_ice_m >= 0.10  # лёд не тоньше измеренного
    assert run.states.points[-1].h_ice_m > run.states.points[index].h_ice_m


def test_calculated_hours_stay_before_measurement_hour() -> None:
    """До часа замера стоят часы расчёта, а сам час возвращает лёд к измеренному (1.6).

    Ради этого ряд и заводится раньше наблюдения: до него дорожки показывают то, что
    успела насчитать модель, а с его часа — счёт от измеренного, и на картинке это
    излом (P7: без часов до замера левая часть дорожек была бы пустой).
    """
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": 0.08}
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.03, "ice_thickness_m": 0.11}
    ]
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(report_history_days=25),  # окно отчёта заходит за замер (ICE-77)
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    ).runs[0]
    # Сутки до замера — в отчёте: расчёт виден и в разбивке, и в дорожках погоды (ICE-90).
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.report.daily[0].day == date(2024, 12, 16)
    # Час замера (09:00 MSK = 06:00 UTC) берёт лёд из наблюдения, час до него — расчёт.
    # Точка часа — состояние на конец часа, поэтому у самого часа к замеру добавлен
    # один шаг роста; расхождение в миллиметр — это он, а не подмена наблюдения.
    hour = datetime(2024, 12, 20, 6, tzinfo=UTC)
    index = next(i for i, point in enumerate(run.series.points) if point.time_utc == hour)
    assert run.states.points[index].h_ice_m == pytest.approx(0.11, abs=1e-3)
    assert run.states.points[index - 1].h_ice_m > 0.11


def test_measurement_without_ice_zeroes_ice_and_seeds_slush() -> None:
    """Замер «льда нет» обнуляет лёд и заводит снежуру: под снегом вода, а не лёд (1.6, 1.8.E п.9).

    Ряд здесь заведён конфигом раньше замера, поэтому замер — не старт, а возврат
    льда к измеренному: с его часа лёд обнулён по наблюдению, а снег замера встал не
    на лёд, а в воду — снежурой (п.9). Она не сходит и не копится: часть её к тому же
    часу уходит в лёд, поэтому одной проверки «льда нет» мало — отчёт говорит, куда
    делся снег (P7), а толщина льда видна в ряду.
    """
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": 0.08}
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "hour": 9, "snow_depth_m": 0.04, "ice_thickness_m": 0.0}
    ]
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(report_history_days=25),  # окно отчёта заходит за замер (ICE-77)
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    ).runs[0]
    hour = datetime(2024, 12, 20, 6, tzinfo=UTC)  # 09:00 MSK
    index = next(i for i, point in enumerate(run.series.points) if point.time_utc == hour)
    assert run.report.measurements[0].ice_reset is True
    assert run.report.measurements[0].starts is False
    assert run.report.measurements[0].values_text == "льда нет, снежура 4.0 см"
    assert "2024-12-20 09:00 MSK — льда нет, снежура 4.0 см" in run.report.measurements_text
    assert "замер 2024-12-20 09:00 MSK (льда нет, снежура 4.0 см)" in run.initial_note
    assert "расчёт до него идёт своим ходом" in run.initial_note
    # Час до замера — расчёт (08:00 MSK), сам час начинает счёт с обнулённого льда.
    assert run.states.points[index - 1].h_ice_m > 0.08
    assert run.states.points[index].h_ice_m < 0.02
    # Снег замера не сошёл: 4 см × 300 кг/м³ (плотность наблюдения) — 12 кг/м², и часть
    # их уже в лёд: снежура домёрзла (п.9), поэтому слой снега стал меньше своей массы.
    applied = run.states.points[index]
    assert applied.slush is True
    assert applied.m_water_kg_m2 > 0.0
    assert 0.0 < applied.m_snow_kg_m2 < 0.04 * 300.0
    assert run.states.slush_hours > 0


def test_measurement_slush_soaks_the_layer_on_ice() -> None:
    """Поле ``slush`` в замере: снег пропитан водой — снежура на льду (1.6, 1.8.E п.9).

    Лёд 20 см держит над водой куда больше, чем слой замера (3 см × 300 кг/м³): такой
    снег лёд сам не топит, и без поля ``slush`` слой остался бы сухим. Но владелец
    видел мокрый снег своими глазами, и наблюдение важнее критерия затопления (п.9):
    слой заводится пропитанным, его вода мёрзнет первой и уходит в лёд вместе с
    унесённым в лёд снегом. Поэтому в том же прогоне без поля лёд к концу часа тоньше,
    а снега в слое больше.
    """
    hour = datetime(2024, 12, 20, 6, tzinfo=UTC)  # 09:00 MSK

    def _observe(*, slush: bool) -> LocationRun:
        data = _data()
        data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": 0.20}
        data["locations"][0]["measurements"] = [
            {
                "date": "2024-12-20",
                "hour": 9,
                "snow_depth_m": 0.03,
                "ice_thickness_m": 0.20,
                "slush": slush,
            }
        ]
        config = _config(data)
        return run_pipeline(
            config,
            config.locations,
            settings=_settings(report_history_days=25),  # окно отчёта заходит за замер (ICE-77)
            provider_factory=_factory({"senezh": _StubProvider()}),
            clock=_clock(NOW),
        ).runs[0]

    wet, dry = _observe(slush=True), _observe(slush=False)
    index = next(i for i, point in enumerate(wet.series.points) if point.time_utc == hour)
    record = wet.report.measurements[0]
    assert record.slush is True
    assert record.values_text == "снежура 3.0 см, лёд 20.0 см"
    assert "2024-12-20 09:00 MSK — снежура 3.0 см, лёд 20.0 см" in wet.report.measurements_text
    assert "снежура 3.0 см" in wet.initial_note  # строка старта говорит теми же словами
    seeded, plain = wet.states.points[index], dry.states.points[index]
    assert seeded.slush is True and seeded.m_water_kg_m2 > 0.0
    assert seeded.m_snow_kg_m2 < plain.m_snow_kg_m2
    assert seeded.h_ice_m > plain.h_ice_m
    assert dry.report.measurements[0].slush is False
    assert dry.report.measurements[0].values_text == "снег 3.0 см, лёд 20.0 см"


def test_measurement_slush_depth_soaks_only_the_named_bottom() -> None:
    """``slush_depth_m`` в замере: пропитан названный низ слоя, верх остаётся сухим (ICE-132).

    Замер говорит не только «мокро», но и «сколько»: ``{snow_depth_m: 0.03,
    slush_depth_m: 0.01}`` — три сантиметра снега, из них нижний пропитан водой.
    Заводить такой слой надо так же, как снежуру без толщины, но воды в нём ровно
    на названный низ (:meth:`~icewizard.snow.SnowCover.soaked_to_depth`), поэтому
    в состоянии видно и мокрую часть (``h_slush_m``), и сухой верх над ней (1.8.E п.9).
    Отчёт называет обе величины: по одному числу не прочитать, весь слой мокрый или
    его низ (P7, 1.10).
    """
    hour = datetime(2024, 12, 20, 6, tzinfo=UTC)  # 09:00 MSK

    def _observe(slush_depth_m: float) -> LocationRun:
        data = _data()
        data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": 0.20}
        record: dict[str, Any] = {
            "date": "2024-12-20",
            "hour": 9,
            "snow_depth_m": 0.03,
            "ice_thickness_m": 0.20,
        }
        if slush_depth_m > 0.0:
            record["slush_depth_m"] = slush_depth_m
        data["locations"][0]["measurements"] = [record]
        config = _config(data)
        return run_pipeline(
            config,
            config.locations,
            settings=_settings(report_history_days=25),  # окно отчёта заходит за замер (ICE-77)
            provider_factory=_factory({"senezh": _StubProvider()}),
            clock=_clock(NOW),
        ).runs[0]

    wet, dry = _observe(0.01), _observe(0.0)
    index = next(i for i, point in enumerate(wet.series.points) if point.time_utc == hour)
    observed = wet.report.measurements[0]
    assert observed.slush_depth_m == pytest.approx(0.01)
    assert observed.values_text == "снежура 1.0 см, всего снега 3.0 см, лёд 20.0 см"
    assert "2024-12-20 09:00 MSK — снежура 1.0 см, всего снега 3.0 см, лёд 20.0 см" in (
        wet.report.measurements_text
    )
    # Строка старта расчёта говорит о слое теми же словами, что список замеров (P2).
    assert "снежура 1.0 см, всего снега 3.0 см" in wet.initial_note
    # В расчёт слой встал пропитанным: часть его мокрая, а над ней снег остался сухим.
    seeded, plain = wet.states.points[index], dry.states.points[index]
    assert seeded.slush is True and seeded.m_water_kg_m2 > 0.0
    assert 0.0 < seeded.h_slush_m < seeded.h_snow_m
    # Без толщины тот же замер даёт сухой слой: вода в него не пришла, и толщины мокрого
    # низа у записи нет — по нулю видно, что замер о таком не говорил (P7).
    assert plain.slush is False and plain.m_water_kg_m2 == pytest.approx(0.0)
    assert plain.h_slush_m == pytest.approx(0.0)
    assert dry.report.measurements[0].slush_depth_m == pytest.approx(0.0)
    assert dry.report.measurements[0].values_text == "снег 3.0 см, лёд 20.0 см"


def test_measurement_starts_row_when_configured_state_is_later() -> None:
    """Позже наблюдения заводить расчёт нечем: ряд начинается с замера (1.8.A).

    Раньше наблюдения часов нет — ``initial_state`` сам позже него, — поэтому замер
    остаётся стартом ряда: заводить расчёт «задним числом» не из чего, и выдумывать
    историю нельзя (P7).
    """
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-25", "ice_thickness_m": 0.12}
    data["locations"][0]["measurements"] = [
        {"date": "2024-12-20", "snow_depth_m": 0.03, "ice_thickness_m": 0.11}
    ]
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    ).runs[0]
    assert run.state_start == datetime(2024, 12, 19, 21, tzinfo=UTC)  # 20.12 00:00 MSK
    assert run.report.measurements[0].starts is True
    assert run.report.measurements[0].ice_reset is False
    assert "2024-12-20 00:00 MSK — снег 3.0 см, лёд 11.0 см" in run.report.measurements_text


def test_modelled_onset_later_than_measurement_keeps_the_row_earlier() -> None:
    """Ледостав, найденный позже наблюдения, ряд не укорачивает: до метки идут расчётные часы.

    Ряд заводится началом сезона (1.8.A, ICE-111), поэтому наблюдение возвращает лёд к
    измеренному своим часом, а левее метки стоят посчитанные часы. Прежнее укорачивание
    ряда до часа замера выбрасывало левую часть окна: на графике левее зелёной метки не
    было ни погоды, ни расчёта, ни излома (ICE-110, P7).
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["onset"]["strategy"] = "air_temp_negative"
    data["locations"][0]["measurements"] = [
        {"date": "2024-11-01", "hour": 9, "snow_depth_m": 0.03, "ice_thickness_m": 0.11}
    ]
    config = _config(data)
    provider = _StubProvider(archive_temp=_warm_then_frost)
    run = run_pipeline(
        config,
        config.locations,
        # Окно прогона (05.11…10.11) позже замера, а горизонт отчёта (5 суток) показывает
        # и дни до него: 31.10…10.11. Так замер остаётся наблюдением до окна (1.6), а
        # картинка обязана покрыть и часы левее его часа.
        settings=_settings(
            now=datetime(2024, 11, 12, 9, 30, tzinfo=UTC),
            days=6,
            start_date=date(2024, 11, 5),
            report_history_days=5,
        ),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(datetime(2024, 11, 12, 9, 30, tzinfo=UTC)),
    ).runs[0]
    # Архив просится с начала сезона, а не с часа замера: ряд идёт своим ходом (1.8.A).
    assert provider.calls[0][2] == datetime(2024, 10, 15, tzinfo=UTC)
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    # Окно отчёта начинается раньше часа замера: данные левее метки есть (график не пуст).
    assert run.series.first_utc == datetime(2024, 10, 31, tzinfo=UTC)
    assert run.report.daily[0].day == date(2024, 10, 31)
    assert "ледостав 2024-11-04" in run.initial_note
    # Час до замера — расчёт (лёд модели по погоде), сам час берёт лёд из наблюдения.
    hour = datetime(2024, 11, 1, 6, tzinfo=UTC)  # 09:00 MSK
    index = next(i for i, point in enumerate(run.series.points) if point.time_utc == hour)
    assert run.states.points[index - 1].h_ice_m == pytest.approx(0.0)
    assert run.states.points[index].h_ice_m == pytest.approx(0.11, abs=1e-3)
    assert run.report.measurements[0].starts is False
    assert run.report.measurements[0].ice_reset is True
    assert "2024-11-01 09:00 MSK — снег 3.0 см, лёд 11.0 см" in run.report.measurements_text


def test_observation_without_thickness_keeps_start_and_seeds_snow() -> None:
    """Наблюдение без толщины льда старт не двигает, а снег заводит (1.6, 1.8.A).

    Лёд берётся авто-стартом от начала сезона (найденный ледостав только назван,
    ICE-111), поэтому архив просится как обычно, а слой снега приходит с даты
    наблюдения: масса слоя к окну та же, что в наблюдении (мороз без осадков, FR-22),
    а толщина меньше — слой уплотнился.
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["onset"]["strategy"] = "air_temp_negative"
    data["locations"][0]["measurements"] = [{"date": "2024-12-20", "snow_depth_m": 0.03}]
    config = _config(data)
    provider = _StubProvider(archive_temp=_warm_then_frost)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    assert provider.calls[0][2] == datetime(2024, 10, 15, tzinfo=UTC)
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    assert "замер 2024-12-20 00:00 MSK: снег 3.0 см, толщина льда не измерена" in run.initial_note
    assert "авто: поиск ледостава" in run.initial_note
    assert "снег наблюдения" not in run.initial_note  # слой встал на свой час — молча
    # Масса 0.03 м × 100 кг/м³ (плотность свежего снега — умолчание наблюдения, 1.6).
    assert run.states.m_snow_kg_m2 == pytest.approx(3.0)
    assert run.states.h_snow_m < 0.03
    assert run.entry.h_ice_m > 0.0
    assert run.start_estimated is True  # лёд оценён авто-стартом, а не измерен


def test_observation_without_thickness_keeps_configured_start() -> None:
    """С наблюдением без толщины льда расчёт идёт от ``initial_state``, а не от замера (1.8.A)."""
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "ice_thickness_m": 0.08}
    data["locations"][0]["measurements"] = [{"date": "2024-12-20", "snow_depth_m": 0.05}]
    config = _config(data)
    provider = _StubProvider()
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": provider}),
        clock=_clock(NOW),
    ).runs[0]
    assert provider.calls[0][2] == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert "замер 2024-12-20 00:00 MSK: снег 5.0 см, толщина льда не измерена" in run.initial_note
    assert "начальное состояние из конфига: лёд 8.0 см" in run.initial_note
    # 0.05 м × 100 кг/м³ — слой лёгкий, но масса та же, что в наблюдении (1.6).
    assert run.states.m_snow_kg_m2 == pytest.approx(5.0)
    assert run.start_estimated is False  # лёд из конфига, как и без наблюдения


@pytest.mark.parametrize(
    ("slush", "verdict"),
    [
        (True, ""),
        (
            False,
            "снег наблюдения 2024-11-01 00:00 MSK не удержался: на этот час модель льда не видит",
        ),
    ],
    ids=["снежура", "без-снежуры"],
)
def test_observation_before_onset_says_the_fate_of_the_snow(slush: bool, verdict: str) -> None:
    """Замер до ледостава: льда в тот час нет, и судьба слоя названа (1.8.E п.5, п.9).

    Ряд идёт от начала сезона (ICE-111), поэтому наблюдение встаёт своим часом, а лёд
    там ещё нулевой: вода тепла, и роста нет. Со снежурой (``snow.slush: true``) слой
    встаёт мокрым и держится в воде (п.9) — отчёт молчит, потому что наблюдение встало
    на свой час; без снежуры сухой слой над водой не держится вовсе (п.5) — и об этом
    сказано, а не умолчано (P7).
    """
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    data["onset"]["strategy"] = "air_temp_negative"
    data["locations"][0]["measurements"] = [{"date": "2024-11-01", "snow_depth_m": 0.04}]
    data["snow"]["slush"] = slush
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider(archive_temp=_warm_then_frost)}),
        clock=_clock(NOW),
    ).runs[0]
    assert run.state_start == datetime(2024, 10, 15, tzinfo=UTC)
    if verdict:
        assert verdict in run.initial_note
    else:
        assert "снег наблюдения" not in run.initial_note
    assert run.report.measurements[0].snow_reset is True
    assert run.states.m_snow_kg_m2 == pytest.approx(0.0)


def test_water_temperature_seed_counts_ice_from_zero() -> None:
    """Старт «от температуры воды»: модель воду не хранит, лёд считается с нуля (1.8.A)."""
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "water_temp_c": 0.4}
    config = _config(data)
    run = run_pipeline(
        config,
        config.locations,
        settings=_settings(),
        provider_factory=_factory({"senezh": _StubProvider()}),
        clock=_clock(NOW),
    ).runs[0]
    assert "вода 0.4 °C" in run.initial_note
    assert run.start_estimated is True
    assert run.state_start == datetime(2024, 12, 1, tzinfo=UTC)
    assert run.entry.h_ice_m > 0.0


def test_run_gives_the_calculation_a_water_column() -> None:
    """Столб 1.8.B в прогоне: тёплая вода съедает снегопад, а без ``onset`` — нет (ICE-103).

    Столб собирается из раздела ``onset`` и средней глубины водоёма: ряд остывания
    тянется по архиву, а старт берёт его значение на ``state_start`` — водоём приходит
    в расчёт не с 4 °C, а с той температуры, до которой остыл к началу окна. Пока эта
    температура выше нуля, снег, попавший в воду, тает в ней, и слоя над водой нет.
    Раздела ``onset`` нет — нет и столба: снег над водой ложится снежурой, как раньше (P7).
    """
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "water_temp_c": 0.4}
    config = _config(data)
    settings = _settings()
    warm = _StubProvider(archive_temp_c=WARM_C, forecast_temp_c=WARM_C, snowfall_kg_m2=0.4)
    wet = run_pipeline(
        config,
        config.locations,
        settings=settings,
        provider_factory=_factory({"senezh": warm}),
        clock=_clock(NOW),
    ).runs[0]
    assert wet.states.water_temp_c is not None and wet.states.water_temp_c > 0.0
    assert wet.states.snow_melted_in_water_kg_m2 > 0.0
    assert wet.states.m_snow_kg_m2 == pytest.approx(0.0)
    # Тот же прогон, но без раздела ``onset``: считать остывание нечем — и снег остаётся.
    data = _data()
    data["locations"][0]["initial_state"] = {"date": "2024-12-01", "water_temp_c": 0.4}
    del data["onset"]
    config = _config(data)
    cold = _StubProvider(archive_temp_c=WARM_C, forecast_temp_c=WARM_C, snowfall_kg_m2=0.4)
    dry = run_pipeline(
        config,
        config.locations,
        settings=settings,
        provider_factory=_factory({"senezh": cold}),
        clock=_clock(NOW),
    ).runs[0]
    assert dry.states.water_temp_c is None
    assert dry.states.m_snow_kg_m2 > 0.0
    assert dry.states.snow_melted_in_water_kg_m2 == pytest.approx(0.0)


def test_auto_without_onset_is_error() -> None:
    """``auto`` без раздела ``onset`` — невозможность расчёта (код 2), а не сбой данных."""
    data = _data()
    data["locations"][0]["initial_state"] = "auto"
    del data["onset"]
    config = _config(data)
    with pytest.raises(PipelineError, match="onset"):
        run_pipeline(
            config,
            config.locations,
            settings=_settings(),
            provider_factory=_factory({"senezh": _StubProvider()}),
            clock=_clock(NOW),
        )
