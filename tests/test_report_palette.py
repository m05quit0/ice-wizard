"""Проверки палитры ломаных: воспроизводимость, различимость, читаемость (ICE-85).

Палитра — не украшение: по цвету читатель ведёт ломаную одной локации сквозь все
столбцы, поэтому проверяются те же свойства, что обещаны вёрстке. (1) Набор
воспроизводим: повторная сборка картинки даёт те же цвета (NFR-8), и цвет позиции
не зависит от того, сколько строк стало. (2) Цвета различимы: расстояние между
любыми двумя из первых :data:`~icewizard.report.palette.DISTINCT_LINES` цветов не
меньше :data:`~icewizard.report.palette.DELTA_E_MIN` по CIELAB. (3) Цвета читаются
на белом листе: контраст не ниже
:data:`~icewizard.report.palette.CONTRAST_TO_WHITE_MIN` (WCAG 2.1 для нетекстовой
графики).

Числа здесь не подогнаны под реализацию: пороги взяты из стандартов, а измеренные
значения (худшая пара, контраст) проверены с запасом. Эталон первых цветов
зафиксирован отдельно: палитра — часть картинки, и менять её молча нельзя.
"""

from __future__ import annotations

from itertools import combinations

import pytest
from icewizard.report.palette import (
    CONTRAST_TO_WHITE_MIN,
    DELTA_E_MIN,
    DISTINCT_LINES,
    contrast_to_white,
    delta_e,
    line_color,
    line_colors,
)

#: Первые цвета палитры: место в списке — цвет, и этот порядок не меняется (ICE-85).
#: Эталон стоит здесь потому, что картинка отчёта сравнивается глазами: «цвет
#: строки поменялся» — заметная правка, а не деталь реализации.
FIRST_COLORS = (
    (47, 47, 218),
    (16, 147, 16),
    (218, 47, 61),
    (24, 149, 191),
    (214, 102, 196),
    (147, 114, 16),
)


def test_first_colors_are_fixed() -> None:
    """Первые цвета палитры — эталон: порядок «место в списке → цвет» не плывёт (ICE-85)."""
    assert line_colors(len(FIRST_COLORS)) == FIRST_COLORS
    assert [line_color(index) for index in range(len(FIRST_COLORS))] == list(FIRST_COLORS)


def test_palette_is_the_same_on_every_call() -> None:
    """Повторный вызов даёт тот же набор: картинка воспроизводима байт в байт (NFR-8)."""
    assert line_colors(9) == line_colors(9)
    assert line_colors(9) == line_colors(30)[:9]
    assert line_color(4) == line_colors(30)[4]


def test_palette_keeps_colors_of_the_earlier_rows() -> None:
    """Цвет строки не зависит от числа строк: палитра растёт, а не пересобирается (ICE-85).

    Это и значит «тот же цвет тому же месту в списке»: добавился водоём в конфиг —
    у прежних строк цвета те же, новый цвет достался новой строке.
    """
    small = line_colors(3)
    big = line_colors(DISTINCT_LINES + 6)
    assert big[: len(small)] == small
    assert len(set(big)) == len(big)  # цветов не больше, чем строк: повторов нет


def test_palette_colors_are_distinguishable() -> None:
    """Любые два цвета палитры расходятся не меньше порога ΔE (ICE-85).

    Порог считается в CIELAB, а не в каналах RGB: глаз различает цвета неравномерно,
    и «далёкие» по каналам цвета могут читаться одинаково. Место строки проверяется
    вместе с цветом — палитра обещает порог первым :data:`DISTINCT_LINES` строкам.
    """
    colors = line_colors(DISTINCT_LINES)
    worst = min(delta_e(left, right) for left, right in combinations(colors, 2))
    assert worst >= DELTA_E_MIN, f"худшая пара цветов разошлась всего на ΔE {worst:.1f}"
    # Соседние строки в списке — не соседи по цвету: ломаные различаются сразу.
    neighbouring = min(
        delta_e(colors[index], colors[index + 1]) for index in range(len(colors) - 1)
    )
    assert neighbouring >= DELTA_E_MIN


def test_palette_colors_read_on_white_paper() -> None:
    """Каждый цвет темнее белого листа настолько, чтобы не пропасть на печати (ICE-85)."""
    for color in line_colors(DISTINCT_LINES + 6):
        assert contrast_to_white(color) >= CONTRAST_TO_WHITE_MIN


def test_delta_e_knows_equal_and_symmetric_colors() -> None:
    """Расстояние цветов: у одинаковых — ноль, у переставленных — то же число (ICE-85)."""
    assert delta_e((0, 0, 0), (0, 0, 0)) == 0.0
    assert delta_e((0, 0, 0), (255, 255, 255)) == pytest.approx(
        delta_e((255, 255, 255), (0, 0, 0))
    )
    assert delta_e((0, 0, 0), (255, 255, 255)) > DELTA_E_MIN


def test_empty_palette_has_no_colors() -> None:
    """Нет строк — нет цветов: пустая картинка не рисуется вовсе (P7)."""
    assert line_colors(0) == ()


def test_index_and_count_are_checked() -> None:
    """Отрицательные номер и число строк — понятная ошибка, а не молчание (P7)."""
    with pytest.raises(ValueError, match="строки считаются с нуля"):
        line_color(-1)
    with pytest.raises(ValueError, match="строк не бывает меньше нуля"):
        line_colors(-1)


def test_palette_runs_out_on_a_huge_config() -> None:
    """Строк больше, чем различимых цветов, — ошибка с числом, а не повторы цветов (P7).

    Одинаковые цвета у двух строк сделали бы ломаные неразличимыми, а картинка
    молча соврала бы: лучше сказать, что столько строк она не различает.
    """
    with pytest.raises(ValueError, match="различимых цветов в палитре"):
        line_colors(1000)
