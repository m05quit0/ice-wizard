"""Командная строка ice-wizard — точка входа ``icewizard`` и ``python -m icewizard``.

Интерфейс объявлен заранее (1.9, см. README). Реализованы ``selfcheck`` (эталоны
формул), ``validate``/``locations`` (работа с конфигурацией, FR-05), ``run`` и
``history`` (конвейер 1.8.F и вывод отчёта: FR-27…FR-30, FR-33…FR-35) и ``fetch``
(что источник отдаёт по окну прогона).

Что здесь решается:

* **Ключи** — только объявленные в 1.9: выбор локаций (``--location``, ``--all``),
  окно (``--start-date``/``--days`` у ``run``, ``--from``/``--to`` у ``history``),
  переопределения конфига на один прогон (``--model``, ``--target-day``), вывод
  (``--out``) и эксплуатация (``--quiet``, ``--debug``, ``--dry-run``, ``--lock``,
  ``--max-runtime``, ``--offline``/``--refresh``).
* **Вывод** — через :func:`icewizard.report.render`: второй вёрстки отчёта нет (P2).
  ``console`` печатается в stdout, ``file[:PATH]`` пишется в файл (FR-30), а ``{date}``
  в пути — штамп момента расчёта по минутам в поясе ``delivery.time_zone`` (FR-30).
  Файлы всегда пишутся в UTF-8, а потоки консоли переводятся в замену непечатаемых символов: русская
  консоль Windows (cp866/cp1251) не знает «→», «≥» и «…», и печать отчёта падала бы
  ``UnicodeEncodeError`` вместо вывода (FR-33). У ``md`` рядом с отчётом кладутся
  картинки (ICE-73, ICE-79): графики водоёмов ``img/<имя отчёта>/<location_id>.png``
  и таблица мест ``img/<имя отчёта>/ranking.png``, ссылки в отчёте
  относительные — отчёт с картинками пересылают одним каталогом.
* **Коды возврата** (FR-35) — ``0`` успех, ``1`` внутренняя ошибка, ``2`` ошибка
  настроек (конфиг, ключи, невозможный по настройкам прогон), ``3`` данных нет,
  ``4`` частичный успех: сбой части локаций, ограниченное покрытие архива или
  пропавший прогноз — код для автоматизации.

Сеть и время берутся только у конвейера: ``cli.py`` заказывает прогон и печатает
готовый :class:`~icewizard.report.Report`.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, LocationConfig, load_config
from .models import MODEL_REGISTRY
from .pipeline import (
    PipelineError,
    PipelineNoDataError,
    RunOutcome,
    RunSettings,
    provider_points,
    run_pipeline,
    utc_now,
)
from .providers.base import ProviderError, SeriesError
from .ranking import RankingError, TargetDay, local_zone
from .report import (
    FILE_FORMATS,
    RANKING_IMAGE_KEY,
    RANKING_IMAGE_NAME,
    Report,
    chart_name,
    chart_png,
    ranking_png,
    render,
)
from .selfcheck import run_selfcheck

__all__ = [
    "EXIT_CONFIG_ERROR",
    "EXIT_ERROR",
    "EXIT_NO_DATA",
    "EXIT_OK",
    "EXIT_PARTIAL",
    "build_parser",
    "main",
]

EXIT_OK = 0
#: Внутренняя ошибка: непредвиденный сбой (при ``--debug`` — с traceback, FR-33).
EXIT_ERROR = 1
#: Ошибка настроек: конфигурация, ключи или невозможный по настройкам прогон (FR-05).
EXIT_CONFIG_ERROR = 2
#: Данных нет: ни одна локация не получила ряд от источника (FR-32, FR-35).
EXIT_NO_DATA = 3
#: Частичный успех: не все локации получили данные (FR-35).
EXIT_PARTIAL = 4

#: Путь к конфигурации по умолчанию (FR-01); переопределяется ключом ``--config``.
DEFAULT_CONFIG = "config.yaml"

#: Ключ вывода в файл: ``file`` — путь из ``delivery.file.path``, ``file:PATH`` — свой (FR-30).
FILE_PREFIX = "file:"

#: Способы вывода без параметров (FR-29): путь файла берётся из конфига (FR-30).
BARE_OUTPUTS: frozenset[str] = frozenset({"console", "file"})

#: Подкаталог картинок рядом с отчётом: ``reports/img/<имя отчёта>/*.png`` (ICE-73).
IMAGES_DIR = "img"

#: Подпись ключа ``--config``: она одинакова у всех команд.
CONFIG_HELP = "путь к конфигурации (YAML)"

#: Команды работы с конфигурацией: проверка и печать списка локаций (FR-05, FR-35).
CONFIG_COMMANDS: dict[str, str] = {
    "validate": "проверка конфига: обязательные поля, диапазоны, ссылки (код 2 при ошибке)",
    "locations": "список локаций и источников данных из конфига",
}

RUN_HELP = "основной сценарий: архив → расчёт → прогноз → ранжирование → вывод"
HISTORY_HELP = "реконструкция прошедшего периода по архиву, без прогноза"
FETCH_HELP = "что источник отдаёт по окну прогона (кэш данных — ICE-30)"


class CliUsageError(ValueError):
    """Ключи или настройки прогона не согласованы — код возврата 2 (FR-35)."""


class CliBusyError(RuntimeError):
    """Прогон уже идёт: повторный запуск не накладывается — код возврата 1 (FR-34)."""


class Lock:
    """Блокировка повторного запуска ``--lock``: файл ``<config>.lock`` (FR-34).

    Файл занимается атомарно (``O_EXCL``) рядом с конфигом, в него пишется момент
    старта и pid — по нему видно, кто держит блокировку. Автоснятия «просроченной»
    блокировки нет: это защита от наложения запусков, а не восстановление после
    сбоя, и молчаливое снятие чужого файла опаснее сообщения об ошибке.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def take(cls, config_path: str, *, now: datetime) -> Lock:
        """Занять блокировку рядом с конфигом; занято — :class:`CliBusyError`."""
        path = Path(f"{config_path}.lock")
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            holder = ""
            try:
                holder = path.read_text(encoding="utf-8").strip()
            except OSError:  # содержимое нужно только для сообщения
                holder = ""
            note = f" — {holder}" if holder else ""
            raise CliBusyError(
                f"прогон уже идёт (--lock): {path}{note}; "
                "если запуск оборвался, удалите файл блокировки вручную"
            ) from error
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(f"icewizard {__version__}; старт {now.isoformat()}; pid {os.getpid()}\n")
        return cls(path)

    def release(self) -> None:
        """Снять блокировку; файла нет — не ошибка (запуск один)."""
        self.path.unlink(missing_ok=True)


