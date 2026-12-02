"""Цвета ломаных картинки мест: свой цвет каждой строке (ICE-85, Q19).

Строк на картинке мест столько, сколько локаций в отчёте, а число это заранее
неизвестно: конфиг владельца меняется, и цвет строки не может зависеть от того,
сколько строк окажется в этот раз. Поэтому цвета не генерируются набором, а
*достраиваются*: палитра — последовательность, и ``line_colors(9)`` — начало
``line_colors(30)``. Из этого следует ровно то, что нужно отчёту (NFR-8): место
в списке — это и есть цвет, один и тот же в каждом прогоне; строка номер пять
получает свой пятый цвет и тогда, когда строк стало тридцать.

Как выбирается цвет. Из фиксированной решётки кандидатов (оттенок через 5°,
четыре ступени светлоты, насыщенность ступени) берётся первый — самый насыщенный;
каждый следующий — тот, что дальше всех от уже выбранных. Расстояние считается в
CIELAB (:func:`delta_e`), а не в RGB: глаз различает цвета неравномерно, и «далёкие
по каналам» синий с фиолетовым читаются одинаково. Светлота кандидатов ограничена
контрастом к белому листу (:data:`CONTRAST_TO_WHITE_MIN`): светлая линия на бумаге
пропадает. Порядок кандидатов фиксирован, поэтому ничьи решаются воспроизводимо
(:func:`_palette`).

Жадный выбор — не оптимум задачи о N цветах, а её честное приближение: оптимум
требует знать N заранее, а тогда цвет строки зависел бы от числа строк. Жадность
же на каждом шаге даёт максимум минимального различия, и первые
:data:`DISTINCT_LINES` цветов расходятся не меньше :data:`DELTA_E_MIN`.

Отдельно от этого — читаемость: цвет на картинке мест не единственный носитель
смысла. Каждая строка подписана местом и именем локации, а числа стоят в клетках
(P7), поэтому палитра помогает глазу следить за ломаной, а не заменяет подпись;
цветовая слепота картинку не обнуляет.
"""

from __future__ import annotations

from functools import cache
from math import pow, sqrt

from .raster import Color

__all__ = [
    "CONTRAST_TO_WHITE_MIN",
    "DELTA_E_MIN",
    "DISTINCT_LINES",
    "contrast_to_white",
    "delta_e",
    "line_color",
    "line_colors",
]

#: Столько первых цветов расходятся уверенно (ΔE ≥ :data:`DELTA_E_MIN`) — проверено
#: тестом: на 24 цветах худшая пара даёт 21.4. Дальше цвета достраиваются, но порог
#: уже не обещан: различать их помогает подпись строки, а не только цвет.
DISTINCT_LINES = 24

#: Порог различимости двух цветов палитры, ΔE*ab (CIELAB): 2.3 — «едва заметно»,
#: 10 — «различаются», 20 — «уверенно разные», 40 — «противоположные».
DELTA_E_MIN = 20.0

#: Контраст цвета к белому листу (WCAG 2.1, нетекстовая графика: 3:1).
CONTRAST_TO_WHITE_MIN = 3.0

#: Решётка кандидатов: оттенок через 5° и четыре ступени светлоты с насыщенностью.
#: Плотная решётка нужна жадному выбору — она даёт ему из чего выбирать; светлее
#: 0.62 ступени нет, там цвета упираются в контраст к белому и всё равно отсеются.
_HUES = range(0, 360, 5)
_LEVELS = ((0.32, 0.80), (0.42, 0.78), (0.52, 0.70), (0.62, 0.58))


def line_colors(count: int) -> tuple[Color, ...]:
    """Первые ``count`` цветов палитры — цвета строк сверху вниз (ICE-85).

    Цвет строки — её место в списке: первая строка берёт первый цвет палитры,
    вторая — второй. ``count == 0`` — строк нет, и цветов тоже нет (таблица без
    строк не рисуется: см. :func:`icewizard.report.ranking_chart.ranking_tables`).
    """
    if count < 0:
        raise ValueError(f"строк не бывает меньше нуля, получено {count}")
    return _palette(count)


def line_color(index: int) -> Color:
    """Цвет строки по её номеру с нуля — цвет позиции, а не локации (ICE-85)."""
    if index < 0:
        raise ValueError(f"строки считаются с нуля, получено {index}")
    return _palette(index + 1)[index]


