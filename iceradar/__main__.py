"""Запуск пакета как модуля: ``python -m iceradar`` (равноценно команде ``iceradar``)."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
