"""Командная строка ice-radar — точка входа ``iceradar`` и ``python -m iceradar``.

Полный интерфейс объявлен заранее (см. README): ``run``, ``history``, ``fetch``,
``locations``, ``validate``, ``selfcheck``, ``mail-test``. В этом инкременте
реализована команда ``selfcheck`` (прогон внутренних эталонов формул); остальные
принимают ``--config`` и сообщают, что ещё не реализованы, кодом возврата 3.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import __version__
from .selfcheck import run_selfcheck

EXIT_OK = 0
EXIT_SELFCHECK_FAILED = 1
EXIT_CONFIG_ERROR = 2
EXIT_NOT_IMPLEMENTED = 3

#: Команды, объявленные в интерфейсе, но ещё не реализованные.
STUB_COMMANDS: dict[str, str] = {
    "run": "основной сценарий: архив → расчёт → прогноз → ранжирование → вывод",
    "history": "реконструкция прошедшего периода по архиву, без прогноза",
    "fetch": "загрузка/обновление данных провайдеров в кэш",
    "locations": "печать списка локаций и провайдеров из конфига",
    "validate": "проверка конфига (код возврата 2 при ошибке)",
    "mail-test": "проверка SMTP-настроек пробным письмом",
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

    for name, help_text in STUB_COMMANDS.items():
        stub = subparsers.add_parser(name, help=help_text, description=help_text)
        stub.add_argument("--config", default="config.yaml", help="путь к конфигурации (YAML)")
        stub.set_defaults(handler="stub")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа консольной команды; вернуть код возврата процесса."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", "stub")
    if handler == "selfcheck":
        return run_selfcheck()
    print(f"iceradar: команда {args.command!r} ещё не реализована", file=sys.stderr)
    return EXIT_NOT_IMPLEMENTED


if __name__ == "__main__":
    raise SystemExit(main())