def _iso_date(value: str) -> date:
    """Разобрать дату ключа (``ГГГГ-ММ-ДД``); ошибка формата — код возврата 2 (1.9)."""
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"ожидается дата ГГГГ-ММ-ДД, получено {value!r}"
        ) from error


def _add_config_key(command: argparse.ArgumentParser) -> None:
    """Ключ ``--config``: конфиг нужен всем командам, кроме ``selfcheck`` (FR-01)."""
    command.add_argument("--config", default=DEFAULT_CONFIG, help=CONFIG_HELP)


def _add_selection_keys(command: argparse.ArgumentParser) -> None:
    """Выбор локаций: ``--location`` (повторяемый) и ``--all`` (FR-02)."""
    command.add_argument(
        "--location",
        action="append",
        metavar="ID",
        help="локация конфига (ключ повторяется); по умолчанию — все локации",
    )
    command.add_argument("--all", action="store_true", help="все локации конфига")


def _add_override_keys(command: argparse.ArgumentParser) -> None:
    """Переопределения конфига на один прогон: модель и целевой день (1.9)."""
    command.add_argument(
        "--model",
        choices=sorted(MODEL_REGISTRY),
        help="модель роста/таяния вместо general.model (1.8.C)",
    )
    command.add_argument(
        "--target-day",
        metavar="last|+Nd|date:ДАТА",
        help="целевой день ранжирования вместо ranking.target_day (FR-24)",
    )


