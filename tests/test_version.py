"""Версия продукта — одно число, и это число одно на весь проект (`README.md`, «Разработка»).

Схема ведения простая: целое без точек, которое растёт на каждом коммите. Тесты стерегут две
вещи — что число действительно одно (семантических ``major.minor.patch`` проект не ведёт) и что
``pyproject.toml``, пакет, ``User-Agent`` источников и шапка отчёта называют его одинаково:
разойтись им нечем, пока за всеми сторонами смотрит тест.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from icewizard import __version__
from icewizard.providers.http import DEFAULT_USER_AGENT
from icewizard.ranking import RankingThresholds
from icewizard.report import Report, render_console, render_markdown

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


def test_report_head_block_names_the_build() -> None:
    """Шапка отчёта называет сборку: консоль — при имени продукта, `md` — пунктом (FR-32).

    Отчёт отчуждают (печатают, пересылают, хранят), и по шапке спрашивают, чем он
    посчитан: число берётся из того же ``__version__``, что и ``--version``, поэтому
    расходиться им нечем. Отчёт берётся без локаций — шапка есть и у пустого прогона,
    а фактов локаций она не несёт.
    """
    report = Report(
        generated_at=datetime(2025, 1, 4, 6, tzinfo=timezone.utc),
        model="energy",
        step_seconds=3600.0,
        thresholds=RankingThresholds(),
        locations=(),
    )
    assert render_console(report).splitlines()[0].startswith(f"ice-wizard {__version__} | ")
    assert f"- **Сборка:** {__version__}\n" in render_markdown(report)
