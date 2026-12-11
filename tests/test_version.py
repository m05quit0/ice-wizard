"""Версия продукта — одно число, и это число одно на весь проект (`README.md`, «Разработка»).

Схема ведения простая: целое без точек, которое растёт на каждом коммите. Тесты стерегут две
вещи — что число действительно одно (семантических ``major.minor.patch`` проект не ведёт) и что
``pyproject.toml``, пакет и ``User-Agent`` источников называют его одинаково: разойтись им
нечем, пока за обеими сторонами смотрит тест.
"""

from __future__ import annotations

import re
from pathlib import Path

from icewizard import __version__
from icewizard.providers.http import DEFAULT_USER_AGENT

#: Метаданные пакета: строка разбирается сама, потому что ``tomllib`` есть только с Python 3.11.
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _pyproject_version() -> str:
    """Версия из ``pyproject.toml`` — тот же источник, из которого её читает ``pip``."""
    text = PYPROJECT.read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{PYPROJECT.name}: строка `version = \"…\"` не найдена")
    return match.group(1)


def test_version_is_a_single_number() -> None:
    """Версия — одно целое число без точек: точка читалась бы как обещание совместимости."""
    assert re.fullmatch(r"[1-9][0-9]*", __version__), f"версия не одно число: {__version__!r}"


def test_package_version_matches_pyproject() -> None:
    """Пакет и метаданные пакета называют одно и то же число: второго списка версий нет."""
    assert __version__ == _pyproject_version()


def test_user_agent_carries_the_product_version() -> None:
    """``User-Agent`` источников собирается из того же числа и остаётся ASCII (FR-35)."""
    assert DEFAULT_USER_AGENT.startswith(f"ice-wizard/{__version__} ")
    assert DEFAULT_USER_AGENT.isascii()
