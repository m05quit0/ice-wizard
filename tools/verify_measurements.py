#!/usr/bin/env python
"""Сверка расчёта с полевыми замерами владельца — «прогноз против факта» (ICE-48, ICE-66).

Вопрос, на который отвечает инструмент: где модель расходится с тем, что владелец
видел на льду, и на сколько. Поводом стала ICE-112/ICE-122 (лёд и вода): прогноз
давал нулевую или очень тонкую толщину там, где наблюдение определило лёд заметной
толщины, и решать, чем это исправлять, нечем без числа.

Как считается. Замеры одной локации делятся на **отрезки** — от последнего
известного факта до следующего замера:

* первый отрезок начинается ``onset.season_start`` (льда нет — сезон только
  начался: лёд в нём появляется, когда вода отдаст теплоту, 1.8.B);
* дальше отрезок заводится **измеренной толщиной** предыдущего замера: это тот
  же приём, что у прогона (замер важнее расчёта, 1.6), но без подстановки
  проверяемого замера — иначе сверять было бы нечего;
* конец отрезка — час проверяемого замера: модель считается до него
  **включительно**, а факт в расчёт не подставляется: сравнивается то, что модель
  сказала о толщине, с тем, что владелец измерил.

Так каждый отрезок — это прогноз на срок от одного замера до другого, и ошибка по
нему честно говорит о качестве модели, а не о совпадении с подставленным числом.
Замеры без толщины льда (``ice_thickness_m`` не указан) факт не задают (P7), но их
снег в расчёт встаёт своим часом — снег владелец измеряет всегда (1.6).

Водный столб ведётся как в прогоне (1.8.B): ряд остывания воды считается от
``season_start`` по всему архиву, а на час старта отрезка берётся его значение —
так вода на отрезке продолжается с того места, где её застал факт. Отрезок,
заведённый измеренным льдом (толщина больше нуля), ставит столб у нуля: под
стоящим льдом вода у нуля, а не у температуры ряда остывания, который описывает
воду **без** льда (1.8.A, ICE-122).

Кроме ядра (``general.model``) тот же отрезок считают эмпирические пресеты
``stefan``/``ashton``/``ajne``: видно, попадает ли факт в «коридор» отчёта
(ICE-50) и который из методов ближе. Снег, таяние и прочие разделы конфига берутся
из самого конфига: сверка проверяет модель, а не другие настройки.

Запуск (сеть нужна: погода берётся у источника локации, тем же архивом, что у прогона)::

    .\\venv\\Scripts\\python.exe tools\\verify_measurements.py --config config.yaml
    .\\venv\\Scripts\\python.exe tools\\verify_measurements.py --json reports\\verify.json

Код возврата 0 — сверка выполнена; 1 — считать не удалось (нет погоды, нет
``onset.season_start`` и т. п.).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path

from icewizard.config import Config, ConfigError, LocationConfig, Measurement, load_config
from icewizard.models import PRESET_MODELS
from icewizard.onset import WaterColumn, water_temperature_series
from icewizard.pipeline import provider_points
from icewizard.providers.base import HourlySeries, ProviderError, SeriesError, hour_key
from icewizard.snow import SnowCover
from icewizard.state import IceState, StateSeed, integrate

#: Порядок вывода и сверки: ядро прогона, затем пресеты того же уравнения (ICE-50).
CORE = "ядро"


@dataclass(frozen=True)
class Check:
    """Одна сверка: модель против факта на конце отрезка."""

    location_id: str
    name: str
    stop: datetime
    """Час проверяемого замера, UTC — конец отрезка (включительно)."""

    days: float
    """Длина отрезка, суток: срок, на который модель была «прогнозом»."""

    measured_m: float
    """Измеренная толщина льда, м."""

    predicted_m: dict[str, float] = field(default_factory=dict)
    """Имя модели (ядро и пресеты) → толщина на конце отрезка, м."""

    def corridor(self) -> tuple[float, float]:
        """Границы «коридора» пресетов на конце отрезка, м."""
        values = [self.predicted_m[name] for name in PRESET_MODELS]
        return min(values), max(values)

    def cm(self, value_m: float) -> str:
        """Толщина строкой в сантиметрах — как в отчёте."""
        return f"{value_m * 100.0:.1f}".replace(",", ".")

    def cm_signed(self, value_m: float) -> str:
        """Толщина со знаком: ``+1.2`` / ``-3.4`` (сантиметры) — ошибка модели."""
        return f"{value_m * 100.0:+.1f}".replace(",", ".")

    def text(self) -> str:
        """Строка сверки: замер, ядро, коридор и попадание факта в него."""
        core = self.predicted_m[CORE]
        low, high = self.corridor()
        inside = "в коридоре" if low <= self.measured_m <= high else "ВНЕ коридора"
        models = ", ".join(
            f"{name} {self.cm(self.predicted_m[name])}" for name in PRESET_MODELS
        )
        return (
            f"  {self.stop.date().isoformat()} ({self.days:4.1f} сут): "
            f"факт {self.cm(self.measured_m):>5} см | ядро {self.cm(core):>5} см "
            f"({self.cm_signed(core - self.measured_m):>6}) | коридор "
            f"{self.cm(low)}…{self.cm(high)} см — {inside} ({models})"
        )


def _midnight(day: date) -> datetime:
    """Начало суток UTC: сезон считается календарными сутками (1.10)."""
    return datetime.combine(day, time(0, 0), tzinfo=timezone.utc)


def _water_column(
    config: Config,
    location: LocationConfig,
    cooling: tuple[float, ...],
    start_index: int,
    *,
    ice_on_water: bool,
) -> WaterColumn:
    """Водный столб на час старта отрезка (1.8.B).

    Ряд остывания воды считается от ``season_start`` по всему архиву, а столб берёт
    его значение на **начало** часа старта (последний посчитанный час до него) — так
    вода на отрезке продолжается с того места, где её застал факт. Отрезок, заведённый
    измеренным льдом, ставит столб у нуля: ряд остывания описывает воду **без** льда,
    а под стоящим льдом вода у нуля (1.8.A, ICE-122).
    """
    params = config.onset.params()  # вызывающий проверил, что onset задан
    if ice_on_water:
        return WaterColumn(depth_m=location.depth_m, params=params, temp_start_c=0.0)
    start_c = cooling[start_index - 1] if start_index > 0 and cooling else None
    return WaterColumn(depth_m=location.depth_m, params=params, temp_start_c=start_c)


def _seed(
    cover: SnowCover,
    measurement: Measurement,
    location: LocationConfig,
    index: int,
    *,
    h_ice_m: float | None,
) -> StateSeed:
    """Зерно замера (1.6): снег его слоем, лёд — когда толщина у замера известна.

    Снег замера «льда нет» (`ice_thickness_m: 0`) встаёт в воду снежурой, а не на лёд
    (1.8.E п.9) — тем же правилом, что в конвейере (``_observed_snow``).
    """
    on_water = measurement.ice_thickness_m is not None and measurement.ice_thickness_m <= 0.0
    return StateSeed(
        index=index,
        h_ice_m=h_ice_m,
        column=cover.column_from_depth(
            measurement.snow_depth_m, on_water=on_water, slush=measurement.slush
        ),
    )


def _leg_seeds(
    config: Config,
    location: LocationConfig,
    leg: HourlySeries,
    *,
    anchor: tuple[Measurement, float] | None,
    target: Measurement,
) -> tuple[StateSeed, ...]:
    """Зёрна отрезка: якорь начала и снег замеров внутри него (1.6, P7).

    Индекс зерна — позиция часа **в ряду отрезка**: его получает
    :func:`~icewizard.state.integrate`, и чужой индекс означал бы замер, который в
    расчёт не встал (ядро такое зерно отвергает, а не пропускает молча).

    Проверяемый замер зёрна не получает: он и есть факт, с которым сверяется конец
    отрезка, — подставь его в расчёт, и сверять стало бы нечего. Замеры без толщины
    льда фактом не являются (P7), но снег их в расчёт встаёт своим часом: снег
    владелец измеряет всегда (1.6). Снег выключен (``snow.enabled: false``) — зёрен
    нет: считать слой, которого модель не ведёт, нечем.
    """
    params = config.snow_params(location)
    if not params.enabled:
        return ()
    cover = SnowCover(params)
    zone = location.timezone
    index_of = {point.time_utc: index for index, point in enumerate(leg.points)}
    seeds: list[StateSeed] = []
    if anchor is not None:
        measurement, ice_m = anchor
        hour = hour_key(measurement.moment(zone))
        seeds.append(_seed(cover, measurement, location, index_of[hour], h_ice_m=ice_m))
    target_hour = hour_key(target.moment(zone))
    for measurement in location.measurements:
        hour = hour_key(measurement.moment(zone))
        if hour >= target_hour or hour not in index_of:
            continue
        if anchor is not None and measurement is anchor[0]:
            continue
        seeds.append(_seed(cover, measurement, location, index_of[hour], h_ice_m=None))
    return tuple(sorted(seeds, key=lambda seed: seed.index))


def _location_checks(
    config: Config, location: LocationConfig, *, now: datetime
) -> tuple[list[Check], list[str]]:
    """Сверить одну локацию: отрезки от факта до факта, ядро и пресеты (1.8.B, ICE-66).

    Возвращает строки сверки и оговорки о замерах, которые в сверку не вошли (P7):
    замер раньше ``season_start`` или позже доступного архива фактом для модели не
    является — сказать об этом обязан инструмент, а не молчание.
    """
    onset = config.onset
    assert onset is not None and onset.season_start is not None  # проверено в main
    provider_config = config.provider_for(location)
    provider = config.build_provider(provider_config)
    archive_point, _ = provider_points(provider_config)
    season_start = _midnight(onset.season_start)
    limit = hour_key(now)
    full = provider.fetch_archive(archive_point, season_start, limit)
    if full.first_utc is None:
        return [], [f"{location.id}: источник не отдал архива за сезон"]
    params = onset.params()
    cooling = water_temperature_series(
        full.to_forcing(),
        depth_m=location.depth_m,
        params=params,
        step_seconds=config.general.step_seconds,
    )
    index_of = {point.time_utc: index for index, point in enumerate(full.points)}
    ordered = sorted(location.measurements, key=lambda item: item.moment(location.timezone))
    facts = [item for item in ordered if item.ice_thickness_m is not None]
    checks: list[Check] = []
    notes: list[str] = []
    anchor: tuple[Measurement, float] | None = None
    for target in facts:
        stop = hour_key(target.moment(location.timezone))
        thickness = target.ice_thickness_m
        assert thickness is not None  # отобрано выше
        if stop not in index_of or stop > limit:
            notes.append(
                f"{location.id}: замер {stop.date().isoformat()} вне архива сезона "
                f"({full.first_utc.date().isoformat()}…{limit.date().isoformat()})"
            )
            continue
        start_hour = (
            season_start if anchor is None else hour_key(anchor[0].moment(location.timezone))
        )
        leg = full.window(start_hour, stop)
        seeds = _leg_seeds(config, location, leg, anchor=anchor, target=target)
        predicted: dict[str, float] = {}
        for name in (CORE, *PRESET_MODELS):
            model = config.model() if name == CORE else config.model(name)
            states = integrate(
                leg.to_forcing(),
                model=model,
                init_state=IceState(),
                step_seconds=config.general.step_seconds,
                melt=config.melt_params(),
                snow=config.snow_params(location),
                water=_water_column(
                    config,
                    location,
                    cooling,
                    index_of[start_hour],
                    ice_on_water=anchor is not None and anchor[1] > 0.0,
                ),
                seeds=seeds,
            )
            predicted[name] = states.h_ice_m
        checks.append(
            Check(
                location_id=location.id,
                name=location.name,
                stop=stop,
                days=(stop - start_hour).total_seconds() / 86400.0,
                measured_m=float(thickness),
                predicted_m=predicted,
            )
        )
        anchor = (target, float(thickness))
    return checks, notes


def _stats(checks: list[Check], name: str) -> tuple[int, float, float, float]:
    """``(точек, MAE см, смещение см, среднее отношение)`` по модели.

    Отношение считается только там, где факт не ноль (P7: делить на «льда нет»
    нечем), поэтому точек у отношения меньше — на печати это видно.
    """
    if not checks:
        return 0, 0.0, 0.0, 0.0
    diffs = [item.predicted_m[name] - item.measured_m for item in checks]
    mae = statistics.fmean(abs(diff) for diff in diffs) * 100.0
    bias = statistics.fmean(diffs) * 100.0
    ratios = [item.predicted_m[name] / item.measured_m for item in checks if item.measured_m > 0.0]
    return len(checks), mae, bias, statistics.fmean(ratios) if ratios else 0.0


def _print_location(rows: list[Check]) -> None:
    """Строки одной локации и её сводка по ядру (ICE-48)."""
    print(f"\n{rows[0].name} ({rows[0].location_id}) — точек {len(rows)}")
    for row in rows:
        print(row.text())
    _, mae, bias, ratio = _stats(rows, CORE)
    ratio_text = f"{ratio:.2f}" if ratio else "нет точек с фактом больше нуля"
    print(f"  ядро: MAE {mae:.1f} см, смещение {bias:+.1f} см, среднее отношение {ratio_text}")


def _by_length(checks: list[Check], name: str) -> None:
    """Ошибка по сроку «прогноза»: короткие отрезки против длинных (ICE-48).

    Срок отрезка — время от последнего известного факта до проверяемого замера. Он
    объясняет остаток: одно дело ошибиться на сутки вперёд, другое — на месяц.
    """
    groups = (
        ("до 3 суток", lambda days: days <= 3.0),
        ("3…10 суток", lambda days: 3.0 < days <= 10.0),
        ("свыше 10 суток", lambda days: days > 10.0),
    )
    for title, pick in groups:
        rows = [item for item in checks if pick(item.days)]
        if not rows:
            continue
        _, mae, bias, _ = _stats(rows, name)
        print(
            f"    {title:<14} точек {len(rows):>3}: MAE {mae:>5.1f} см, "
            f"смещение {bias:>+6.1f} см"
        )


def _print_summary(checks: list[Check]) -> None:
    """Сводка по всем точкам: модели, коридор и остаток по сроку отрезка (ICE-48, ICE-50)."""
    print(f"\nСводка по {len(checks)} точкам (толщина в сантиметрах):")
    print(f"  {'модель':<10} {'точек':>5} {'MAE':>7} {'смещение':>9} {'отношение':>9}")
    for name in (CORE, *PRESET_MODELS):
        count, mae, bias, ratio = _stats(checks, name)
        ratio_text = f"{ratio:.2f}" if ratio else "—"
        print(f"  {name:<10} {count:>5} {mae:>7.1f} {bias:>+9.1f} {ratio_text:>9}")
    inside = sum(
        1 for item in checks if item.corridor()[0] <= item.measured_m <= item.corridor()[1]
    )
    print(f"\n  факт внутри коридора пресетов: {inside} из {len(checks)} точек")
    print("  смещение по сроку отрезка («прогноз» от последнего факта):")
    _by_length(checks, CORE)


def _payload(checks: list[Check], *, now: datetime, config_path: str) -> dict[str, object]:
    """Сверка для машинного читателя: точка, срок, факт и толщины моделей (ICE-66)."""
    return {
        "now": now.isoformat(),
        "config": config_path,
        "points": [
            {
                "location_id": item.location_id,
                "name": item.name,
                "stop_utc": item.stop.isoformat(),
                "days": item.days,
                "measured_m": item.measured_m,
                "predicted_m": dict(item.predicted_m),
                "corridor_low_m": item.corridor()[0],
                "corridor_high_m": item.corridor()[1],
            }
            for item in checks
        ],
    }


def main(argv: list[str] | None = None) -> int:
    """Разобрать ключи, собрать сверку и напечатать её (код возврата 0/1)."""
    parser = argparse.ArgumentParser(
        description="Сверка расчёта ice-wizard с полевыми замерами владельца (ICE-66)."
    )
    parser.add_argument("--config", default="config.yaml", help="путь к конфигурации (YAML)")
    parser.add_argument("--now", help="момент сверки, YYYY-MM-DD (UTC); по умолчанию — сейчас")
    parser.add_argument("--json", help="куда сложить точки сверки (JSON)")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(f"ошибка конфигурации: {error}", file=sys.stderr)
        return 1
    onset = config.onset
    if onset is None or onset.season_start is None:
        print(
            "сверке нужен onset.season_start: раньше него сезон не начинается (1.8.B)",
            file=sys.stderr,
        )
        return 1
    now = (
        datetime.combine(date.fromisoformat(args.now), time(0, 0), tzinfo=timezone.utc)
        if args.now
        else datetime.now(timezone.utc)
    )

    checks: list[Check] = []
    failures: list[str] = []
    for location in config.locations:
        try:
            rows, notes = _location_checks(config, location, now=now)
        except (ProviderError, SeriesError) as error:
            failures.append(f"{location.id}: {error}")
            continue
        checks.extend(rows)
        for note in notes:
            print(f"оговорка: {note}", file=sys.stderr)
    if failures:
        print("без сверки остались: " + "; ".join(failures), file=sys.stderr)
    if not checks:
        print("точек сверки нет: ни один замер не дошёл до конца отрезка", file=sys.stderr)
        return 1

    checks.sort(key=lambda item: (item.location_id, item.stop))
    _print_summary(checks)
    print("\nПо локациям:")
    by_location: dict[str, list[Check]] = {}
    for check in checks:
        by_location.setdefault(check.location_id, []).append(check)
    for rows in by_location.values():
        _print_location(rows)
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = _payload(checks, now=now, config_path=args.config)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nточки сверки записаны: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