def _add_output_keys(command: argparse.ArgumentParser) -> None:
    """Вывод: ``--out``, тишина, отладка и холостой прогон (FR-29, FR-33)."""
    command.add_argument(
        "--out",
        metavar="СПОСОБЫ",
        help="способы вывода через запятую: console, file[:PATH] "
        "(по умолчанию — delivery.out из конфига)",
    )
    command.add_argument(
        "--quiet",
        action="store_true",
        help="не печатать отчёт в stdout: предупреждения и ошибки остаются видны (FR-33)",
    )
    command.add_argument(
        "--debug",
        action="store_true",
        help="подробный лог и полный traceback при сбое (FR-33)",
    )
    command.add_argument(
        "--dry-run",
        action="store_true",
        help="посчитать отчёт, но не писать файлы",
    )


def _add_runtime_keys(command: argparse.ArgumentParser) -> None:
    """Эксплуатация: блокировка, предел времени и работа с данными (FR-34, 1.9)."""
    command.add_argument(
        "--lock",
        action="store_true",
        help="блокировка от наложения запусков: файл <config>.lock (FR-34)",
    )
    command.add_argument(
        "--max-runtime", type=float, metavar="СЕК", help="предел времени прогона (FR-34)"
    )
    command.add_argument(
        "--offline",
        action="store_true",
        help="только кэш, без сети (кэш данных — ICE-30)",
    )
    command.add_argument(
        "--refresh",
        action="store_true",
        help="обновить данные источника (кэш данных — ICE-30)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Собрать разбор аргументов командной строки."""
    parser = argparse.ArgumentParser(
        prog="icewizard",
        description="Прогноз и ранжирование мест для катания на естественном льду.",
    )
    parser.add_argument("--version", action="version", version=f"icewizard {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="КОМАНДА")

    selfcheck = subparsers.add_parser(
        "selfcheck",
        help="прогон внутренних эталонов формул (без внешних данных)",
        description="Прогон 31 эталона первоисточников на функциях пакета.",
    )
    selfcheck.set_defaults(handler="selfcheck")

    for name, help_text in CONFIG_COMMANDS.items():
        command = subparsers.add_parser(name, help=help_text, description=help_text)
        command.add_argument("--config", default=DEFAULT_CONFIG, help="путь к конфигурации (YAML)")
        command.set_defaults(handler=name)

    run = subparsers.add_parser("run", help=RUN_HELP, description=RUN_HELP)
    _add_config_key(run)
    _add_selection_keys(run)
    _add_override_keys(run)
    run.add_argument(
        "--start-date",
        type=_iso_date,
        metavar="ДАТА",
        help="первый день окна прогона: по умолчанию сегодня (UTC), может быть в прошлом",
    )
    run.add_argument(
        "--days",
        type=int,
        metavar="N",
        help=(
            "длина окна от --start-date, сутки (по умолчанию general.forecast_days; "
            "левее окна отчёт показывает general.report_history_days суток архива)"
        ),
    )
    _add_output_keys(run)
    _add_runtime_keys(run)
    run.set_defaults(handler="run")

    history = subparsers.add_parser("history", help=HISTORY_HELP, description=HISTORY_HELP)
    _add_config_key(history)
    _add_selection_keys(history)
    _add_override_keys(history)
    history.add_argument(
        "--from",
        dest="from_date",
        type=_iso_date,
        metavar="ДАТА",
        help="первый день периода (по умолчанию — general.history_days суток до --to)",
    )
    history.add_argument(
        "--to",
        dest="to_date",
        type=_iso_date,
        metavar="ДАТА",
        help="последний день периода: по умолчанию сегодня (UTC)",
    )
    _add_output_keys(history)
    _add_runtime_keys(history)
    history.set_defaults(handler="history")

    fetch = subparsers.add_parser("fetch", help=FETCH_HELP, description=FETCH_HELP)
    _add_config_key(fetch)
    _add_selection_keys(fetch)
    fetch.add_argument("--start-date", type=_iso_date, metavar="ДАТА", help="начало запроса архива")
    fetch.add_argument(
        "--days",
        type=int,
        metavar="N",
        help="длина окна, сутки (по умолчанию general.forecast_days)",
    )
    fetch.add_argument("--quiet", action="store_true", help="не печатать, что пришло")
    fetch.add_argument(
        "--debug", action="store_true", help="подробный лог и полный traceback при сбое"
    )
    fetch.set_defaults(handler="fetch")

    return parser


def _load(path: str) -> Config | None:
    """Прочитать конфиг; при ошибке сообщить в stderr и вернуть ``None`` (код 2)."""
    try:
        return load_config(path)
    except ConfigError as exc:
        print(f"icewizard: ошибка конфигурации: {exc}", file=sys.stderr)
        return None


def _initial_state_note(location: LocationConfig) -> str:
    """Описание стартового состояния локации для команды ``locations`` (1.6)."""
    state = location.initial_state
    if state.kind == "ice_thickness":
        return f"замер {state.date}: {state.ice_thickness_m or 0.0:g} м"
    if state.kind == "water_temp":
        return f"температура воды {state.date}: {state.water_temp_c or 0.0:g} °C"
    return "авто: расчёт от начала сезона"


def _run_validate(path: str) -> int:
    """``icewizard validate``: проверить конфиг и вернуть 0 или 2 (FR-05)."""
    config = _load(path)
    if config is None:
        return EXIT_CONFIG_ERROR
    print(f"конфигурация корректна: {config.source}")
    print(f"  версия схемы: {config.version}; модель: {config.general.model}")
    print(f"  провайдеров: {len(config.providers)}; локаций: {len(config.locations)}")
    for provider in config.providers:
        print(
            f"  провайдер {provider.id}: {provider.type},"
            f" станция {provider.station_code}, архив {provider.archive}"
        )
    for location in config.locations:
        thresholds = location.thresholds
        print(
            f"  локация {location.id}: лёд {thresholds.min_ice_m:g} м,"
            f" комфортно {thresholds.comfortable_ice_m:g} м,"
            f" снег {thresholds.snow_max_m:g} м, {location.timezone}"
        )
    return EXIT_OK


def _run_locations(path: str) -> int:
    """``icewizard locations``: водоёмы, их источники данных и пороги (FR-35)."""
    config = _load(path)
    if config is None:
        return EXIT_CONFIG_ERROR
    print(f"конфигурация: {config.source}")
    print(
        f"модель: {config.general.model}; пояс по умолчанию: {config.general.timezone};"
        f" горизонт прогноза: {config.general.forecast_days} сут"
    )
    for location in config.locations:
        provider = config.provider_for(location)
        thresholds = location.thresholds
        print()
        print(f"{location.id} — {location.name}")
        print(
            f"    координаты: {location.lat:.5f}, {location.lon:.5f};"
            f" глубина {location.depth_m:g} м; пояс {location.timezone}"
        )
        print(f"    провайдер: {provider.id} ({provider.type}, станция {provider.station_code})")
        print(f"      архив: {provider.archive}; прогноз: {provider.forecast}")
        print(f"    старт: {_initial_state_note(location)}")
        print(
            f"    пороги: лёд {thresholds.min_ice_m:g} м,"
            f" комфортно {thresholds.comfortable_ice_m:g} м,"
            f" снег {thresholds.snow_max_m:g} м"
        )
        if location.hazards:
            print(f"    опасности: {'; '.join(location.hazards)}")
    return EXIT_OK


def _configure_logging(config: Config, args: argparse.Namespace) -> None:
    """Настроить лог прогона: ``--debug``/``--quiet`` важнее ``general.log_level`` (FR-33).

    Лог идёт в stderr, поэтому stdout остаётся отчёту: под ``--quiet`` в stdout не
    попадает ничего, а предупреждения и ошибки видны в логе. Файл с ротацией
    появится вместе с логированием (ICE-46) — здесь только уровень и поток.
    """
    if args.debug:
        level = logging.DEBUG
    elif args.quiet:
        level = logging.WARNING
    else:
        level = int(getattr(logging, config.general.log_level.upper(), logging.INFO))
    logging.basicConfig(
        level=level, stream=sys.stderr, format="%(levelname)s ice-wizard: %(message)s"
    )


def _select_locations(config: Config, args: argparse.Namespace) -> tuple[LocationConfig, ...]:
    """Локации прогона: ``--location`` (повторяемый) или все из конфига (FR-02)."""
    requested = list(args.location or ())
    if requested and args.all:
        raise CliUsageError("--all и --location вместе: выберите что-то одно")
    if not requested:
        return config.locations
    known = {location.id: location for location in config.locations}
    unknown = [item for item in requested if item not in known]
    if unknown:
        available = ", ".join(sorted(known))
        raise CliUsageError(f"локации нет в конфиге: {', '.join(unknown)}; доступны: {available}")
    return tuple(known[item] for item in dict.fromkeys(requested))


def _override(config: Config, args: argparse.Namespace) -> Config:
    """Применить ключи, переопределяющие конфиг на один прогон (1.9).

    Меняются только ``general.model`` и ``ranking.target_day``: остальное приходит
    из конфига, а подмена прочих настроек ключами прятала бы, что считалось.
    """
    general, ranking = config.general, config.ranking
    if args.model is not None:
        general = replace(general, model=args.model)
    if args.target_day is not None:
        try:
            TargetDay.parse(args.target_day)
        except RankingError as error:
            raise CliUsageError(f"--target-day: {error}") from error
        ranking = replace(ranking, target_day=args.target_day)
    if general is config.general and ranking is config.ranking:
        return config
    return replace(config, general=general, ranking=ranking)


def _parse_out(value: str | None, config: Config) -> tuple[str, ...]:
    """Способы вывода: ``--out`` или ``delivery.out`` из конфига (FR-29, FR-30).

    ``--out`` заменяет список из конфига, а не дополняет его: иначе ключом нельзя
    было бы убрать мешающий вывод (лишний файл).
    """
    if value is None:
        return config.delivery.out
    items: list[str] = []
    for raw in value.split(","):
        item = raw.strip()
        if item in BARE_OUTPUTS:
            items.append(item)
            continue
        if item.startswith(FILE_PREFIX) and item[len(FILE_PREFIX) :].strip():
            items.append(f"{FILE_PREFIX}{item[len(FILE_PREFIX) :].strip()}")
            continue
        raise CliUsageError(
            f"--out: способ {item!r} не поддержан; ожидается console или file[:PATH]"
        )
    if not items:
        raise CliUsageError("--out: список способов вывода пуст")
    return tuple(items)


def _file_path(item: str, config: Config) -> str:
    """Путь файла отчёта: свой из ``file:PATH`` или ``delivery.file.path`` (FR-30)."""
    if item == "file":
        return config.delivery.file.path
    return item[len(FILE_PREFIX) :].strip()


def _file_format(path: str, config: Config) -> str:
    """Формат файла: суффикс пути (``report.csv``), иначе ``delivery.file.format`` (FR-30)."""
    suffix = Path(path).suffix.lower().lstrip(".")
    return suffix if suffix in FILE_FORMATS else config.delivery.file.format


def _file_stamp(moment: datetime, time_zone: str) -> str:
    """Штамп имени файла: момент расчёта в поясе ``delivery.time_zone`` (FR-30).

    Имя отчёта различается по минутам генерации, а не по последним суткам окна:
    два прогона одной сессии больше не затирают файл друг друга, а по имени видно,
    когда отчёт собран. Двоеточие в имени файла на Windows невозможно, поэтому
    время пишется через дефис: ``2026-11-25-0110``. Пояс берётся из конфига
    (по умолчанию UTC); без базы зон IANA остаётся UTC (:func:`local_zone`) —
    выдумывать смещение вслепую нельзя (P7).
    """
    return moment.astimezone(local_zone(time_zone)).strftime("%Y-%m-%d-%H%M")


def _write_report(report: Report, path_template: str, config: Config, *, dry_run: bool) -> str:
    """Записать отчёт в файл и вернуть строку для лога (FR-30).

    ``{date}`` в пути заменяется штампом момента расчёта (``Report.generated_at``)
    в поясе ``delivery.time_zone``, а не последними сутками окна; суффикс пути
    выбирает формат (``report.csv``), иначе берётся ``delivery.file.format``.
    У ``md`` вместе с отчётом пишутся картинки-спутники (ICE-73, ICE-79), а в самом
    отчёте остаётся относительная ссылка на них. ``pdf`` (ICE-74) отдаёт байты и
    пишется в ``wb`` как есть: текст в него уже вложен сжатыми потоками, и
    перекодировка по дороге испортила бы файл. Шрифт PDF берётся из
    ``delivery.file.font``, а без него ищется системный (Q17).
    ``--dry-run`` оставляет файлы незаписанными: команда только говорит, куда они
    легли бы, и картинок тоже не рисует.
    """
    stamp = _file_stamp(report.generated_at, config.delivery.time_zone)
    path = Path(path_template.replace("{date}", stamp))

    format = _file_format(str(path), config)
    if dry_run:
        return f"dry-run: {path} не записан"
    images: dict[str, str] = {}
    note = ""
    if format == "md":
        note, images = _write_images(report, path)
    if path.parent != Path("."):
        path.parent.mkdir(parents=True, exist_ok=True)
    result = render(report, format=format, images=images, font=config.delivery.file.font)
    if isinstance(result, bytes):
        path.write_bytes(result)
    else:
        path.write_text(
            result if result.endswith("\n") else f"{result}\n", encoding="utf-8", newline="\n"
        )
    return f"отчёт записан: {path}{note}"


def _write_images(report: Report, path: Path) -> tuple[str, dict[str, str]]:
    """Нарисовать картинки рядом с отчётом и вернуть ссылки для ``md`` (ICE-73, ICE-79).

    Каталог — ``img/<имя отчёта без суффикса>`` в том же месте, где лежит сам
    отчёт: у штатного пути ``reports/ice-wizard-2025-01-04.md`` это
    ``reports/img/ice-wizard-2025-01-04/``. Так отчёт и картинки пересылают одним
    каталогом, а ссылки в ``md`` остаются относительными — они не сломаются у
    чужого читателя (это и есть «легко отчуждаемые» картинки).
    Имя файла — ``<location_id>.png``: латиница без пробелов, чтобы файл
    открывался где угодно. Картинка мест одна на отчёт и называется постоянным
    ``ranking.png``; её ссылка адресуется ключом ``ranking``, а не
    ``location_id``: у неё своего идентификатора нет (ICE-79).
    """
    drawn: list[tuple[str, str, bytes]] = []
    for item in report.locations:
        data = chart_png(item, model=report.model)
        if data is None:
            continue  # у локации нет суток с данными: пустой график не рисуем (P7)
        drawn.append((item.location_id, chart_name(item), data))
    ranking = ranking_png(report)
    if ranking is not None:
        drawn.append((RANKING_IMAGE_KEY, RANKING_IMAGE_NAME, ranking))
    if not drawn:
        return "", {}
    folder = path.parent / IMAGES_DIR / path.stem
    folder.mkdir(parents=True, exist_ok=True)
    links: dict[str, str] = {}
    for key, name, data in drawn:
        (folder / name).write_bytes(data)
        links[key] = f"{IMAGES_DIR}/{path.stem}/{name}"
    return f"; картинки: {folder} ({len(drawn)})", links


def _settings(
    config: Config, args: argparse.Namespace, now: datetime, *, history: bool
) -> RunSettings:
    """Окно прогона по ключам команды: ``--start-date``/``--days`` или ``--from``/``--to``.

    Умолчания берутся из конфига: ``general.forecast_days`` — горизонт ``run``,
    ``general.history_days`` — глубина ``history``, ``general.report_history_days`` —
    сколько суток архива ``run`` показывает левее окна (ICE-77). Невозможное окно
    (пустой период, старт в будущем) — :class:`~icewizard.pipeline.PipelineError`,
    то есть код 2. У ``history`` период выбирает человек, поэтому горизонт архива
    к нему не добавляется: эти сутки он и так называет сам.
    """
    history_days = config.general.history_days
    if history:
        return RunSettings.for_history(
            now=now,
            history_days=history_days,
            from_date=args.from_date,
            to_date=args.to_date,
        )
    days = args.days if args.days is not None else config.general.forecast_days
    return RunSettings.for_run(
        now=now,
        days=days,
        history_days=history_days,
        start_date=args.start_date,
        report_history_days=config.general.report_history_days,
    )


def _validate_run_keys(args: argparse.Namespace) -> None:
    """Проверить ключи прогона, упирающиеся в ещё не написанные части (1.9).

    ``--offline`` без кэша данных бессмыслен: прогон молча пошёл бы в сеть, обещая
    офлайн-режим (ICE-30) — поэтому отказ, а не примечание. ``--refresh`` ничего не
    портит: кэша нет, данные и так всегда свежие — об этом только говорится в логе.
    """
    if args.offline:
        raise CliUsageError(
            "--offline ждёт кэша данных (ICE-30): сейчас источник всегда берётся из сети"
        )
    if args.max_runtime is not None and args.max_runtime <= 0:
        raise CliUsageError("--max-runtime: ожидается положительное число секунд")
    if args.refresh and not args.quiet:
        print(
            "icewizard: --refresh: кэша пока нет (ICE-30), данные берутся из сети",
            file=sys.stderr,
        )


def _deliver(
    outcome: RunOutcome,
    config: Config,
    args: argparse.Namespace,
    outputs: Sequence[str],
    *,
    history: bool,
) -> int:
    """Вывести отчёт и сказать, всё ли удалось (FR-29…FR-35).

    Отчёт у состоявшегося прогона всегда есть: если не посчиталась ни одна локация,
    конвейер поднимает :class:`~icewizard.pipeline.PipelineNoDataError` и доставка не
    вызывается. Возвращаемый код — 0 или 4: 4 получают частичный прогон, ограниченное
    покрытие и пропавший прогноз (FR-35).
    """
    report = outcome.report
    if report is None:
        print("icewizard: отчёт не собран: посчитанных локаций нет", file=sys.stderr)
        return EXIT_NO_DATA
    if "console" in outputs and not args.quiet:
        print(render(report, format="console"))
    partial = outcome.needs_attention
    for item in outputs:
        if item == "console":
            continue
        note = _write_report(report, _file_path(item, config), config, dry_run=args.dry_run)
        print(f"icewizard: {note}", file=sys.stderr)
    if history and not args.quiet:
        for stats in outcome.day_stats():
            print(f"{stats.name} ({stats.location_id}): {stats.text()}")
    if outcome.failures:
        print(f"icewizard: сбои: {outcome.failures_text()}", file=sys.stderr)
    if outcome.coverage_limited:
        print(f"icewizard: покрытие архива ограничено: {outcome.limited_text()}", file=sys.stderr)
    if outcome.forecast_missing:
        print("icewizard: прогноз пришёл не для всех локаций: отчёт по архиву", file=sys.stderr)
    return EXIT_PARTIAL if partial else EXIT_OK


def _run_pipeline_command(args: argparse.Namespace, *, history: bool) -> int:
    """``run``/``history``: прогон конвейера 1.8.F и вывод отчёта (FR-27…FR-35).

    Порядок такой: конфиг, локации, переопределения и способы вывода — до сети;
    блокировка занимается до прогона и снимается всегда (и при сбое тоже). Код
    возврата складывается из случившегося: нет данных — 3, настроек не хватило —
    2, часть локаций или вывод не состоялись — 4.
    """
    config = _load(args.config)
    if config is None:
        return EXIT_CONFIG_ERROR
    _configure_logging(config, args)
    locations = _select_locations(config, args)
    config = _override(config, args)
    outputs = _parse_out(args.out, config)
    _validate_run_keys(args)
    lock: Lock | None = None
    try:
        settings = _settings(config, args, utc_now(), history=history)
        lock = Lock.take(args.config, now=settings.now) if args.lock else None
        outcome = run_pipeline(
            config,
            locations,
            settings=settings,
            clock=utc_now,
            max_runtime_s=args.max_runtime,
        )
    except PipelineNoDataError as error:
        print(f"icewizard: данных нет: {error}", file=sys.stderr)
        if error.details():
            print(f"icewizard: сбои: {error.details()}", file=sys.stderr)
        return EXIT_NO_DATA
    except (ProviderError, SeriesError) as error:
        print(f"icewizard: источник не отдал ряд: {error}", file=sys.stderr)
        return EXIT_NO_DATA
    except PipelineError as error:
        print(f"icewizard: {error}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    finally:
        if lock is not None:
            lock.release()
    return _deliver(outcome, config, args, outputs, history=history)


def _run_fetch(args: argparse.Namespace) -> int:
    """``fetch``: что источник отдаёт по окну прогона — проверка конфига и сети (FR-06).

    Кэш данных — ICE-30, поэтому команда пока ничего не сохраняет, но показывает
    ровно тот ряд, который получил бы ``run`` (объём, покрытие, стык архива и
    прогноза): годится и для отладки источника, и для сверки до прогона сезона.
    """
    config = _load(args.config)
    if config is None:
        return EXIT_CONFIG_ERROR
    _configure_logging(config, args)
    locations = _select_locations(config, args)
    try:
        settings = _settings(config, args, utc_now(), history=False)
    except PipelineError as error:
        print(f"icewizard: {error}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    failed: list[str] = []
    for location in locations:
        provider_config = config.provider_for(location)
        archive_point, forecast_point = provider_points(provider_config)
        try:
            provider = config.build_provider(provider_config)
            archive = provider.fetch_archive(archive_point, settings.floor, settings.now)
            forecast = (
                provider.fetch_forecast(forecast_point, settings.forecast_hours)
                if settings.forecast_hours
                else None
            )
        except (ProviderError, SeriesError) as error:
            print(f"icewizard: {location.id}: {error}", file=sys.stderr)
            failed.append(location.id)
            continue
        if args.quiet:
            continue
        print(f"{location.id} — {location.name}")
        print(
            f"    источник: {provider_config.id} ({provider_config.type});"
            f" архив: {archive_point.label}; прогноз: {forecast_point.label}"
        )
        print(
            f"    архив {settings.floor:%Y-%m-%d %H:%M}…{settings.now:%Y-%m-%d %H:%M} UTC:"
            f" {archive.summary}"
        )
        if forecast is not None:
            print(f"    прогноз {settings.forecast_hours} ч: {forecast.summary}")
        print("    кэш: не реализован (ICE-30) — данные не сохранены")
    if not failed:
        return EXIT_OK
    return EXIT_NO_DATA if len(failed) == len(locations) else EXIT_PARTIAL


def _make_console_safe() -> None:
    """Сделать печать в консоль устойчивой к узкой кодировке (FR-33).

    Отчёт и справка содержат знаки вне cp866 и cp1251 («→», «≥», «…»): на русской
    консоли Windows ``print`` падал бы ``UnicodeEncodeError``, и владелец вместо отчёта
    получал бы «внутренняя ошибка» (код 1). Потоки переводятся в режим замены
    непечатаемых символов (``errors="replace"``): недоступный знак печатается как ``?``,
    остальной текст не меняется — так же поступают README фикстур источников. Поток без
    ``reconfigure`` (подменён тестами) или уже закрытый пропускается.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):  # поток уже закрыт или не буферизован
            continue


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа консольной команды; вернуть код возврата процесса (FR-35).

    Ошибки настроек, занятая блокировка и непредвиденный сбой превращаются в коды
    2, 1 и 1: команда обязана сказать, что случилось, а не упасть с traceback
    (FR-33, FR-35). Печать заранее приспосабливается к кодировке консоли (FR-33).
    """
    _make_console_safe()
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", "")
    try:
        if handler == "selfcheck":
            return run_selfcheck()
        if handler == "validate":
            return _run_validate(args.config)
        if handler == "locations":
            return _run_locations(args.config)
        if handler == "run":
            return _run_pipeline_command(args, history=False)
        if handler == "history":
            return _run_pipeline_command(args, history=True)
        if handler == "fetch":
            return _run_fetch(args)
        raise CliUsageError(f"команда {args.command!r} не поддержана")
    except CliUsageError as error:
        print(f"icewizard: {error}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except CliBusyError as error:
        print(f"icewizard: {error}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as error:
        # Внутренняя ошибка (FR-35): при ``--debug`` печатается полный traceback (FR-33).
        if getattr(args, "debug", False):
            traceback.print_exc()
        print(f"icewizard: внутренняя ошибка: {error}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
