"""Командная строка ice-radar — точка входа ``iceradar`` и ``python -m iceradar``.

Полный интерфейс объявлен заранее (см. README): ``run``, ``history``, ``fetch``,
``locations``, ``validate``, ``selfcheck``, ``mail-test``. Реализованы ``selfcheck``
(прогон внутренних эталонов формул), а также ``validate`` и ``locations`` — работа с
конфигурацией и код возврата 2 на ошибке в ней (FR-05, FR-35); остальные принимают
``--config`` и сообщают, что ещё не реализованы, кодом возврата 3.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import __version__
from .config import Config, ConfigError, LocationConfig, load_config
from .selfcheck import run_selfcheck

EXIT_OK = 0
EXIT_SELFCHECK_FAILED = 1
EXIT_CONFIG_ERROR = 2
EXIT_NOT_IMPLEMENTED = 3

#: Путь к конфигурации по умолчанию (FR-01); переопределяется ключом ``--config``.
DEFAULT_CONFIG = "config.yaml"

#: Команды, объявленные в интерфейсе, но ещё не реализованные.
STUB_COMMANDS: dict[str, str] = {
    "run": "основной сценарий: архив → расчёт → прогноз → ранжирование → вывод",
    "history": "реконструкция прошедшего периода по архиву, без прогноза",
    "fetch": "загрузка/обновление данных провайдеров в кэш",
    "mail-test": "проверка SMTP-настроек пробным письмом",
}

#: Команды работы с конфигурацией: проверка и печать списка локаций (FR-05, FR-35).
CONFIG_COMMANDS: dict[str, str] = {
    "validate": "проверка конфига: обязательные поля, диапазоны, ссылки (код 2 при ошибке)",
    "locations": "список локаций и источников данных из конфига",
}


def build_parser() -> argparse.ArgumentParser:
    """Собрать разбор аргументов командной строки."""
    parser = argparse.ArgumentParser(
        prog="iceradar",
        description="Прогноз и ранжирование мест для катания на естественном льду.",
    )
    parser.add_argument("--version", action="version", version=f"iceradar {__version__}")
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

    for name, help_text in STUB_COMMANDS.items():
        stub = subparsers.add_parser(name, help=help_text, description=help_text)
        stub.add_argument("--config", default=DEFAULT_CONFIG, help="путь к конфигурации (YAML)")
        stub.set_defaults(handler="stub")

    return parser


def _load(path: str) -> Config | None:
    """Прочитать конфиг; при ошибке сообщить в stderr и вернуть ``None`` (код 2)."""
    try:
        return load_config(path)
    except ConfigError as exc:
        print(f"iceradar: ошибка конфигурации: {exc}", file=sys.stderr)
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
    """``iceradar validate``: проверить конфиг и вернуть 0 или 2 (FR-05)."""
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
    """``iceradar locations``: водоёмы, их источники данных и пороги (FR-35)."""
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
        if location.subscribers:
            print(f"    подписчики: {', '.join(location.subscribers)}")
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа консольной команды; вернуть код возврата процесса."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", "stub")
    if handler == "selfcheck":
        return run_selfcheck()
    if handler == "validate":
        return _run_validate(args.config)
    if handler == "locations":
        return _run_locations(args.config)
    print(f"iceradar: команда {args.command!r} ещё не реализована", file=sys.stderr)
    return EXIT_NOT_IMPLEMENTED


if __name__ == "__main__":
    raise SystemExit(main())