@cache
def _palette(count: int) -> tuple[Color, ...]:
    """Нарастить палитру до ``count`` цветов жадным выбором (ICE-85).

    Первый цвет — самый насыщенный из кандидатов: он дальше всех и от белого листа,
    и от серых осей картинки. Каждый следующий — кандидат с наибольшим расстоянием
    до ближайшего из уже выбранных. Выбор не пересматривается, поэтому палитра
    только растёт: цвета первых строк не меняются от того, сколько строк стало.

    Кэш — не украшение: вёрстка спрашивает цвет на каждую строку, а палитра на
    тридцать строк стоит тридцать проходов по кандидатам; кэш делает это один раз
    на прогон и на результат не влияет (он детерминирован, NFR-8).
    """
    if count == 0:
        return ()
    candidates = _candidates()
    if count > len(candidates):
        raise ValueError(
            f"различимых цветов в палитре {len(candidates)}, а строк {count}: "
            "столько ломаных картинка не различает по цвету"
        )
    first = max(candidates, key=lambda color: _chroma(_lab(color)))
    chosen = [first]
    labs = [_lab(first)]
    while len(chosen) < count:
        best = candidates[0]
        best_distance = -1.0
        for color in candidates:
            if color in chosen:
                continue
            distance = min(_lab_delta(_lab(color), other) for other in labs)
            if distance > best_distance:
                best, best_distance = color, distance
        chosen.append(best)
        labs.append(_lab(best))
    return tuple(chosen)


@cache
def _candidates() -> tuple[Color, ...]:
    """Цвета решётки, читаемые на белом листе (P7).

    Порядок — оттенок, затем светлота: он зафиксирован, и по нему разрешаются ничьи
    в :func:`_palette`, поэтому повторный прогон даёт те же цвета (NFR-8).
    """
    found: list[Color] = []
    for hue in _HUES:
        for lightness, saturation in _LEVELS:
            color = _hsl(hue, saturation, lightness)
            if color in found or contrast_to_white(color) < CONTRAST_TO_WHITE_MIN:
                continue
            found.append(color)
    return tuple(found)


def _hsl(hue: float, saturation: float, lightness: float) -> Color:
    """Цвет из HSL: ``hue`` в градусах, ``saturation``/``lightness`` — доли 0…1.

    HSL выбран потому, что в нём «какой это цвет» и «насколько он тёмный» разделены:
    решётка кандидатов — прямое произведение этих осей, и по ней видно, что покрыто,
    а что нет.
    """
    chroma = (1.0 - abs(2.0 * lightness - 1.0)) * saturation
    sector = (hue % 360.0) / 60.0
    second = chroma * (1.0 - abs(sector % 2.0 - 1.0))
    shifts = (
        (chroma, second, 0.0),
        (second, chroma, 0.0),
        (0.0, chroma, second),
        (0.0, second, chroma),
        (second, 0.0, chroma),
        (chroma, 0.0, second),
    )
    red, green, blue = shifts[int(sector) % 6]
    match = lightness - chroma / 2.0
    return (
        round((red + match) * 255.0),
        round((green + match) * 255.0),
        round((blue + match) * 255.0),
    )


def delta_e(left: Color, right: Color) -> float:
    """Расстояние между цветами, ΔE*ab: насколько они разные на взгляд.

    Считается в CIELAB, а не в RGB: единица ΔE — различие на пределе заметности,
    поэтому пороги палитры читаются как «сколько различий до соседнего цвета».
    """
    return _lab_delta(_lab(left), _lab(right))


def _lab_delta(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    """То же расстояние, но по уже посчитанным значениям CIELAB (жадному выбору)."""
    delta_l = left[0] - right[0]
    delta_a = left[1] - right[1]
    delta_b = left[2] - right[2]
    return sqrt(delta_l * delta_l + delta_a * delta_a + delta_b * delta_b)


def contrast_to_white(color: Color) -> float:
    """Во сколько раз цвет темнее белого листа (WCAG 2.1, относительная яркость)."""
    return (1.0 + 0.05) / (_relative_luminance(color) + 0.05)


def _relative_luminance(color: Color) -> float:
    """Относительная яркость sRGB-цвета — то, что глаз видит в канале яркости."""
    red, green, blue = (_linear(channel) for channel in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _linear(channel: int) -> float:
    """Канал sRGB в линейный свет: без этого «половина яркости» — неправда."""
    value = channel / 255.0
    if value <= 0.04045:
        return value / 12.92
    return pow((value + 0.055) / 1.055, 2.4)


def _lab(color: Color) -> tuple[float, float, float]:
    """Цвет в CIELAB при белой точке D65: светлота и две цветовые оси."""
    red, green, blue = (_linear(channel) for channel in color)
    x = (0.4124564 * red + 0.3575761 * green + 0.1804375 * blue) / 0.95047
    y = 0.2126729 * red + 0.7151522 * green + 0.0721750 * blue
    z = (0.0193339 * red + 0.1191920 * green + 0.9503041 * blue) / 1.08883
    fx, fy, fz = (_lab_curve(value) for value in (x, y, z))
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def _lab_curve(value: float) -> float:
    """Нелинейность CIELAB: кубический корень с линейным участком у нуля."""
    if value > 216.0 / 24389.0:
        return pow(value, 1.0 / 3.0)
    return (24389.0 / 27.0 * value + 16.0) / 116.0


def _chroma(lab: tuple[float, float, float]) -> float:
    """Насыщенность цвета в CIELAB: расстояние от серой оси, то есть «сколько цвета»."""
    return sqrt(lab[1] * lab[1] + lab[2] * lab[2])
