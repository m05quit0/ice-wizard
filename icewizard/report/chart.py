"""Вёрстка графика водоёма: дорожки, шкалы, пороги и подписи (ICE-73, FR-30, FR-40).

Один график на водоём. По оси абсцисс — даты окна отчёта (архив и прогноз: стык
отмечен, прогнозная часть подсвечена), а разноплановые величины показаны
дорожками — общая ось дат, у каждой дорожки своя подписанная шкала:

1. толщина льда, см — ступени суток заливкой и жирной линией, поверх — линии порогов
   «катание» (``safety.min_ice_m``) и «комфорт» (``safety.comfortable_ice_m``) с
   подписями, а если коридор пресетов посчитан — его полоса (FR-40). Дорожка выше
   прочих в полтора раза (ICE-102): на ней и полоса коридора, и подписи порогов, и
   величина, которую читают по шагу шкалы;
2. температура, °C — суточный максимум и ночной минимум с заливкой между ними и
   отдельной линией 0 °C;
3. облачность, % — заливкой 0…100 %;
4. толщина снега, см — ступени суток тонкой линией и линия отсечки
   (``snow.max_depth_m``) с подписью, а снежура — пропитанный водой слой — заливкой
   от нулевой линии до пропитанного низа (1.8.E п.9);
5. осадки, мм — столбиком суммы за сутки, а вид осадков значком над столбиком:
   капля — дождь, снежинка — снег, обе — смешанные осадки (ICE-87);
6. ветер, м/с — линией.

Шкала каждой дорожки подписана с двух сторон (ICE-118): деления и их числа стоят и у
левого края области данных, и у правого. У длинного окна правый край далеко от левого, и
величину читают по ближней к ней шкале, а не через весь лист. Подписей самих величин у
края нет: числа целевого момента названы в шапке картинки (FR-32), а слово у края дорожки
повторяло бы то, что видно по линии и заливке, и спорило бы за место с числами шкалы.

Час полевого замера отмечен зелёной вертикалью через все дорожки (1.6, ICE-95): до
метки дорожки идут расчётом, с неё — от измеренного, и на картинке это видно изломом.
Подписи у метки нет (владелец, 2026-11-25): вертикаль идёт через все дорожки и спорила
бы с подписями дат и порогов, а что это за линия — сказано в подвале. У локации без
замеров метки нет, и подвал о ней тогда молчит.

Лёд и снег стоят на отдельных дорожках (ICE-88): у величин разные пороги
(пригодность льда и отсечка снега) и разные шкалы, и на общей дорожке снег спорил
за место с порогами льда, а шкала льда тянулась за снегом. Порядок дорожек назван
владельцем: сначала толщина льда. Пояснений у дорожек нет (ICE-89): в строке подписи
стоит только она сама, а расшифровка значков осадков живёт в подвале картинки.
Суток без единого часа расчёта (нет температуры ни в одном часе) в разбивке нет
(ICE-90): их лёд и снег были бы перенесёнными с прошлых суток, и дорожки расчёта —
лёд, снег и полоса коридора — тянулись бы на сутки дальше дорожек погоды.

Ноль дорожки снега — поверхность льда, а где льда нет — поверхность воды (ICE-98):
слой может лежать на льду, а может быть ею пропитан. Величина у снега и снежуры
одна — толщина слоя (1.8.E п.9), — поэтому состояние слоя читают по заливке: сутки,
поры которых заняла вода, залиты от нулевой линии до пропитанного низа
(``slush_level_m``). Низ бывает пропитан и не целиком (ICE-132): заливка тогда
кончается ниже линии толщины, и по просвету между ними видно сухой верх. Знак у
величины отвечает только на вопрос «где лёд под слоем» (``snow_level_m``, ICE-101):
слой, под которым льда нет, стоит ниже нуля, а слой на льду — выше, мокрый он или
сухой. Линия от этого остаётся одна и непрерывная — по ней видно всю толщину снега:
как слой садится в воду и как вода из него уходит. Подвал расшифровывает и заливку,
и знак (ICE-101): по самой линии ни состояния слоя, ни места, где он лежит, не
видно.

Вёрстка ничего не считает (P2): все величины приходят из готового отчёта
(:class:`~icewizard.report.model.DailyBreakdown` и :class:`DailyCorridor`), а здесь
только шкалы, координаты и подписи. Пропуск не превращается в ноль (P7): сутки
без величины рвут линию, а не тянут её к нулю, и разрыв виден на картинке. Тем же
правилом стоит дорожка осадков: столбик — сумма суток, а у суток без измеренной
величины столбика нет вовсе, и значка вида над ним тоже нет.

Результат сборки — сцена примитивов (:mod:`icewizard.report.raster`): пиксели,
шрифт и запись файла живут там, а здесь — что где стоит. Поэтому ту же сцену
сможет напечатать векторный вывод (ICE-74), а тесты проверяют вёрстку числами,
не разбирая картинку по точкам.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from math import acos, ceil, cos, floor, log10, pi, radians, sin
from typing import TypeVar

from ..models.base import PrecipType
from ..ranking import local_zone
from . import font
from .model import DailyBreakdown, LocationReport, cm_value, moment_pair, snow_layer_text
from .raster import WHITE, Band, Color, Line, Point, Polygon, Primitive, Rect, Text, paint
from .texts import CHART_NOTE

__all__ = [
    "Chart",
    "Track",
    "build_chart",
    "chart_name",
    "chart_png",
]

_T = TypeVar("_T")

#: Сколько пикселей отведено одним суткам, если места хватает, и минимум при длинном окне.
#: Столбец в полтора раза шире исходного (``34``): картинка, которую просил владелец,
#: длиннее, и ступеням льда вместе с подписями дат на ней просторнее.
DAY_WIDTH = 51
DAY_WIDTH_MIN = 9
#: Предел ширины области данных: длинный период сжимает сутки, а не растягивает файл.
PLOT_WIDTH_MAX = 3600

#: Поля картинки: слева и справа подписи шкал, снизу подписи дат. Поля равны (ICE-118):
#: шкала подписана с обеих сторон дорожки, и одинаковые поля держат область данных по
#: центру листа. Ширины хватает подписи деления: она отступает от края области на 9
#: пикселей и занимает не больше четырёх знаков («12.5», «-20»).
MARGIN_LEFT = 50
MARGIN_RIGHT = 50
#: Строка имени водоёма (кегль 2) и строка шапки с фактами расчёта, пиксели.
HEADER_TITLE_Y = 8
HEADER_TEXT_Y = 34
TRACK_GAP = 12
#: Отступ данных от краёв дорожки, чтобы точка не липла к рамке.
TRACK_PAD = 6
#: Минимальная ширина области данных (подписи дат должны читаться) и предел для длинных окон.
PLOT_WIDTH_MIN = 320
#: Сколько места нужно подписи даты ``ДД.ММ``, чтобы не слипнуться с соседней.
LABEL_MIN_WIDTH = 46

#: Высоты дорожек вместе со строкой их подписи, пиксели: порядок тот же, что у дорожек
#: сверху вниз (толщина льда, температура, облачность, толщина снега, осадки, ветер).
#: Дорожка льда выше прочих в полтора раза: на ней умещаются полоса коридора пресетов и
#: две подписи порогов, а величину на ней читают по шагу шкалы — прежние 150 пикселей
#: давали живому отчёту около четырёх пикселей на сантиметр, и владелец просил поднять
#: инфо-полосу в полтора раза (ICE-102). Дорожка снега — своя, и её шкала не тянется за
#: льдом (ICE-88).
ICE_HEIGHT = 225
TEMPERATURE_HEIGHT = 122
CLOUD_HEIGHT = 98
SNOW_HEIGHT = 118
#: Осадки ниже снега: столбику нужна высота, а значку вида — своя полоса над шкалой
#: (``PRECIP_ICON_BAND``), поэтому дорожка выше соседних на эту полосу.
PRECIP_HEIGHT = 124
WIND_HEIGHT = 98

#: Подписи дорожек: что на них смотреть (FR-30: у каждой дорожки своя шкала), в том же
#: порядке, в каком дорожки идут сверху вниз (ICE-88). Пояснений к дорожке нет: в строке
#: подписи стоит только она сама (ICE-89).
ICE_TITLE = "ТОЛЩИНА ЛЬДА, СМ"
TEMPERATURE_TITLE = "ТЕМПЕРАТУРА, °C"
CLOUD_TITLE = "ОБЛАЧНОСТЬ, %"
SNOW_TITLE = "ТОЛЩИНА СНЕГА, СМ"
PRECIP_TITLE = "ОСАДКИ, ММ"
WIND_TITLE = "ВЕТЕР, М/С"

#: Расшифровка значков дорожки осадков: пояснений у дорожек нет (ICE-89), а значок обязан
#: быть объяснён на любой картинке (FR-30, P7).
PRECIP_KEY = (
    "ОСАДКИ: ЗНАЧОК — КАПЛЯ ДОЖДЬ, СНЕЖИНКА СНЕГ, ОБЕ СМЕШАННЫЕ;"
    " БЕЗ ЗНАЧКА — ВИД НЕ НАЗВАН"
)
#: Расшифровка метки замера в подвале (1.6, ICE-95). Слова у самой метки нет (владелец,
#: 2026-11-25), поэтому подвал называет её так, как её видно на картинке: вертикалей со
#: штрихом там две — стык архива и прогноза и метка замера, — и расшифровка говорит, какая
#: из них что значит. Заодно объяснено то, чего по картинке не видно: до метки дорожки —
#: расчёт, с неё — счёт от измеренного, и в этом её смысл (P7). Цвет здесь — указатель, а не
#: носитель смысла: смысл назван словами, а место метки читают по оси дат (P1).
MEASUREMENT_KEY = (
    "ЗЕЛЁНАЯ ВЕРТИКАЛЬ — ЧАС ПОЛЕВОГО ЗАМЕРА: С НЕГО ЛЁД И СНЕГ ИДУТ ОТ ИЗМЕРЕННОГО,"
    " ДО НЕГО — РАСЧЁТ"
)
#: Расшифровка заливки и знака дорожки снега (1.8.E п.9, ICE-98, ICE-101, ICE-131). Заливка —
#: то, по чему читают состояние слоя (поры заняла вода), а её высота — то, **сколько** слоя
#: пропитано: низ бывает мокрым и не целиком (ICE-132), и тогда заливка ниже линии толщины, а
#: сухой верх стоит над ней. Знак отвечает только за место («где лёд под слоем»). Ни по линии,
#: ни по цвету ни того, ни другого не видно (величина у снега и снежуры одна), поэтому подвал
#: называет и состояние, и место (P1, P7). Стоит расшифровка на картинке только тогда, когда
#: такие сутки на ней нарисованы.
SLUSH_KEY = (
    "ЗАЛИВКА — СНЕЖУРА: ПОРЫ СЛОЯ ПРОПИТАНЫ ВОДОЙ, И ЗАЛИТА ПРОПИТАННАЯ ЧАСТЬ;"
    " ЛИНИЯ — ВЕСЬ СНЕГ; НИЖЕ НУЛЯ — ЛЬДА ПОД СЛОЕМ НЕТ,"
    " СЛОЙ ЛЕЖИТ В ВОДЕ; ВЫШЕ НУЛЯ — СЛОЙ ЛЕЖИТ НА ЛЬДУ"
)
#: Размер квадрата под значок вида и промежуток между двумя значками, пиксели.
PRECIP_ICON_SIZE = 16.0
PRECIP_ICON_GAP = 4.0
#: Полоса значков вида над шкалой: квадрат значка и промежуток до шкалы. Шкала дорожки
#: начинается ниже полосы (``Track.pad_top``), поэтому значок стоит над столбиком даже
#: у самой большой суммы суток, а не поверх него (ICE-87).
PRECIP_ICON_BAND = PRECIP_ICON_SIZE + PRECIP_ICON_GAP
#: Форма значков в долях стороны квадрата: высота и ширина капли (остриё — по центру
#: верхней стороны, низ — дуга её низа, бока — касательные к ней), число точек этой
#: дуги, радиус лучей снежинки, длина веточки и где они сидят на луче. Капля выше,
#: чем шире: у касательных не было бы острия, будь она круглой. Веточка у каждого
#: конца луча одна: пара веточек на шести концах — ещё силуэт, а две пары, как было у
#: первой редакции, — уже каша в клетке 16 пикселей (проверено растром, ICE-87).
DROPLET_HEIGHT = 0.94
DROPLET_WIDTH = 0.72
DROPLET_STEPS = 18
SNOWFLAKE_RADIUS = 0.48
SNOWFLAKE_BRANCH = 0.34
SNOWFLAKE_BRANCHES = (0.85,)

#: Палитра: тёмное — посчитанное, светлое — подложки, цвета порогов различимы между собой.
INK: Color = (28, 32, 38)
MUTED: Color = (118, 126, 136)
GRID: Color = (223, 229, 236)
AXIS: Color = (152, 160, 170)
#: Решётка таблицы картинки мест (ICE-105): и линии клеток, и рамка таблицы — одной
#: краской, потому что дорожек и осей у таблицы нет: крайняя линия клетки и есть её
#: рамка. Тон темнее линий графика (:data:`GRID`, :data:`AXIS`): линия таблицы лежит на
#: заливке клетки, а не на бумаге, и прежний тон сливался с заливкой — ΔE 6.3 до
#: пригодной клетки и 4.0 до выходной. Замер по ICE-87: до четырёх заливок клетки — ΔE
#: 40.3, 37.3, 35.9 и 34.8, контраст к самой светлой заливке 3.28, к самой тёмной 2.32,
#: к белому листу 3.55 (порог нетекстовой графики `palette.CONTRAST_TO_WHITE_MIN` 3.0),
#: от ближайшего цвета ломаной — 28.6: решётку читают границей клетки, а не чужой линией.
TABLE_GRID: Color = (128, 137, 148)
FORECAST_BAND: Color = (240, 247, 255)
#: Фон столбцов выходных: чуть темнее бумаги, чтобы суббота и воскресенье читались
#: по всей оси, но не спорили с линиями данных.
WEEKEND_BAND: Color = (236, 240, 245)
#: Фон выходных в прогнозной части: темнее подсветки прогноза, иначе выходного на
#: ней не отличить от будней.
WEEKEND_FORECAST_BAND: Color = (224, 235, 248)
#: Заливка клетки картинки мест по пригодности суток для катания (ICE-104): голубая —
#: лёд не тоньше порога локации и снег не глубже её отсечки, розовая — иначе. Голубой
#: взят тот же, каким до ICE-104 подсвечивалась прогнозная часть картинки мест
#: (:data:`FORECAST_BAND` остался подсветкой прогноза на графике водоёма, FR-10):
#: подсветку прогноза владелец отменил, а тон, которым её читали, назвал. Розовая взята
#: на порог палитры от голубой: замер по ICE-87 — между собой заливки расходятся на
#: ΔE 21.0 (порог `palette.DELTA_E_MIN` 20), от решётки таблицы (:data:`TABLE_GRID`,
#: ICE-105) — на 40.3 и 37.3, от белого листа — на 5.6 и 21.6 (контраст 1.08 и 1.35),
#: от ближайшего цвета ломаной — на 49.9 и 42.4, от чернил клетки (INK) — на 84.8 и
#: 78.5. Розовая глубже голубой: «нельзя» читается первым, а «можно» остаётся
#: спокойным фоном, как читалась подсветка.
SUITABLE_CELL: Color = (240, 247, 255)
UNSUITABLE_CELL: Color = (255, 210, 225)
#: Тон клетки картинки мест в субботу и воскресенье (ICE-105): тот же ответ про
#: пригодность, но ступенью глубже — выходной читают по столбцу таблицы, как на графике
#: водоёма (:data:`WEEKEND_BAND`, :data:`WEEKEND_FORECAST_BAND`). Ступень, а не второй
#: цвет: за тон клетки отвечает один вопрос — можно ли кататься, — и второй смысл того же
#: тона читался бы как третье состояние. Голубой выходной берёт ровно тот тон, которым
#: выходной читается в прогнозной части графика водоёма (замер по ICE-87: от будней
#: ΔE 5.2), розовый — ступень той же глубины от своей заливки (ΔE 5.4). В выходные
#: заливки расходятся между собой на ΔE 23.8, любая голубая клетка от любой розовой — не
#: меньше 20.7 (порог `palette.DELTA_E_MIN` 20), а обе остаются светлее чернил клетки:
#: ΔE 80.6 и 74.7 против 84.8 и 78.5 у будней.
WEEKEND_SUITABLE_CELL: Color = WEEKEND_FORECAST_BAND
WEEKEND_UNSUITABLE_CELL: Color = (245, 196, 216)
ICE_FILL: Color = (198, 220, 243)
ICE: Color = (28, 84, 156)
SNOW: Color = (108, 168, 214)
#: Заливка пропитанного водой слоя на дорожке снега (1.8.E п.9, ICE-98, ICE-101). Цвет
#: глуше и серее линии снега: слой не сухой, а мокрый, и это видно без подписи. Полосы
#: этой заливки стоят с обеих сторон нуля — по своему состоянию, а не по знаку уровня
#: (ICE-101). Замер по ICE-87: от чернил своей дорожки (SNOW) заливка отстоит на
#: ΔE 22.6 — порог
#: `palette.DELTA_E_MIN` 20, то есть линия и заливка читаются как разное; от чужих
#: подложек — на 13.9 (ICE_FILL), 15.5 (CLOUD_FILL), 16.2 (PRECIP_FILL), 18.8
#: (WEEKEND_FORECAST_BAND): заливка лежит на своей дорожке и с чужими подложками не
#: спорит (у заливки осадков тот же порядок — 12.4 до ближайшей чужой). Контраст к
#: белому листу 1.96: светлее любой линии, но видна, и за ней видно белый, а не
#: серый — под тоном заливки читается, что слой мокрый.
SLUSH_FILL: Color = (160, 190, 200)
TEMP_BAND: Color = (255, 232, 199)
TEMP_MAX: Color = (190, 100, 20)
TEMP_MIN: Color = (34, 102, 172)
WIND: Color = (34, 128, 104)
CLOUD_FILL: Color = (216, 221, 230)
CLOUD: Color = (100, 108, 120)
#: Осадки: заливка столбика суток и чернила столбика со значком вида. Замер по ICE-87:
#: худшая пара чернил с цветами графика — CLOUD, ΔE 21.9 (порог `palette.DELTA_E_MIN`
#: 20), контраст к белому листу 6.08; заливка отличается от ближайшей чужой заливки
#: (WEEKEND_FORECAST_BAND) на ΔE 12.4 — она лежит на своей дорожке и с чужими не спорит.
PRECIP_FILL: Color = (196, 233, 231)
PRECIP: Color = (12, 106, 140)
CORRIDOR_BAND: Color = (255, 246, 206)
CORRIDOR_BORDER: Color = (196, 170, 66)
CORRIDOR_TEXT: Color = (138, 114, 30)
THRESHOLD_MIN: Color = (198, 50, 50)
THRESHOLD_COMFORT: Color = (24, 138, 70)
THRESHOLD_SNOW: Color = (146, 58, 166)
SEAM: Color = (176, 92, 28)
#: Метка момента полевого замера (1.6, ICE-95): зелёная вертикаль (владелец, 2026-11-25).
#: Замер по ICE-87: самая дальняя от чужих цветов из зелёных, что держат контраст к белому
#: листу не ниже 4 (у SEAM 4.78, у THRESHOLD_COMFORT 4.41), — худшая пара с цветами графика
#: у неё THRESHOLD_COMFORT, ΔE 29.9 (порог `palette.DELTA_E_MIN` 20), контраст 4.01:
#: вертикаль метки не спорит ни с одной дорожкой.
MEASUREMENT: Color = (0, 148, 0)


@dataclass(frozen=True)
class Track:
    """Дорожка графика: своя шкала, своя подпись и своя область рисования.

    ``low``/``high`` — границы шкалы (уже округлённые до «круглых» чисел),
    ``ticks`` — деления, ``scale`` — множитель перевода величины в единицы
    подписи (1/м → см), ``decimals`` — сколько знаков после запятой показывать.
    """

    title: str
    top: float
    bottom: float
    low: float
    high: float
    ticks: tuple[float, ...]
    scale: float = 1.0
    decimals: int = 0
    pad_top: float = TRACK_PAD
    """Отступ верха шкалы от верха области данных.

    У всех дорожек он одинаков — рамка дорожки не должна липнуть к краю данных, —
    но дорожка осадков вырезает над шкалой полосу значков вида
    (:data:`PRECIP_ICON_BAND`): столбик растёт от нуля вверх и у самой большой
    суммы суток дошёл бы ровно туда, где стоят значки (ICE-87).
    """

    @property
    def plot_top(self) -> float:
        """Верх области данных: под строкой подписи дорожки."""
        return self.top + font.LINE + 5

    @property
    def y_top(self) -> float:
        """Верх шкалы внутри дорожки (с отступом от рамки)."""
        return self.plot_top + self.pad_top

    @property
    def y_bottom(self) -> float:
        """Низ шкалы внутри дорожки (с отступом от рамки)."""
        return self.bottom - TRACK_PAD

    def y(self, value: float) -> float:
        """Координата величины: чем больше значение, тем выше точка на картинке."""
        if self.high == self.low:
            return (self.y_top + self.y_bottom) / 2
        share = (value - self.low) / (self.high - self.low)
        return self.y_bottom - share * (self.y_bottom - self.y_top)

    def tick_text(self, value: float) -> str:
        """Подпись деления в единицах дорожки: ``-20``, ``7.0``, ``50``.

        Знаков после запятой не меньше, чем нужно самому шагу шкалы (ICE-98): у
        дорожки снега шаг бывает 2.5 см, и «целые» подписи прочитались бы как
        «0 2 5 8» вместо «0 2.5 5 7.5» — подпись врала бы о делениях, а по ним
        читают величину (P1).
        """
        return _number(value * self.scale, max(self.decimals, _step_decimals(self.tick_step)))

    @property
    def tick_step(self) -> float:
        """Шаг делений шкалы в единицах подписи: ``0`` — деление одно (шкала пустая)."""
        if len(self.ticks) < 2:
            return 0.0
        return (self.ticks[1] - self.ticks[0]) * self.scale


@dataclass(frozen=True)
class Chart:
    """Готовая сцена графика: что рисовать (пиксели считает :mod:`icewizard.report.raster`).

    ``days`` — сутки окна отчёта по возрастанию; каждым суткам отведён свой
    столбец шириной :attr:`day_width`, поэтому ``x_of`` даёт границу столбца, а
    линия ряда идёт ступенями. ``forecast_x`` — координата стыка архива и
    прогноза (``None`` — прогноза в окне не было): правее него всё подсвечено.
    """

    title: str
    subtitle: tuple[str, ...]
    footer: tuple[str, ...]
    days: tuple[date, ...]
    day_width: float
    x_left: float
    x_right: float
    forecast_x: float | None
    tracks: tuple[Track, ...]
    primitives: tuple[Primitive, ...]
    width: int
    height: int
    background: Color = WHITE

    def x_of(self, index: int) -> float:
        """Левая граница столбца суток по индексу: ``index == 0`` — начало оси."""
        return self.x_left + index * self.day_width

    @property
    def labels(self) -> tuple[str, ...]:
        """Все подписи картинки — по ним проверяется, что шрифт их покрывает."""
        return tuple(prim.text for prim in self.primitives if isinstance(prim, Text))


def chart_name(item: LocationReport) -> str:
    """Имя файла картинки локации: ``<location_id>.png`` (ICE-73).

    Идентификатор латиницей и без пробелов: файл кладут рядом с отчётом, а имя
    локации в нём может быть русским и с пробелами — такому файлу не место в
    ссылке и в чужой файловой системе.
    """
    return f"{item.location_id}.png"


def chart_png(item: LocationReport, *, model: str = "") -> bytes | None:
    """Картинка локации готовым ``png``; ``None`` — суток с данными нет.

    Пустой график не рисуется: у локации без часов нет ни одной величины, и
    пустая ось сказала бы «здесь ничего нет» вместо «данных нет» — это уже
    сказано в отчёте (P7).
    """
    chart = build_chart(item, model=model)
    if chart is None:
        return None
    return paint(chart, source=f"ice-wizard {chart.width}×{chart.height}")



class _Scene:
    """Сборщик примитивов: раскладка осей и порядок рисования в одном месте.

    Порядок добавления и есть порядок рисования: подложки, сетка, дни, дорожки с
    данными, подписи. Класс нужен, чтобы отрисовка дорожек не таскала по
    параметрам одни и те же числа раскладки — ширину суток и границы области
    данных.
    """

    def __init__(
        self,
        days: tuple[date, ...],
        day_width: float,
        x_left: float,
        rows: Mapping[date, DailyBreakdown],
    ) -> None:
        self.days = days
        self.day_width = day_width
        self.x_left = x_left
        self.rows = rows
        self.parts: list[Primitive] = []

    def series(self, getter: Callable[[DailyBreakdown], _T | None]) -> list[_T | None]:
        """Величина по столбцам оси: суток нет в отчёте — величины тоже нет (P7).

        Именно здесь пропуск становится ``None``: список величин идёт по столбцам
        оси, а не по строкам отчёта, поэтому выпавшие сутки рвут линию, а не
        сдвигают её влево и не закрывают дыру соседями. Величина может быть и не
        числом — дорожка осадков берёт так вид осадков суток (ICE-87); пропуск и
        там остаётся ``None``, и значок над столбиком тогда не рисуется.
        """
        return [
            None if (row := self.rows.get(day)) is None else getter(row) for day in self.days
        ]

    @property
    def x_right(self) -> float:
        """Правая граница области данных."""
        return self.x_left + self.day_width * len(self.days)

    def x(self, index: int) -> float:
        """Левая граница столбца суток по индексу."""
        return self.x_left + index * self.day_width

    def add(self, *parts: Primitive) -> None:
        """Добавить фигуры в сцену: они рисуются после уже добавленных."""
        self.parts.extend(parts)


def build_chart(item: LocationReport, *, model: str = "") -> Chart | None:
    """Собрать сцену графика локации по готовому отчёту (ICE-73).

    Величины берутся из суток отчёта (``item.daily``) и коридора пресетов по
    суткам (``item.corridor_daily``): вёрстка ничего не пересчитывает, только
    раскладывает по шкалам (P2). Суток нет — картинки нет: пустая ось с
    подписями врала бы, что все величины нулевые (P7).

    Ось суток — всё окно отчёта (:meth:`~icewizard.report.model.LocationReport.axis_days`,
    ICE-94), а не одни сутки разбивки: у локации, чей ряд начался позже окна,
    слева остаются пустые столбцы, зато графики всех водоёмов прогона идут одной
    шкалой, и водоёмы сравниваются по вертикали клеток, а не по числу суток.
    """
    if not item.daily:
        return None
    rows = {row.day: row for row in item.daily}
    days = item.axis_days()
    width_of_day = _day_width(len(days))
    scene = _Scene(days, width_of_day, float(MARGIN_LEFT), rows)
    width = int(round(scene.x_right + MARGIN_RIGHT))
    forecast_x = _forecast_x(item, scene)
    target = _target_row(item)
    subtitle = _subtitle(item, model, width)
    footer = _footer_lines(item, width)
    tracks = _tracks(item, scene, HEADER_TEXT_Y + len(subtitle) * font.LINE + 10)
    plot_top = tracks[0].plot_top
    plot_bottom = tracks[-1].bottom
    height = int(round(plot_bottom + 26 + len(footer) * font.LINE + 6))

    _draw_header(scene, item, subtitle)
    if forecast_x is not None:
        scene.add(Rect(forecast_x, plot_top, scene.x_right, plot_bottom, FORECAST_BAND))
    _draw_weekends(scene, plot_top, plot_bottom, forecast_x)
    _draw_days(scene, plot_top, plot_bottom)
    _draw_frames(scene, tracks)
    # Порядок рисования — порядок дорожек сверху вниз (ICE-88): толщина льда,
    # температура, облачность, толщина снега, осадки, ветер. Дорожки берутся по
    # имени, а не по индексу: подпись дорожки и её место — одно решение, и
    # перестановка не должна молча поменять рисунок.
    ice, temperature, cloud, snow, precip, wind = tracks
    _draw_ice(scene, item, ice, target)
    _draw_temperature(scene, temperature)
    _draw_cloud(scene, cloud)
    _draw_snow(scene, item, snow)
    _draw_precip(scene, precip)
    _draw_wind(scene, wind)
    _draw_forecast_line(scene, forecast_x, plot_top, plot_bottom)
    _draw_measure_marks(scene, item, plot_top, plot_bottom)
    _draw_footer(scene, footer, plot_bottom)
    return Chart(
        title=item.name,
        subtitle=subtitle,
        footer=footer,
        days=days,
        day_width=width_of_day,
        x_left=scene.x_left,
        x_right=scene.x_right,
        forecast_x=forecast_x,
        tracks=tracks,
        primitives=tuple(scene.parts),
        width=width,
        height=height,
    )


def _tracks(item: LocationReport, scene: _Scene, top: float) -> tuple[Track, ...]:
    """Собрать дорожки со своими шкалами: лёд, температура, облачность, снег, осадки, ветер.

    ``top`` — где начинается первая дорожка (ниже шапки), дальше они идут вниз с
    промежутком. Границы шкал считаются по самим величинам ряда плюс пороги и
    коридор: ось обязана вместить всё, что на дорожке нарисовано, иначе линия
    порога ушла бы за кадр. Порядок дорожек — порядок, названный владельцем
    (ICE-88): сначала толщина льда. Лёд и снег разведены по дорожкам, поэтому у
    каждого своя шкала и свой порог, а шкала льда не тянется за снегом.
    """
    thresholds = item.thresholds
    temps = [
        *scene.series(lambda row: row.temp_min_c),
        *scene.series(lambda row: row.temp_max_c),
        0.0,
    ]
    highs, lows = _corridor_values(item, scene)
    ice = [
        *scene.series(lambda row: row.h_ice_m),
        *highs,
        *lows,
        thresholds.min_ice_m,
        thresholds.comfortable_ice_m,
        0.0,
    ]
    snow = [
        # Дорожка снега берёт уровень со знаком (``snow_level_m``): слой, под которым
        # льда нет, стоит ниже нуля, а мокрый на льду — выше, и шкала обязана вместить
        # и то, и другое, а не обрезать (ICE-98, ICE-101, P7).
        *scene.series(lambda row: row.snow_level_m),
        thresholds.snow_max_m,
        0.0,
    ]
    winds = [*scene.series(lambda row: row.wind_ms), 0.0]
    axes = (
        _bounds(ice, 4),
        _bounds(temps, 4),
        (0.0, 1.0, (0.0, 0.5, 1.0)),
        _bounds(snow, 4),
        # Ноль входит в шкалу осадков всегда: столбик читается от основания, и
        # «сутки без осадков» обязаны стоять на нём, а не висеть в воздухе.
        _bounds([*scene.series(lambda row: row.precip_kg_m2), 0.0], 3),
        _bounds(winds, 3),
    )
    # Строка дорожки: подпись, высота вместе со строкой подписи, множитель единиц подписи
    # (1/м → см), знаков после запятой и отступ верха шкалы от верха области данных
    # (у осадков он больше — см. ``Track.pad_top``).
    definitions = (
        (ICE_TITLE, ICE_HEIGHT, 100.0, 0, TRACK_PAD),
        (TEMPERATURE_TITLE, TEMPERATURE_HEIGHT, 1.0, 0, TRACK_PAD),
        (CLOUD_TITLE, CLOUD_HEIGHT, 100.0, 0, TRACK_PAD),
        (SNOW_TITLE, SNOW_HEIGHT, 100.0, 0, TRACK_PAD),
        # Осадки — миллиметры с десятыми: шкала начинается с нуля, а шаг у такого
        # ряда бывает половинным (0.5 мм), поэтому целые знаки дали бы «0 0 1».
        (
            PRECIP_TITLE,
            PRECIP_HEIGHT,
            1.0,
            1,
            TRACK_PAD + PRECIP_ICON_BAND,
        ),
        (WIND_TITLE, WIND_HEIGHT, 1.0, 0, TRACK_PAD),
    )
    tracks: list[Track] = []
    for (title, height, scale, decimals, pad_top), (low, high, ticks) in zip(
        definitions, axes, strict=True
    ):
        tracks.append(
            Track(
                title=title,
                top=top,
                bottom=top + height,
                low=low,
                high=high,
                ticks=ticks,
                scale=scale,
                decimals=decimals,
                pad_top=pad_top,
            )
        )
        top += height + TRACK_GAP
    return tuple(tracks)


def _draw_header(scene: _Scene, item: LocationReport, subtitle: Sequence[str]) -> None:
    """Шапка: имя водоёма кеглем крупнее и факты о расчёте (FR-32, FR-37)."""
    scene.add(Text(12, HEADER_TITLE_Y, item.name, INK, size=2))
    for index, line in enumerate(subtitle):
        scene.add(Text(12, HEADER_TEXT_Y + index * font.LINE, line, MUTED))


def _draw_weekends(
    scene: _Scene, plot_top: float, plot_bottom: float, forecast_x: float | None
) -> None:
    """Подсветить столбцы выходных: субботу и воскресенье видно по всей оси.

    Выходные читают по столбцу, а не по подписи даты: подписи ``ДД.ММ`` идут
    через несколько суток, и без подсветки два дня недели из семи на оси не
    найти. Архивный столбец выходного чуть темнее бумаги, прогнозный — темнее
    подсветки прогноза: на самой подсветке светлый тон был бы не виден.
    """
    for index, day in enumerate(scene.days):
        if day.weekday() < 5:
            continue
        left, right = scene.x(index), scene.x(index + 1)
        if forecast_x is None or right <= forecast_x:
            scene.add(Rect(left, plot_top, right, plot_bottom, WEEKEND_BAND))
            continue
        if left >= forecast_x:
            scene.add(Rect(left, plot_top, right, plot_bottom, WEEKEND_FORECAST_BAND))
            continue
        # Сутки на стыке: архивная часть столбца светлее, прогнозная — темнее.
        scene.add(Rect(left, plot_top, forecast_x, plot_bottom, WEEKEND_BAND))
        scene.add(Rect(forecast_x, plot_top, right, plot_bottom, WEEKEND_FORECAST_BAND))


def _draw_days(scene: _Scene, plot_top: float, plot_bottom: float) -> None:
    """Общая ось дат: суточная сетка, засечки и подписи ``ДД.ММ``.

    Сетка идёт по каждой границе суток окна: по ней читают, к каким суткам
    относится ступень льда, и у длинного окна без неё столбцы сливаются. А
    подписываются не все сутки, а каждая ``step``-я (и всегда последняя): у
    длинного окна подписи слиплись бы в полосу. Сетка идёт через все дорожки —
    она и делает ось общей.
    """
    step = _label_step(scene.day_width)
    last = len(scene.days) - 1
    labeled = [index for index in range(len(scene.days)) if index % step == 0]
    if last not in labeled and last - labeled[-1] >= step:
        labeled.append(last)  # последние сутки подписываем, если место осталось
    scene.add(Line(scene.x_left, plot_bottom, scene.x_right, plot_bottom, AXIS))
    for index in range(1, len(scene.days)):  # нулевые сутки совпадают с левым краем
        x = scene.x(index)
        scene.add(Line(x, plot_top, x, plot_bottom, GRID))
    for index in labeled:
        x = scene.x(index)
        scene.add(
            Line(x, plot_bottom, x, plot_bottom + 4, AXIS),
            Text(x, plot_bottom + 7, _day_text(scene.days[index]), MUTED, align="center"),
        )


def _draw_frames(scene: _Scene, tracks: Sequence[Track]) -> None:
    """Рамка каждой дорожки: подпись, деления шкалы с обеих сторон и линия низа.

    Строка подписи несёт только саму подпись: пояснений справа нет (ICE-89) — они
    повторяли то, что видно по картинке (линия, заливка, полоса), а у тесного окна
    всё равно пропадали, оставляя пустое место справа от подписи дорожки.

    Шкала подписана у обоих краёв области данных (ICE-118, просьба владельца): деление
    и его число стоят и слева, и справа, поэтому величину читают по ближней к ней шкале,
    а не через весь лист. Подписей величин у края нет: числа целевого момента названы в
    шапке (FR-32), а слово у края дорожки повторяло бы то, что и так видно по линии и
    заливке, и спорило бы за одно место с числами шкалы.
    """
    for track in tracks:
        scene.add(Text(scene.x_left, track.top, track.title, INK))
        scene.add(Line(scene.x_left, track.bottom, scene.x_right, track.bottom, AXIS))
        for value in track.ticks:
            y = track.y(value)
            text = track.tick_text(value)
            scene.add(
                Line(scene.x_left - 5, y, scene.x_left, y, AXIS),
                Line(scene.x_right, y, scene.x_right + 5, y, AXIS),
                Text(scene.x_left - 9, y, text, MUTED, align="right", valign="middle"),
                Text(scene.x_right + 9, y, text, MUTED, align="left", valign="middle"),
            )


def _draw_temperature(scene: _Scene, track: Track) -> None:
    """Дорожка температуры: полоса суток, максимум, минимум и линия 0 °C."""
    maximum = scene.series(lambda row: row.temp_max_c)
    minimum = scene.series(lambda row: row.temp_min_c)
    for run in _pairs(maximum, minimum):
        scene.add(
            Band(
                upper=_step(run, maximum, scene, track),
                lower=_step(run, minimum, scene, track),
                color=TEMP_BAND,
            )
        )
    for values, color in ((maximum, TEMP_MAX), (minimum, TEMP_MIN)):
        for run in _runs(values):
            scene.add(*_strokes(_step(run, values, scene, track), color))
    zero = track.y(0.0)
    scene.add(
        Line(scene.x_left, zero, scene.x_right, zero, MUTED, dash=4),
        Text(scene.x_left + 5, zero - 4, "0 °C", MUTED, valign="baseline"),
    )



def _draw_ice(
    scene: _Scene, item: LocationReport, track: Track, target: DailyBreakdown
) -> None:
    """Дорожка льда: коридор пресетов, ступени льда заливкой и линии порогов.

    Лёд — главная величина графика, поэтому его дорожка идёт первой, а снег встаёт
    ниже со своей шкалой (ICE-88): на общей дорожке снег спорил за место с порогами
    льда, а его шкала тянулась за льдом. Пороги идут поверх данных: по ним читатель
    и решает, годится ли лёд (FR-39). Коридор — полоса, а не линия: это мера
    зависимости ответа от выбора модели, а не измеренная толщина (FR-40).
    """
    values = scene.series(lambda row: row.h_ice_m)
    highs, lows = _corridor_values(item, scene)
    for run in _pairs(highs, lows):
        upper = _step(run, highs, scene, track)
        lower = _step(run, lows, scene, track)
        scene.add(
            Band(upper=upper, lower=lower, color=CORRIDOR_BAND),
            *_strokes(upper, CORRIDOR_BORDER),
            *_strokes(lower, CORRIDOR_BORDER),
        )
    for run in _runs(values):
        points = _step(run, values, scene, track)
        scene.add(Polygon(points=_area(points, track.y(0.0)), color=ICE_FILL))
    for run in _runs(values):
        scene.add(*_strokes(_step(run, values, scene, track), ICE, width=2))
    _draw_thresholds(scene, track, _ice_thresholds(item))
    label = _corridor_label(item, target)
    if label:
        scene.add(
            Text(
                scene.x_right - 5,
                track.y(highs[-1] if highs[-1] is not None else track.high) - 5,
                label,
                CORRIDOR_TEXT,
                align="right",
                valign="baseline",
            )
        )


def _draw_snow(scene: _Scene, item: LocationReport, track: Track) -> None:
    """Дорожка снега: ступени толщины снега тонкой линией и линия отсечки (ICE-88).

    Снег — своя величина со своей шкалой и своим порогом: тонкая линия отличает его
    от жирной линии льда (P1), а отсечка (``snow.max_depth_m``) стоит на той же
    дорожке, где и сам снег, — по ней видно, с каких суток слой перестаёт пропускать
    катание (FR-39). Шкала снега берёт только снег: величины разных дорожек друг
    друга не тянут.

    Ноль дорожки — поверхность льда, а где льда нет — поверхность воды (ICE-98):
    уровень берётся из отчёта со знаком (``snow_level_m``), и знак отвечает на один
    вопрос — где лёд под слоем (ICE-101). Сутки со снежурой (слой пропитан водой,
    1.8.E п.9) залиты от нулевой линии до пропитанного низа
    (:attr:`~icewizard.report.model.DailyBreakdown.slush_level_m`), и заливка стоит с
    обеих сторон нуля: мокрый слой на льду — над нулём, слой в воде (льда под ним
    нет) — под ним.

    Заливка идёт до пропитанного низа, а не до всей толщины слоя (ICE-131): низ
    бывает пропитан и не целиком (ICE-132), и тогда между верхом заливки и линией
    толщины остаётся просвет — сухой снег над мокрым. Залить до линии значило бы
    объявить сухой верх мокрым: по цвету этого не различить, а заливка говорит
    именно «поры заняла вода» (P1). У пропитанного целиком слоя просвета нет: его
    низ и есть весь слой, и заливка кончается там же, где линия.

    Величина у снега и снежуры одна — толщина слоя по плотности сухой упаковки, —
    поэтому состояние слоя читают по заливке, а место по знаку. Линия одна и
    непрерывная: по ней видно всю толщину снега — как слой садится в воду и как вода
    из него уходит. Заливка, нулевая линия и знак — приёмы картинки, а не расчёт:
    вёрстка берёт готовые уровни и признак места из отчёта (P2).
    """
    values = scene.series(lambda row: row.snow_level_m)
    # Пропитанный водой слой — заливкой от нулевой линии до пропитанного низа: по линии
    # состояния слоя
    # не видно, а заливка читается как «поры заняла вода» (P1). Сторон у заливки две —
    # «на льду» и «в воде» (``slush_on_ice`` / ``slush_in_water``), — и каждая сторона
    # заливается своей фигурой: фигура через нуль залила бы ещё и полосу, где слоя не
    # было (P7). Высота заливки — пропитанный низ (``slush_level_m``), а не весь слой:
    # сухой верх между заливкой и линией виден просветом (ICE-131, ICE-132).
    base = track.y(0.0)
    sides = (
        scene.series(lambda row: row.slush_level_m if row.slush_on_ice else None),
        scene.series(lambda row: row.slush_level_m if row.slush_in_water else None),
    )
    for side in sides:
        for run in _runs(side):
            scene.add(Polygon(points=_area(_step(run, side, scene, track), base), color=SLUSH_FILL))
    if any(row.h_slush_m > 0.0 for row in item.daily):
        # Нулевая линия поверх заливки: она и есть граница «на льду — в воде», и стоит на
        # картинке тогда же, когда заливка (ICE-101) — иначе на дорожке нет ничего, что
        # она разделяла бы, и линия легла бы на рамку области. Подписи у неё нет: ту же
        # линию называет деление «0.0» на оси, а второе имя у одной границы спорило бы с
        # подписью отсечки, стоящей на этой же дорожке.
        scene.add(Line(scene.x_left, base, scene.x_right, base, MUTED, dash=4))
    for run in _runs(values):
        scene.add(*_strokes(_step(run, values, scene, track), SNOW))
    _draw_thresholds(scene, track, _snow_thresholds(item))


def _draw_wind(scene: _Scene, track: Track) -> None:
    """Дорожка ветра: средняя за сутки скорость линией (FR-30, ICE-73).

    Ветер — линия, а не заливка: у величины нет естественного нуля-основания
    (тихого штиля в ряду может и не быть), а площадь под линией читалась бы как
    накопленная величина, которой у скорости нет.
    """
    winds = scene.series(lambda row: row.wind_ms)
    for run in _runs(winds):
        scene.add(*_strokes(_step(run, winds, scene, track), WIND, width=2))


def _draw_cloud(scene: _Scene, track: Track) -> None:
    """Дорожка облачности: заливка 0…100 % за сутки (FR-30, ICE-73).

    Облачность — доля неба, у неё есть естественные границы 0 и 1, поэтому
    заливка читается и без точного числа; само число читают по шкале дорожки.
    """
    clouds = scene.series(lambda row: row.cloud_fraction)
    base = track.y(0.0)
    for run in _runs(clouds):
        scene.add(Polygon(points=_area(_step(run, clouds, scene, track), base), color=CLOUD_FILL))
    for run in _runs(clouds):
        scene.add(*_strokes(_step(run, clouds, scene, track), CLOUD))


def _draw_precip(scene: _Scene, track: Track) -> None:
    """Дорожка осадков: столбик суммы за сутки и значок вида над ним (FR-30, ICE-87).

    Столбик, а не линия: у осадков есть естественный ноль «не выпадало», поэтому
    высота читается как величина, а линия теряла бы ноль из виду (у ветра и
    облачности дорожки другие именно поэтому). Сутки без измеренной суммы не
    рисуются вовсе: пустой столбик сказал бы «ноль» там, где измерений не было
    (P7), и значка вида над такими сутками тоже нет. Вид осадков показан значком,
    а не цветом: цвет уже занят величиной (P1), а капля и снежинка читаются и на
    печати, и в пересланной картинке.
    """
    values = scene.series(lambda row: row.precip_kg_m2)
    kinds = scene.series(lambda row: row.precip_type)
    base = track.y(0.0)
    for index, value in enumerate(values):
        if value is None:
            continue
        top = track.y(value)
        left = scene.x(index)
        scene.add(
            Rect(left, top, left + scene.day_width, base, PRECIP_FILL),
            Line(left, top, left + scene.day_width, top, PRECIP, width=2),
        )
    for index, kind in enumerate(kinds):
        if values[index] is None or kind is None:
            continue
        _draw_precip_icon(scene, track, index, kind)


def _draw_precip_icon(scene: _Scene, track: Track, index: int, kind: PrecipType) -> None:
    """Значок вида осадков над столбиком суток: капля, снежинка или обе (ICE-87).

    Значок вписан в квадрат со стороной :data:`PRECIP_ICON_SIZE` и стоит в полосе
    над шкалой (``Track.pad_top``): он говорит о виде, а не о количестве, поэтому не
    «плавает» по высоте вместе со столбиком и не спорит с ним за одно место даже у
    большой суммы суток. Квадрат вписывается в столбец суток, поэтому соседние сутки
    значок не перекрывает, а у сжатого окна значок мельчает вместе со столбцом; когда
    в столбце не остаётся даже четырёх пикселей, значок не рисуется — каша из двух
    силуэтов хуже их отсутствия (P7).
    """
    mixed = kind is PrecipType.MIXED
    count = 2 if mixed else 1
    size = min(
        PRECIP_ICON_SIZE, (scene.day_width - 2 - (count - 1) * PRECIP_ICON_GAP) / count
    )
    if size <= 4:
        return
    left = scene.x(index) + (scene.day_width - (size * count + PRECIP_ICON_GAP * (count - 1))) / 2
    center_y = (track.plot_top + TRACK_PAD + track.y_top) / 2
    if kind is PrecipType.RAIN or mixed:
        _draw_droplet(scene, left + size / 2, center_y, size, PRECIP)
    if kind is PrecipType.SNOW or mixed:
        snowflake_x = left + size + PRECIP_ICON_GAP + size / 2 if mixed else left + size / 2
        _draw_snowflake(scene, snowflake_x, center_y, size, PRECIP)


def _draw_droplet(
    scene: _Scene, center_x: float, center_y: float, size: float, color: Color
) -> None:
    """Капля — дождь: остриё вверху, низ дугой, бока — касательные к ней (ICE-87).

    Капля вписана в квадрат значка: остриё стоит по центру верхней стороны, самый низ
    силуэта — на нижней, ширина задана отдельно (капля выше, чем шире, иначе она
    читалась бы кругом). Бока проведены **касательными** к дуге низа, а не хордами:
    у касательной нет излома на стыке с дугой, поэтому силуэт и читается каплей, а не
    кругом с приставленным сверху шипом. Кривых у слоя примитивов нет, поэтому дуга
    низа набрана :data:`DROPLET_STEPS` точками, и её низ — самая нижняя точка силуэта.
    """
    width = size * DROPLET_WIDTH
    height = size * DROPLET_HEIGHT
    radius = width / 2
    top = center_y - height / 2
    circle_y = center_y + height / 2 - radius  # центр дуги низа: её низ и есть низ силуэта
    tilt = acos(radius / (circle_y - top))  # на сколько дуга отстоит от оси до касания
    outline: list[Point] = [(center_x, top)]
    span = 2 * pi - 2 * tilt
    for index in range(DROPLET_STEPS + 1):
        angle = tilt + span * index / DROPLET_STEPS
        outline.append((center_x + radius * sin(angle), circle_y - radius * cos(angle)))
    scene.add(Polygon(points=tuple(outline), color=color))


def _draw_snowflake(
    scene: _Scene, center_x: float, center_y: float, size: float, color: Color
) -> None:
    """Снежинка — снег: три луча через центр и веточки на каждом из шести концов (ICE-87).

    Лучи идут через 60°: у такой звезды шесть концов, как у снежинки. Веточки стоят
    под 60° к своему лучу, как у настоящей снежинки, но коротки — в мелком размере
    важна форма силуэта, а не подробности. Веточки есть у **каждого** конца: у первой
    редакции дорожки они стояли только на той половине луча, что обращена к его
    началу, поэтому веточки были у трёх концов из шести, и снежинка выходила однобокой.
    Пара веточек на конец, а не две: в клетке 16 пикселей вторая пара сливается с
    первой в пятно (проверено растром).
    """
    radius = size * SNOWFLAKE_RADIUS
    branch = radius * SNOWFLAKE_BRANCH
    for index in range(3):
        angle = radians(60 * index)
        step_x, step_y = sin(angle), -cos(angle)
        scene.add(
            Line(
                center_x - step_x * radius,
                center_y - step_y * radius,
                center_x + step_x * radius,
                center_y + step_y * radius,
                color,
                width=2,
            )
        )
        for half in (1, -1):  # обе половины луча: у снежинки все шесть концов равны
            for share in SNOWFLAKE_BRANCHES:
                foot = (
                    center_x + half * step_x * radius * share,
                    center_y + half * step_y * radius * share,
                )
                for side in (-1, 1):
                    tip = _rotate(
                        (foot[0] + half * step_x * branch, foot[1] + half * step_y * branch),
                        foot,
                        side * 60.0,
                    )
                    scene.add(Line(foot[0], foot[1], tip[0], tip[1], color, width=2))


def _draw_thresholds(
    scene: _Scene, track: Track, marks: Sequence[tuple[float, str, Color]]
) -> None:
    """Линии порогов одной дорожки с подписями (FR-39): у льда катание и комфорт, у снега отсечка.

    Пороги рисуются на дорожке своей величины (ICE-88): отсечка снега — на дорожке
    снега, катание и комфорт — на дорожке льда, потому что порог читают по той же
    шкале, что и величину (P1), а общего у этих порогов только форма линии.
    Линии идут поверх данных, а подписи — поверх линий: подпись порога и есть то,
    что читают (FR-39), поэтому соседний порог её не перечёркивает. Раньше строка
    подписи добавлялась вперемешку со своей линией (строки идут по возрастанию
    ``y``), и линия следующего порога срезала конец предыдущей подписи.
    """
    rows = sorted(
        (
            (track.y(value), f"{name} {cm_value(value)} СМ", color)
            for value, name, color in marks
        ),
        key=lambda row: row[0],
    )
    for line_y, _, color in rows:
        scene.add(Line(scene.x_left, line_y, scene.x_right, line_y, color, dash=5))
    for ((_, text, color), label_y) in zip(
        rows, _spread([row[0] - 3 for row in rows], font.LINE), strict=True
    ):
        scene.add(Text(scene.x_left + 5, label_y, text, color, valign="baseline"))


def _draw_forecast_line(
    scene: _Scene, forecast_x: float | None, plot_top: float, plot_bottom: float
) -> None:
    """Отметка стыка: пунктир через все дорожки от верха данных до оси дат (FR-10).

    Надпись к нему не нужна: подпись «СТЫК» встала бы рядом с именем водоёма и
    порядком подписей шапки, а что значит пунктир, сказано в подвале картинки.
    """
    if forecast_x is None:
        return
    scene.add(Line(forecast_x, plot_top, forecast_x, plot_bottom, SEAM, dash=5))


def _draw_measure_marks(
    scene: _Scene, item: LocationReport, plot_top: float, plot_bottom: float
) -> None:
    """Метки полевых замеров: вертикаль через все дорожки (1.6, ICE-95).

    Метка стоит на часе ряда, с которого действует замер (``applied_at``), а не на
    моменте из конфига: именно там расчёт переходит с расчётной толщины на измеренную,
    и метка встаёт ровно на излом дорожек. Замер, которому в ряду места не нашлось,
    остаётся без метки: о том, что он не вошёл, говорит запись отчёта (``applied``, P7),
    а замер за окном отчёта на оси не рисуется — суток нет, и метки нет.

    Подписи у метки нет (владелец, 2026-11-25): слово стояло поверх подписей дат и
    порогов, а говорило только «здесь замер» — то, что видно и по самой вертикали. Что
    это за линия и что она значит, сказано в подвале (:data:`MEASUREMENT_KEY`), а где
    она стоит — читают по оси дат.
    """
    for record in item.measurements:
        if record.applied_at is None:
            continue
        x = _moment_x(item, scene, record.applied_at)
        if x is None:
            continue
        scene.add(Line(x, plot_top, x, plot_bottom, MEASUREMENT, dash=5))


def _draw_footer(scene: _Scene, footer: Sequence[str], plot_bottom: float) -> None:
    """Подвал картинки: что значат штрихи, оговорка и атрибуция (FR-37, FR-38)."""
    for index, line in enumerate(footer):
        scene.add(Text(12, plot_bottom + 26 + index * font.LINE, line, MUTED))



def _subtitle(item: LocationReport, model: str, width: int) -> tuple[str, ...]:
    """Строки под именем водоёма: величина, статус, модель и целевой момент (FR-32).

    Всё, что нужно, чтобы картинку можно было обсуждать без отчёта: что
    посчитано, когда и по какой модели. Строки переносятся по словам и не
    уезжают за край листа. Снег в шапке назван так, как он лежит в целевой момент
    (ICE-98): пропитанный водой слой — снежурой, и теми же словами, что и в карточке
    отчёта, — их собирает :func:`~icewizard.report.model.snow_layer_text` (P2). У слоя,
    пропитанного не целиком (ICE-132), шапка называет оба числа — сколько мокрого
    низа и какова вся толщина, — иначе «снежура 3.0 см» читалась бы за весь снег, а
    весь он другой (ICE-131). Низ, которого в точности отчёта не видно (доли
    миллиметра: затопление впритык, 1.8.E п.9), числом не называется — шапка зовёт
    такой слой снежурой целиком (P7). Толщины целевого момента стоят только
    здесь: подписей величин у края дорожки нет (ICE-118) — там стоит шкала.
    """
    entry = item.entry
    moment = (
        moment_pair(entry.target_time, item.meta.timezone)
        if entry.target_time is not None
        else "нет данных"
    )
    snow = snow_layer_text(
        entry.h_snow_m,
        slush=entry.slush,
        slush_depth_m=entry.h_slush_m,
    ).upper()
    lines = [
        f"МОДЕЛЬ {model or 'НЕ УКАЗАНА'} · ЦЕЛЬ: {moment}",
        f"ЛЁД {cm_value(entry.h_ice_m)} СМ · {snow} · СТАТУС: {entry.status.value}",
    ]
    notes = (*entry.exclusions, *entry.warnings)
    if notes:
        lines.append(f"{'НЕТ ДАННЫХ' if entry.exclusions else 'ПРЕДУПРЕЖДЕНИЕ'}: {notes[0].text}")
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line, width - 24))
    return tuple(wrapped)


def _footer_lines(item: LocationReport, width: int) -> tuple[str, ...]:
    """Подвал: что значат штрихи и значки, оговорка и атрибуция источников (FR-37, FR-38).

    Оговорка обязана быть на картинке: её отчуждают отдельно от отчёта (её
    пересылают), а без оговорки и атрибуции расчёт читался бы как измерение
    безымянного источника. Значки осадков расшифрованы здесь: на дорожке вид
    осадков только нарисован, а пояснений у дорожки нет (ICE-89). Здесь же
    расшифрована метка замера (ICE-95): подписи у метки нет, и по картинке видно
    линию, но не то, что до неё дорожки посчитаны, а с неё идут от измеренного. И
    здесь же — заливка и знак у дорожки снега (ICE-98, ICE-101): заливка называет
    снежуру, а знак — место слоя, и по линии ни того, ни другого не видно, потому что
    величина у снега и снежуры одна.

    Атрибуция здесь полная — с точкой данных, — хотя отчёт называет источники
    сводкой без точек (ICE-91): у карточки водоёма одна точка, и лицензия при ней
    была бы повтором, а картинка уезжает от отчёта, и её точка данных стоит в её
    собственной подписи.
    """
    if item.forecast_from is None:
        hints = "ТОЛЬКО АРХИВ: ПРОГНОЗА В ОКНЕ НЕТ; РАЗРЫВ ЛИНИИ — ПРОПУСК СУТОК"
    else:
        hints = (
            "ПОДСВЕТКА — ПРОГНОЗНАЯ ЧАСТЬ; ПУНКТИР — СТЫК АРХИВА И ПРОГНОЗА;"
            " РАЗРЫВ ЛИНИИ — ПРОПУСК СУТОК"
        )
    lines = [hints]
    if any(record.applied for record in item.measurements):
        # Метка стоит на картинке тогда, когда замер встал в ряд: у локации без
        # вошедших замеров её нет, и расшифровка молчала бы о несуществующей линии (P7).
        lines.append(MEASUREMENT_KEY)
    if any(
        row.precip_type in (PrecipType.RAIN, PrecipType.SNOW, PrecipType.MIXED)
        for row in item.daily
    ):
        # Значок вида стоит только над сутками, где вид назван источником, поэтому
        # расшифровка появляется тогда же, когда на дорожке есть хоть один значок:
        # объяснять значки, которых не нарисовано, значило бы врать о картинке (P7).
        lines.append(PRECIP_KEY)
    if any(row.h_slush_m > 0.0 for row in item.daily):
        # Снежура отмечена на картинке заливкой, и заливка стоит в обеих сменах слоя: и
        # на льду, и в воде (ICE-101). Без расшифровки цветное пятно читалось бы как
        # ошибка, а расшифровка без таких суток — как обещание заливки, которой на
        # дорожке нет (P1, P7).
        lines.append(SLUSH_KEY)
    source = item.meta.archive_attribution
    if item.meta.forecast_attribution:
        source = (
            f"{source}; ПРОГНОЗ: {item.meta.forecast_attribution}"
            if source
            else item.meta.forecast_attribution
        )
    if not source:
        source = item.meta.point
    if source:
        lines.append(f"ИСТОЧНИК: {source}")
    lines.append(CHART_NOTE)
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line, width - 24))
    return tuple(wrapped)


def _target_row(item: LocationReport) -> DailyBreakdown:
    """Сутки целевого момента: по ним подписываются величины правого края (FR-24).

    Целевых суток в разбивке может не оказаться (данных не хватило на часть
    окна) — тогда берутся последние сутки ряда: подпись «что сейчас» остаётся
    честной, это фактические числа, а не подставленные (P7).
    """
    target_day = item.entry.target_day
    for row in item.daily:
        if row.day == target_day:
            return row
    return item.daily[-1]


def _forecast_x(item: LocationReport, scene: _Scene) -> float | None:
    """Координата стыка: доля суток, прошедшая до первого часа прогноза (FR-10).

    Стык — момент, а не сутки: он попадает внутрь столбца, и подсветка начинается
    ровно там, где кончился архив, а не с начала суток.
    """
    moment = item.forecast_from
    return None if moment is None else _moment_x(item, scene, moment)


def _moment_x(item: LocationReport, scene: _Scene, moment: datetime) -> float | None:
    """Координата момента на оси дат; ``None`` — этих суток на оси нет (P7).

    Момент переводится в пояс локации (:attr:`LocationMeta.timezone`): сутки оси —
    календарные местные, как и сутки разбивки (FR-32), и UTC поставил бы метку на
    чужой столбец. Внутри столбца момент занимает долю суток, поэтому стык архива с
    прогнозом и метка замера стоят там, где случились, а не на границе суток.
    """
    zone = local_zone(item.meta.timezone)
    local = moment.astimezone(zone)
    if local.date() not in scene.days:
        return None
    midnight = datetime.combine(local.date(), time.min, tzinfo=zone)
    share = (local - midnight).total_seconds() / 86400.0
    return scene.x(scene.days.index(local.date())) + share * scene.day_width


def _corridor_values(
    item: LocationReport, scene: _Scene
) -> tuple[list[float | None], list[float | None]]:
    """Границы коридора, выровненные по столбцам оси: нет суток — нет и полосы (P7)."""
    by_day = {row.day: row for row in item.corridor_daily}
    highs: list[float | None] = []
    lows: list[float | None] = []
    for day in scene.days:
        corridor = by_day.get(day)
        highs.append(None if corridor is None else corridor.high_m)
        lows.append(None if corridor is None else corridor.low_m)
    return highs, lows


def _corridor_label(item: LocationReport, target: DailyBreakdown) -> str:
    """Подпись полосы коридора: размах пресетов в сантиметрах (FR-40).

    Формулировка диапазона берётся у самого коридора (``ModelCorridor.range_text``):
    одна величина не должна называться по-разному на картинке и в строке ``md``.
    Состав пресетов не перечисляется: он есть в ``md`` и ``json``, а длинная строка
    на картинке залезла бы на соседние дорожки. Пусто — коридора нет, и полосы
    тоже нет (P7).
    """
    corridor = item.corridor
    if corridor is not None:
        return f"КОРИДОР ПРЕСЕТОВ: {corridor.range_text}"
    rows = [row for row in item.corridor_daily if row.day == target.day]
    if not rows:
        return ""
    if rows[0].low_m == rows[0].high_m:
        return f"КОРИДОР ПРЕСЕТОВ: {cm_value(rows[0].low_m)} СМ"
    return f"КОРИДОР ПРЕСЕТОВ: {cm_value(rows[0].low_m)}…{cm_value(rows[0].high_m)} СМ"


def _ice_thresholds(item: LocationReport) -> tuple[tuple[float, str, Color], ...]:
    """Пороги льда с подписями (FR-39): катание и комфорт — на дорожке льда."""
    thresholds = item.thresholds
    return (
        (thresholds.min_ice_m, "КАТАНИЕ", THRESHOLD_MIN),
        (thresholds.comfortable_ice_m, "КОМФОРТ", THRESHOLD_COMFORT),
    )


def _snow_thresholds(item: LocationReport) -> tuple[tuple[float, str, Color], ...]:
    """Порог снега с подписью (FR-39): отсечка снега — на дорожке снега (ICE-88)."""
    return ((item.thresholds.snow_max_m, "ОТСЕЧКА СНЕГА", THRESHOLD_SNOW),)


def _day_text(day: date) -> str:
    """Подпись суток на оси: ``17.11`` — так даты читаются по-русски (NFR-9)."""
    return f"{day.day:02d}.{day.month:02d}"


def _day_width(count: int) -> float:
    """Ширина столбца суток: удобная, но не уже читаемой и не шире файла.

    Ширина картинки растёт с числом суток — у каждого столбца своя дата, — но у
    длинной реконструкции столбцы сжимаются: файл должен открываться, а не
    упираться в предел просмотрщика.
    """
    if count <= 0:
        raise ValueError(f"суток должно быть хотя бы одно, получено {count}")
    return max(PLOT_WIDTH_MIN / count, min(DAY_WIDTH, PLOT_WIDTH_MAX / count))


def _label_step(day_width: float) -> int:
    """Через сколько суток подписывать дату: ``ДД.ММ`` не должны слипаться."""
    step = 1
    while step * day_width < LABEL_MIN_WIDTH:
        step += 1
    return step



def _bounds(
    values: Sequence[float | None], ticks: int
) -> tuple[float, float, tuple[float, ...]]:
    """Границы и деления шкалы: «круглые» числа, вмещающие все значения.

    Шкала округляется наружу: если максимум ряда 8.4 см, верх будет 10, а не 8.4
    — подпись деления должна читаться человеком, а не повторять ряд. Пропуски
    (``None``) в расчёт не идут, а если значений нет вовсе — шкала 0…1: пустая
    дорожка всё равно подписана и не врёт нулём (P7).
    """
    known = [value for value in values if value is not None]
    if not known:
        return 0.0, 1.0, (0.0, 1.0)
    low, high = min(known), max(known)
    if high == low:
        high = low + 1.0
    step = _nice_step((high - low) / max(1, ticks - 1))
    first = floor(low / step) * step
    last = ceil(high / step) * step
    while (last - first) / step > 7:
        step = _nice_step(step * 1.5)
        first = floor(low / step) * step
        last = ceil(high / step) * step
    count = int(round((last - first) / step))
    return first, last, tuple(round(first + index * step, 9) for index in range(count + 1))


def _nice_step(raw: float) -> float:
    """«Круглый» шаг шкалы: 1, 2, 2.5, 5, 10, 20, … — по порядку величины."""
    if raw <= 0.0:
        return 1.0
    magnitude = 10.0 ** floor(log10(raw))
    for factor in (1.0, 2.0, 2.5, 5.0):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10.0 * magnitude


def _number(value: float, decimals: int) -> str:
    """Число подписи деления: ``-20``, ``7.0`` — по числу знаков дорожки."""
    return f"{value:.{decimals}f}"


def _step_decimals(step: float) -> int:
    """Сколько знаков нужно самому шагу шкалы, чтобы подпись деления не округлилась.

    Шаг 2.5 см целыми знаками не записать: ``2.5`` превратилось бы в ``2``, а ``7.5``
    — в ``8``, и подписи разошлись бы с линиями (P1). Нужное число знаков берётся у
    шага, а не у дорожки: у целых шагов подписи остаются целыми.
    """
    for decimals in (0, 1, 2):
        rounded = round(step, decimals)
        if abs(step - rounded) <= 1e-9 * max(1.0, abs(step)):
            return decimals
    return 3


def _wrap(text: str, width_px: float) -> tuple[str, ...]:
    """Разбить текст на строки по словам: подпись не уезжает за край листа.

    Слово длиннее строки остаётся как есть: разрезать его посередине хуже, чем
    показать целиком — читатель поймёт, а обрывок названия источника нет.
    """
    limit = max(8, int(width_px // font.ADVANCE))
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
    if current:
        lines.append(current)
    return tuple(lines) if lines else ("",)


def _spread(positions: Sequence[float], gap: float) -> tuple[float, ...]:
    """Развести подписи по вертикали: две подписи не должны наложиться (P7).

    Подписи идут по возрастанию ``y``; слишком близкие сдвигаются вниз ровно
    настолько, чтобы обе читались. Возвращаются координаты в исходном порядке.
    """
    result = list(positions)
    previous: float | None = None
    for index in sorted(range(len(result)), key=lambda item: result[item]):
        value = result[index]
        if previous is not None and value - previous < gap:
            value = previous + gap
            result[index] = value
        previous = value
    return tuple(result)


def _runs(values: Sequence[float | None]) -> tuple[tuple[int, ...], ...]:
    """Индексы подряд идущих суток с величиной: где величины нет, там разрыв (P7)."""
    runs: list[tuple[int, ...]] = []
    current: list[int] = []
    for index, value in enumerate(values):
        if value is None:
            if current:
                runs.append(tuple(current))
                current = []
            continue
        current.append(index)
    if current:
        runs.append(tuple(current))
    return tuple(runs)


def _pairs(
    first: Sequence[float | None], second: Sequence[float | None]
) -> tuple[tuple[int, ...], ...]:
    """Сутки, где обе величины есть: площадь между ними рисуется только там (P7)."""
    both: list[float | None] = [
        None if (left is None or right is None) else 1.0
        for left, right in zip(first, second, strict=True)
    ]
    return _runs(both)


def _step(
    run: Sequence[int], values: Sequence[float | None], scene: _Scene, track: Track
) -> tuple[Point, ...]:
    """Ступенчатая ломаная по суткам: значение держится сутки, между сутками — скачок.

    Точки двух соседних суток стоят на одной вертикали, поэтому линия получается
    ступенью, а не наклонной: величина известна на сутки, а не «между ними».
    """
    points: list[Point] = []
    for index in run:
        value = values[index]
        if value is None:
            continue
        y = track.y(value)
        points.append((scene.x(index), y))
        points.append((scene.x(index + 1), y))
    return tuple(points)


def _rotate(point: Point, center: Point, degrees: float) -> Point:
    """Повернуть точку вокруг центра на угол в градусах (``y`` растёт вниз, как в холсте).

    Нужна веточкам снежинки: они стоят под 60° к своему лучу, и считать их второй
    раз через синусы с косинусами было бы тем же самым, но с другим знаком ошибки.
    """
    angle = radians(degrees)
    dx, dy = point[0] - center[0], point[1] - center[1]
    return (
        center[0] + dx * cos(angle) - dy * sin(angle),
        center[1] + dx * sin(angle) + dy * cos(angle),
    )


def _area(points: Sequence[Point], base_y: float) -> tuple[Point, ...]:
    """Замкнуть ступенчатую ломаную до линии ``base_y``: площадь под рядом."""
    if not points:
        return ()
    return (*points, (points[-1][0], base_y), (points[0][0], base_y))


def _strokes(points: Sequence[Point], color: Color, *, width: int = 1) -> tuple[Line, ...]:
    """Ломаная набором отрезков: у слоя примитивов линия одна, а ряд — ступени."""
    return tuple(
        Line(begin[0], begin[1], end[0], end[1], color, width=width)
        for begin, end in zip(points, points[1:], strict=False)
    )

