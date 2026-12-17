"""Данные отчёта: паспорт локации, сутки и сборка (FR-27, FR-32, FR-37).

Отчёт — шаг конвейера 1.8.G между ранжированием (ICE-42) и доставкой
(FR-29…FR-31, ICE-44). Здесь собираются *данные* отчёта, а вёрстка живёт в
:mod:`icewizard.report.console`, :mod:`~icewizard.report.markdown`,
:mod:`~icewizard.report.csv_out` и :mod:`~icewizard.report.json_out`. Модуль чистый
(P2): ни сети, ни файлов — на выходе структуры, а не текст.

Что откуда берётся (FR-27, FR-32):

* строка ранжирования (:class:`~icewizard.ranking.RankingEntry`) — место, статус,
  толщина в целевом моменте, прирост за сутки, снег, пометки и причины;
* сутки отчёта (:class:`DailyBreakdown`) — толщина из ``h_ice_daily_m``, снег из
  ряда состояний, минимум/средняя температура и ATDD из часового ряда
  (пропуски не подменяются нулём, P7);
* паспорт локации (:class:`LocationMeta`) — то, что задано конфигом: точка
  источника, атрибуция (FR-37) и происхождение начального состояния (FR-32);
* коридор эмпирических методов (:class:`ModelCorridor`) — толщина в том же
  целевом моменте, но посчитанная пресетами ``stefan``/``ashton``/``ajne``:
  ряды пресетов считает конвейер, отчёт берёт из них значение целевого часа
  (ICE-50, решение Q7);
* выпавшие локации (:class:`DroppedLocation`) — те, по которым прогон не
  состоялся: строки у них нет, а причина есть (FR-32, FR-35, ICE-83).

Порядок строк — порядок отчёта 1.10: рейтинг по FR-26, затем строки без данных в
порядке конфигурации (:func:`build_report` переносит его из :class:`Ranking`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..models import PRESET_MODELS
from ..models.base import PrecipType
from ..providers.base import HourlySeries, combine_precip_types
from ..ranking import (
    Ranking,
    RankingEntry,
    RankingThresholds,
    daily_representative_index,
    hours_by_day,
    local_zone,
)
from ..state import StateSeries
from ..units import SECONDS_PER_HOUR, atdd_k_s, k_s_to_c_day, m_to_cm

_T = TypeVar("_T")

__all__ = [
    "MAX_DAY_COLUMNS",
    "NAME_WIDTH",
    "STATUS_WIDTH",
    "DailyBreakdown",
    "DailyCorridor",
    "DroppedLocation",
    "LocationMeta",
    "LocationReport",
    "MeasurementRecord",
    "ModelCorridor",
    "Report",
    "ReportError",
    "as_local",
    "build_location_report",
    "build_report",
    "cm_text",
    "cm_value",
    "day_columns",
    "iso_moment",
    "moment_pair",
    "moment_text",
    "number_text",
    "sources_summary",
    "thresholds_line",
]

#: Сколько столбцов суток показывает таблица: больше — уже не таблица, а лента.
#: Целевые сутки в наборе остаются всегда (FR-24), остальные берутся равномерно.
MAX_DAY_COLUMNS = 7

#: Ширина столбца с названием водоёма в консольной таблице, символов.
NAME_WIDTH = 24

#: Ширина столбца «Статус» в консольной таблице, символов.
STATUS_WIDTH = 22

#: Прочерк для величины, которой в ряду нет (P7: не ноль и не выдумка).
DASH = "—"

#: Часов в сутках UTC: сутки отчёта — календарные, а не «последние 24 ч».
HOURS_PER_DAY = 24


class ReportError(ValueError):
    """Отчёт не собирается: данные прогона не согласованы (внутренняя ошибка)."""


@dataclass(frozen=True)
class LocationMeta:
    """Паспорт локации для отчёта (FR-32, FR-37) — то, что задаётся конфигом.

    Собирает его вызывающий (CLI): провайдер и точка данных известны до расчёта,
    а ``initial_state`` — это происхождение начального состояния, о котором
    отчёт обязан сказать (замер / температура воды / авто-старт). Атрибуция
    приходит двумя видами: полной (:attr:`archive_attribution`,
    :attr:`forecast_attribution` — по одной на ряд) и короткой
    (:attr:`source_summary` — для сводки отчёта, ICE-91).
    """

    location_id: str
    name: str
    timezone: str = "UTC"
    provider_id: str = ""
    provider_type: str = ""
    point: str = ""
    """Подпись точки данных: пункт, номер станции или координаты (FR-03, FR-37)."""

    lat: float | None = None
    """Широта водоёма, ° (FR-02) — центр, по которому водоём стоит на карте.

    Не то же, что :attr:`point`: точку данных выбирает источник (FR-03), и она
    бывает станцией за десятки километров, а эта пара описывает сам водоём.
    ``None`` — паспорт собран без записи конфига (картинки, тесты): пункт
    «Координаты» тогда не печатается (P7).
    """

    lon: float | None = None
    """Долгота водоёма, ° (FR-02): пара к :attr:`lat`."""

    depth_m: float | None = None
    """Средняя глубина водоёма, м (FR-02) — по ней считается остывание воды.

    ``None`` — паспорт собран без записи конфига, и пункт «Глубина» не
    печатается (P7).
    """

    archive_attribution: str = ""
    """Атрибуция архива для отчёта (FR-37): источник, лицензия, ссылка."""

    forecast_attribution: str = ""
    """Атрибуция прогноза (FR-37); пусто — прогноза в прогоне не было."""

    source_summary: str = ""
    """Атрибуция источника без точки данных — для сводки отчёта (FR-37, ICE-91).

    Ту же строку источник отдаёт в ряду
    (:attr:`~icewizard.providers.base.HourlySeries.source_short`), а конвейер
    переносит в паспорт. Точка данных (:attr:`point`) в неё не входит:
    она у каждого водоёма своя (FR-03), и сводка называет её отдельно — иначе
    лицензия и условия источника повторялись бы в отчёте столько раз, сколько
    водоёмов в прогоне. Пусто — короткой подписи у источника нет: сводка печатает
    полную атрибуцию, как раньше (FR-37 не отменяется).
    """

    initial_state: str = ""
    """Происхождение начального состояния: «замер 2024-12-01 (8 см)», «авто: …»."""


@dataclass(frozen=True)
class DailyBreakdown:
    """Сутки отчёта (FR-32): толщина, снег, температура, ветер, облачность и осадки.

    Сутки — календарные в поясе локации (:attr:`LocationMeta.timezone`), те же,
    что считает ранжирование (``h_ice_daily_m``): столбцы ``+N`` консольной
    таблицы, сутки ``md``/``csv``/``json`` и график обязаны говорить об одних
    сутках. Набор суток — всё окно отчёта (архив и прогноз): графику нужна общая
    ось дат со стыком, а не только прогнозная часть. Суток без единого часа с
    температурой в наборе нет (ICE-90): расчёт по ним не шёл, и величины суток
    были бы перенесёнными с прошлых, — такие сутки остаются на оси картинки
    разрывом, а часы пропуска названы строкой «Данные» (``no_temp_hours``).
    """

    day: date
    h_ice_m: float
    """Толщина льда на полдень суток, м — то же значение, что в ``h_ice_daily_m``."""

    dh_m: float | None
    """Прирост за сутки, м; ``None`` — предыдущей толщины в ряду нет."""

    m_snow_kg_m2: float
    h_snow_m: float
    temp_min_c: float | None
    temp_avg_c: float | None
    temp_max_c: float | None = None
    """Дневной максимум температуры, °C; ``None`` — часов с температурой не было (P7)."""

    wind_ms: float | None = None
    """Средняя за сутки скорость ветра, м/с; ``None`` — ветра в ряду не было (P7)."""

    cloud_fraction: float | None = None
    """Средняя за сутки облачность, доля 0…1 (P1); ``None`` — облачности не было (P7)."""

    precip_kg_m2: float | None = None
    """Сумма осадков за сутки, кг/м² (1 кг/м² ≡ 1 мм слоя воды).

    Осадки складываются, а не усредняются: сумма суток — это то, что выпало.
    ``None`` — измеренных осадков в сутках не было вовсе, ``0.0`` — измеренный
    ноль («не выпадало»): это разные вещи, и отчёт их не путает (P7).
    """

    precip_type: PrecipType | None = None
    """Вид осадков суток: свёртка видов часов (:func:`combine_precip_types`).

    ``NONE``, ``RAIN``, ``SNOW``, ``MIXED`` и ``UNKNOWN`` — то же правило, которым
    час складывается из сводок станции: за сутки дождь рядом со снегом дают смешанные
    осадки. ``None`` — источник вида не называл ни в один час суток (FR-07, P7).
    """

    atdd_c_day: float = 0.0
    """Градусо-сутки оттепели за сутки, °C·сут — по часам, что есть в ряду (P7)."""

    hours: int = 0
    """Сколько часов суток нашлось в ряду: меньше 24 — были пропуски (FR-10)."""

    slush: bool = False
    """Слой на полдень суток был снежурой — пропитан водой (1.8.E п.9).

    Снежура — снег, утопивший лёд (или лёгший в воду, если льда нет): поры заняты
    водой, и она держит тот же объём, что занимал сухой слой, поэтому толщина слоя
    считается по плотности сухой упаковки, а плотность и теплопроводность — по
    плотности снежуры (``snow.slush_density_kg_m3``). Стоит признак рядом с толщиной
    по смыслу, а не по порядку полей: у ``h_snow_m`` поля со значением по умолчанию
    быть не может. Дорожка снега заливает пропитанную толщу от нулевой линии
    (:attr:`h_slush_m`, :attr:`slush_level_m`), а линия толщины идёт по всему слою
    (:attr:`snow_level_m`): мокрый слой на льду стоит над нулём, слой в воде — под
    ним. Разбивка ``md`` и выгрузки печатают толщину как есть: знак — приём
    картинки, а не измеренная величина (P1).

    Мокрым бывает и не весь слой: у наблюдения с названной толщиной низа
    (``slush_depth_m``, ICE-132) пропитан только низ, и его толщину несут
    :attr:`h_slush_m` и :attr:`slush_level_m`. Признак при этом всё равно ``true``:
    он говорит «слой мокрый», а не «слой мокрый целиком».
    """

    h_slush_m: float = 0.0
    """Толщина пропитанного водой низа слоя на полдень суток, м (1.8.E п.9, ICE-131).

    ``0.0`` — слой сухой. Низ пропитан либо на всю толщину (``h_slush_m == h_snow_m``,
    ``slush: true`` без названной толщины), либо на названную наблюдением часть
    (``h_slush_m < h_snow_m``, ``slush_depth_m``, ICE-132): верх над ней остаётся
    сухим снегом. Дорожка снега заливает пропитанную часть от нулевой линии
    (:attr:`slush_level_m`), а линия толщины идёт по всему слою
    (:attr:`snow_level_m`): два числа об одном слое, и порознь они не читаются.
    """

    h_snow_blown_m: float = 0.0
    """Толщина слоя, снесённого ветром за сутки, м (1.8.E п.10).

    ``0.0`` — ветра сверх порога в сутках не было либо снег в них не сносился: снос
    берёт только сухой и рыхлый слой (:meth:`~icewizard.snow.SnowCover.blown_share`).
    Величина складывается из часов суток: у каждого часа снесённая масса переведена в
    высоту плотностью слоя того же часа
    (:meth:`~icewizard.snow.SnowCover.blown_h_m`) — как складываются осадки, а не
    усредняются. Толщины у снесённого снега в слое уже нет, и живой величиной суток
    она не является: это то, чего слой лишился (P1). Дорожка снега рисует её заливкой
    над линией слоя (:attr:`snow_top_level_m`), а рядом с :attr:`h_snow_m` она стоит
    потому, что отвечает на тот же вопрос — сколько было снега.
    """

    @property
    def gaps(self) -> int:
        """Сколько часов суток в ряду отсутствует."""
        return HOURS_PER_DAY - self.hours

    @property
    def slush_in_water(self) -> bool:
        """Слой лежит в воде: пропитан водой, а льда под ним нет (1.8.E п.9).

        Так выглядят сутки, где под мокрым слоем льда нет: замер «льда нет»
        (``ice_thickness_m: 0``, 1.6) ставит слой в воду, и он стоит там, пока его час
        не посчитан, — пропуск часа состояния не меняет (ICE-90). Первый посчитанный
        час решает место заново: морозный морозит воду пор в тонкий лёд (п.9), а тёплый
        сносит слой — со льдом и без него снега не бывает (п.5).
        """
        return self.slush and self.h_ice_m <= 0.0

    @property
    def slush_on_ice(self) -> bool:
        """Слой лежит на льду и пропитан водой: снежура на льду (1.8.E п.9).

        Так выглядит снег, утопивший лёд: вода выступила на его поверхность и заняла
        поры, а сам слой остался лежать на льду.
        """
        return self.slush and self.h_ice_m > 0.0

    @property
    def snow_level_m(self) -> float:
        """Уровень снега со знаком: ``-h_snow_m`` — слой лежит в воде (1.8.E п.9).

        Величина та же — толщина слоя (``h_snow_m``), — а знак говорит, где слой
        лежит: ноль шкалы — поверхность льда (или воды, если льда нет), минус — слой
        на воде, где льда под ним нет. Мокрый слой на льду стоит выше нуля: он лежит
        не в воде, а на льду, и воду держат его поры. Знак — приём картинки, поэтому
        он живёт здесь, а не в толщине: разбивка и выгрузки печатают толщину как
        есть (P1).
        """
        return -self.h_snow_m if self.slush_in_water else self.h_snow_m


    @property
    def slush_level_m(self) -> float:
        """Уровень пропитанного низа со знаком: ``-h_slush_m``, если слой лежит в воде.

        Величина та же, что у :attr:`snow_level_m`, но о части слоя: до неё заливка
        снежуры. Знак повторяет знак слоя: слой на воде целиком ниже её поверхности,
        и верх сухим быть не может — там пропитан весь слой (``slush_in_water``).
        Ноль — сухой слой: заливать нечего, и дорожка остаётся прозрачной.
        """
        return -self.h_slush_m if self.slush_in_water else self.h_slush_m

    @property
    def snow_top_level_m(self) -> float:
        """Уровень верха слоя, каким он был бы без сноса, м (1.8.E п.10).

        Та же величина, что :attr:`snow_level_m`, но у слоя с неснесённым снегом:
        ``snow_level_m + h_snow_blown_m``. Снесённый ветром снег лежал поверх
        оставшегося, поэтому и высота его прибавляется сверху — заливка дорожки
        снега встаёт над линией слоя, а не под нею, как заливка снежуры (п.9).
        Дней без сноса это не касается: там прибавляется ноль, и верх совпадает с
        линией. Знак берётся у слоя (:attr:`snow_level_m`): снесённый снег слой не
        переносит, он отвечает на вопрос «сколько было», а не «где лежит».
        """
        return self.snow_level_m + self.h_snow_blown_m


@dataclass(frozen=True)
class DailyCorridor:
    """Полоса коридора пресетов на сутки — то, что рисует график (ICE-73, FR-40).

    Коридор в отчёте — толщина пресетов в целевом моменте (FR-40); на графике он
    растёт во времени, поэтому нужны границы каждых суток. ``low_m``/``high_m`` —
    минимум и максимум пресетов на полдень суток в поясе локации. Сутки — те же, что
    у разбивки отчёта (:class:`DailyBreakdown`): полоса идёт по суткам картинки, а
    не по часам ряда, поэтому она кончается там же, где дорожки (ICE-90).
    """

    day: date
    low_m: float
    high_m: float

    @property
    def spread_m(self) -> float:
        """Размах полосы за сутки, м."""
        return self.high_m - self.low_m


@dataclass(frozen=True)
class ModelCorridor:
    """Коридор эмпирических методов: та же толщина, но посчитанная пресетами (ICE-50).

    Зачем: ядро (``energy``) учитывает ветер, облачность и снег, а пресеты
    ``stefan``/``ashton``/``ajne`` — грубее. Их разброс показывает, насколько
    расчёт зависит от выбора модели (решение Q7): ядро — это расчёт, коридор —
    мера осторожности. Величины — толщина в *том же* целевом моменте, что у
    строки ранжирования: сравнивать разные часы нельзя.
    """

    values: tuple[tuple[str, float], ...]
    """Имя пресета → толщина в целевом моменте, м; порядок — ``models.PRESET_MODELS``."""

    @property
    def low_m(self) -> float:
        """Нижняя граница коридора, м: минимум по пресетам."""
        return min(value for _, value in self.values)

    @property
    def high_m(self) -> float:
        """Верхняя граница коридора, м: максимум по пресетам."""
        return max(value for _, value in self.values)

    @property
    def spread_m(self) -> float:
        """Размах коридора, м: ``high - low``."""
        return self.high_m - self.low_m

    @property
    def range_text(self) -> str:
        """Коридор строкой: ``4.2…6.8 см``; совпадение пресетов — одно значение."""
        if self.low_m == self.high_m:
            return cm_text(self.low_m)
        return f"{cm_value(self.low_m)}…{cm_text(self.high_m)}"

    @property
    def models_text(self) -> str:
        """Пресеты с их толщинами: ``stefan 5.1 см, ashton 3.4 см, ajne 4.2 см``."""
        return ", ".join(f"{name} {cm_text(value)}" for name, value in self.values)


@dataclass(frozen=True)
class MeasurementRecord:
    """Полевой замер в отчёте: момент, что измерено и что из этого взял расчёт (1.6, 1.10).

    Замер — то, что владелец увидел на льду своими глазами, поэтому отчёт называет
    все замеры локации, а не только тот, что завёл ряд: по списку видно, чем ряд
    подтверждён и чего в нём не хватает (P7). Момент — тот самый, что задан
    конфигом вместе с часом: замер стоит в ряду по своему часу, а не по суткам
    целиком (1.8.A). ``applied_at`` — час ряда, с которого расчёт заведён по
    этому замеру: замер важнее расчёта, и после него лёд снова идёт своим ходом.

    Величины выгружаются как измерены: ``None`` в :attr:`ice_thickness_m` — «не
    измерена», а не ноль (P7), а ``0`` — «льда нет»: снег такого замера лежит не на
    льду, а в воде (снежура, 1.8.E п.9). Снежуру владелец называет и сам —
    :attr:`slush`: пропитанный водой снег видно своими глазами, а по одной массе
    слоя модель нашла бы его не всегда (критерий затопления, п.9).
    """

    moment: datetime
    """Момент замера в UTC: час, записанный по часам локации (FR-32, 1.6)."""

    snow_depth_m: float
    """Измеренная толщина снега, м — обязательная часть замера (1.6)."""

    ice_thickness_m: float | None
    """Измеренная толщина льда, м; ``None`` — не измерена, а не ноль (P7)."""

    slush: bool = False
    """Замер сообщил снежуру: снег пропитан водой (``slush: true``, 1.8.E п.9).

    Место слоя называет измеренный лёд: лёд есть — снежура на льду, лёд измерен
    нулём — снежура в воде (тогда снежура видна и без поля,
    :attr:`slush_in_water`). Без :attr:`slush_depth_m` поле говорит о слое целиком.
    """

    slush_depth_m: float = 0.0
    """Измеренная толщина пропитанного водой низа слоя, м (``slush_depth_m``, ICE-132).

    ``0.0`` — замер о таком не говорил: слой либо сухой, либо (при ``slush: true``)
    пропитан целиком. Толщина :attr:`snow_depth_m` — снег **целиком**, а не сухая
    часть: ``{snow_depth_m: 0.08, slush_depth_m: 0.03}`` читается «8 см снега, из них
    нижние 3 мокрые». Замер с толщиной низа читается снежурой и без флага
    :attr:`slush`: толщина уже говорит, что мокрое в слое есть (1.6).
    """

    applied_at: datetime | None = None
    """Час ряда, с которого действует замер, UTC; ``None`` — в ряд не встал (P7)."""

    starts: bool = False
    """Замер завёл ряд: его толщина льда и есть начальное состояние (1.8.A)."""

    ice_reset: bool = False
    """Замер вернул лёд к измеренной толщине: с его часа расчёт идёт от неё (1.6)."""

    snow_reset: bool = False
    """Замер завёл слой снега: с его часа снег считается наблюдённым (1.8.E)."""

    @property
    def applied(self) -> bool:
        """Вошёл ли замер в ряд расчёта: у не вошедшего нет часа, с которого он действует."""
        return self.applied_at is not None

    @property
    def slush_in_water(self) -> bool:
        """Слой замера лежит в воде: лёд измерен нулём («льда нет», 1.8.E п.9).

        Ноль — измерение, а не пропуск: под слоем открытая вода, и снег пропитан
        ею независимо от поля ``slush`` — топить его нечему (P7).
        """
        return self.ice_thickness_m is not None and self.ice_thickness_m <= 0.0

    @property
    def slush_layer(self) -> bool:
        """Слой замера — снежура: он пропитан водой (1.8.E п.9).

        Вода приходит тремя путями: её увидел владелец (:attr:`slush`), её толщину
        владелец назвал (:attr:`slush_depth_m`, ICE-132) или лёд под слоем измерен
        нулём — тогда слой лежит прямо в воде (:attr:`slush_in_water`). Пустой слой
        снежурой не бывает: пропитывать нечего.
        """
        return self.snow_depth_m > 0.0 and (
            self.slush or self.slush_depth_m > 0.0 or self.slush_in_water
        )

    @property
    def slush_partial(self) -> bool:
        """Мокрым назван только низ слоя, и число о нём видно (ICE-132).

        Тогда слова о замере называют два числа — снежуру и весь снег
        (:func:`snow_layer_text`): по одному не видно, весь слой пропитан или его низ.
        Низ, который в точности отчёта печатается нулём (доли миллиметра), числом не
        называется (:func:`named_slush_depth_m`), и тогда слой назван снежурой целиком.
        """
        return named_slush_depth_m(self.snow_depth_m, self.slush_depth_m) > 0.0

    @property
    def values_text(self) -> str:
        """Что в замере измерено: ``снег 3.0 см, лёд 8.0 см`` (снег обязателен, 1.6).

        Замеров бывает три вида, и отчёт называет каждый своими словами (1.6):
        лёд измерен, лёд не измерен (``None`` — лунку не пробивали, P7) и «льда
        нет» (``0`` — открытая вода под снегом, то есть снежура, 1.8.E п.9).
        Ноль — это измерение, а не пропуск: он читается той же строкой, что и
        строка старта расчёта (``_measurement_note``), чтобы отчёт говорил про
        замер одними словами. Слой называет :func:`snow_layer_text`: снегом —
        сухой, снежурой — пропитанный водой, а у замера с названной толщиной низа
        (ICE-132) — обеими числами («снежура 3.0 см, всего снега 8.0 см»), чтобы
        мокрые сантиметры не читались за весь снег.
        """
        if self.slush_in_water:
            if self.snow_depth_m <= 0.0:
                return "льда нет, снега нет"
            layer = snow_layer_text(self.snow_depth_m, slush=True)
            return f"льда нет, {layer}"
        layer = snow_layer_text(
            self.snow_depth_m, slush=self.slush, slush_depth_m=self.slush_depth_m
        )
        if self.ice_thickness_m is None:
            return f"{layer}, лёд не измерен"
        return f"{layer}, лёд {cm_text(self.ice_thickness_m)}"

    @property
    def effect_text(self) -> str:
        """Что замер сделал с расчётом (1.6, 1.8.A); пусто — применения нет.

        Эти слова — о работе модели, а не о наблюдении, поэтому в строку замера
        (:meth:`text`) они не входят: человеку список замеров называет одни данные,
        а след читает машинный канал (``json``, поле ``effect``) рядом с флагами
        применения. Молчания о следе быть не может (P7): замер либо завёл ряд, либо заново
        задал лёд и снег, либо в расчёт не вошёл — и о каждой из этих ветвей
        отчёт говорит своими словами. Замер «льда нет» — особый случай возврата
        льда: он не задаёт толщину, а обнуляет её, и снег такого замера лежит в
        воде (снежура, 1.8.E п.9) — об этом сказано словом «обнулён», а не
        «заведён от измеренной толщины». Снежура, увиденная на льду (``slush``),
        названа своим словом: слой заведён не просто по замеру, а пропитанным
        водой (п.9), и почему — сказано там же. У замера с названной толщиной низа
        (``slush_depth_m``, ICE-132) слово о снежуре несёт оба числа — сколько
        пропитано и какова вся толщина: по одному не видно, весь слой мокрый или
        его низ.
        """
        if not self.applied:
            return "в расчёт не вошёл: этот час вне часов расчёта (P7)"
        parts: list[str] = []
        if self.starts:
            parts.append("от него заведён расчёт (начало ряда)")
        elif self.ice_reset:
            parts.append(
                "лёд заведён заново от измеренной толщины"
                if self.ice_thickness_m
                else "лёд обнулён по замеру: льда нет, снег лёг в воду (1.8.E п.9)"
            )
        if self.snow_reset:
            if not self.slush_layer:
                parts.append("снег заведён по замеру")
            elif self.slush_in_water:
                parts.append("снежура заведена по замеру")
            elif self.slush_partial:
                parts.append(
                    "снежура заведена по замеру: низ слоя пропитан на "
                    f"{cm_text(self.slush_depth_m)} из {cm_text(self.snow_depth_m)} (1.8.E п.9)"
                )
            else:
                parts.append("снежура заведена по замеру: слой пропитан водой (1.8.E п.9)")
        if self.applied_at is not None and self.applied_at != self.moment:
            parts.append(f"в ряду встал с {iso_moment(self.applied_at)}")
        if not parts:
            parts.append("заводить оказалось нечего: лёд не измерен, снег выключен")
        return ", ".join(parts)

    def text(self, tz_name: str | None = None) -> str:
        """Строка замера для отчёта: ``2026-11-24 21:00 MSK — снег 3.0 см, лёд 8.0 см``.

        Запись называет только наблюдение: момент и измеренные величины (1.6).
        Следа в расчёте здесь нет (:attr:`effect_text`): это работа модели, а не то,
        что владелец увидел на льду, и довеском к данным он на каждой записи списка
        только мешал бы читать сами замеры. Момент показан в местном времени точки
        (FR-32): час замера записан по часам локации (``locations[].timezone``), и UTC
        показал бы не то число, что стоит в конфиге. Пояса нет в базе — остаётся UTC,
        как и в остальных строках отчёта (NFR-5).
        """
        return f"{moment_text(self.moment, tz_name)} — {self.values_text}"


@dataclass(frozen=True)
class DroppedLocation:
    """Локация, по которой прогон не состоялся: строки в отчёте нет, а причина есть (FR-32, FR-35).

    Сбой одной локации не срывает прогон (FR-32): она остаётся без строки и без
    карточки. Без явного упоминания читатель отчёта не отличил бы «этого водоёма нет
    в конфиге» от «водоём был, но данных по нему не нашлось», — а разница для
    решения о выходе на лёд принципиальная. Поэтому причина называется теми же
    словами, что сбой в консоли (:meth:`RunOutcome.failures_text`), и рядом
    остаётся идентификатор локации: сверять строку не с чем — карточки у неё нет.
    """

    location_id: str
    """Идентификатор локации из конфига (``locations[].id``)."""

    name: str
    """Название водоёма — так, как оно стояло бы в строке отчёта."""

    message: str
    """Причина сбоя: ошибка источника или остановка прогона (FR-34, FR-35)."""

    @property
    def text(self) -> str:
        """Строка отчёта: ``Сенеж (senezh) — источник не отдал наблюдений``."""
        return f"{self.name} ({self.location_id}) — {self.message}"


@dataclass(frozen=True)
class LocationReport:
    """Всё, что отчёт знает о локации: результат ранжирования, паспорт и сутки.

    ``entry`` приходит из :mod:`icewizard.ranking` (FR-27), ``meta`` — из конфига
    (FR-32, FR-37), а ``daily`` и качество ряда считает
    :func:`build_location_report` по тому же ряду, что видела модель.
    """

    entry: RankingEntry
    meta: LocationMeta
    thresholds: RankingThresholds = field(default_factory=RankingThresholds)
    """Пороги самой локации (``locations[].thresholds`` — ICE-34).

    Не то же, что пороги прогона в шапке отчёта: локация может быть строже или
    мягче общей настройки, и график обязан подписать те пороги, по которым она
    получила свой статус (FR-39).
    """

    wind_blow_threshold_ms: float | None = None
    """Порог сноса снега ветром, м/с (``snow.wind_blow_threshold_ms``, 1.8.E п.10, ICE-135).

    Скорость, с которой ветер начинает уносить снег: на дорожке ветра по ней стоит
    линия порога, и по ней же читают, в какие сутки снос возможен (ICE-134). ``None``
    — снос в прогоне не считается (``snow.enabled``/``snow.wind_blow``): линия порога
    тогда обещала бы правило, которого прогон не применяет (P7). В ``md``/``csv``/
    ``json`` его нет, как и суточных границ коридора пресетов (``corridor_daily``):
    порог нужен только картинке.
    """

    daily: tuple[DailyBreakdown, ...] = ()
    hours: int = 0
    """Сколько часов в часовом ряду прогона (FR-10)."""

    coverage: float = 0.0
    gap_hours: int = 0
    """Часов интервала, которых нет в ряду вовсе; вместе с ``no_temp_hours`` даёт все
    часы, которых не хватило расчёту (FR-10, P7)."""

    no_temp_hours: int = 0
    seams: tuple[datetime, ...] = ()
    first_utc: datetime | None = None
    last_utc: datetime | None = None
    forecast_from: datetime | None = None
    corridor: ModelCorridor | None = None
    """Коридор эмпирических методов в целевом моменте (ICE-50); ``None`` — считать не из чего."""

    corridor_daily: tuple[DailyCorridor, ...] = ()
    """Коридор пресетов по суткам окна — полоса на графике (ICE-73, FR-40).

    В ``md``/``csv``/``json`` его нет: FR-40 задаёт коридор в целевом моменте, а
    суточные границы нужны только картинке, чтобы полоса росла во времени.
    """

    measurements: tuple[MeasurementRecord, ...] = ()
    """Полевые замеры локации по времени — как хроника (1.6, 1.10).

    Называет их конвейер: он один знает, какие из замеров встали в ряд, а какие
    остались вне часов расчёта. В ``md``/``json`` они выгружаются все, чтобы по
    отчёту было видно, чем ряд подтверждён, а не только то, что сказал последний
    замер (P7).
    """

    report_start: datetime | None = None
    """Момент начала окна отчёта, UTC — вместе с горизонтом архива (ICE-77, ICE-94).

    Ось суток картинки идёт по всему окну отчёта, а не по суткам, где нашлись
    данные: у локации без часов в начале окна сутки остаются пустыми клетками, и
    картинка не сдвигается вместе с данными. ``None`` — окно не названо, и ось
    строится по одним суткам разбивки (вызов отчёта без конвейера).
    """

    report_end: datetime | None = None
    """Момент конца окна отчёта, UTC — полночь суток после последнего (исключительно)."""

    def axis_days(self) -> tuple[date, ...]:
        """Сутки пояса локации, по которым строится ось картинки (ICE-90, ICE-94).

        Ось — всё окно отчёта: сутки считаются календарными в поясе локации
        (:attr:`LocationMeta.timezone`), как и сутки разбивки (FR-32). День без
        данных остаётся на оси пустым столбцом: по нему ничего не посчитано, и
        величин у него нет (P7), но и сдвигать ось нельзя — иначе картинки
        локаций одного окна перестали бы совпадать по горизонтали (ICE-94).
        Сутки разбивки в ось входят всегда: окно отчёта — то, что просил
        конвейер, а разбивка — то, что нашлось, и терять найденное нельзя.
        Окно не названо (отчёт собран не конвейером) — ось идёт непрерывным
        календарным рядом от первых суток разбивки до последних: сутки,
        выпавшие из ряда, остаются на оси пустыми, иначе время сжималось бы,
        а разрыв исчезал (P7).
        """
        days = {row.day for row in self.daily}
        if self.report_start is None or self.report_end is None:
            if not days:
                return ()
            return _days_between(min(days), max(days))
        zone = local_zone(self.meta.timezone)
        start = self.report_start.astimezone(zone).date()
        end = self.report_end.astimezone(zone).date()
        days.update(_days_between(start, end))
        return tuple(sorted(days))

    @property
    def measurements_text(self) -> str:
        """Замеры одной строкой: ``2026-11-24 21:00 MSK — … ; …`` (1.10); пусто — замеров нет."""
        return "; ".join(item.text(self.meta.timezone) for item in self.measurements)

    @property
    def location_id(self) -> str:
        """Идентификатор локации из конфига."""
        return self.meta.location_id

    @property
    def name(self) -> str:
        """Название водоёма для отчёта."""
        return self.meta.name

    @property
    def rank_text(self) -> str:
        """Место в рейтинге; у исключённой локации места нет — прочерк."""
        return DASH if self.entry.rank is None else str(self.entry.rank)

    @property
    def target_text(self) -> str:
        """Целевой момент локации: UTC и местное время точки (FR-32)."""
        if self.entry.target_time is None:
            return f"целевого момента нет ({DASH})"
        return moment_pair(self.entry.target_time, self.meta.timezone)

    @property
    def data_text(self) -> str:
        """Качество ряда: часы, покрытие, пропуски, часы без температуры."""
        parts = [f"{self.hours} ч", f"покрытие {self.coverage:.0%}"]
        if self.gap_hours:
            parts.append(f"пропусков {self.gap_hours}")
        if self.no_temp_hours:
            parts.append(f"без температуры {self.no_temp_hours} ч")
        return ", ".join(parts)

    @property
    def seam_text(self) -> str:
        """Часы стыка архива и прогноза (FR-10); пусто — стыка не было."""
        if not self.seams:
            return ""
        moments = ", ".join(moment_pair(moment, self.meta.timezone) for moment in self.seams)
        return f"стык архива и прогноза: {moments}"

    @property
    def corridor_text(self) -> str:
        """Коридор эмпирических методов строкой для ``md`` (ICE-50); пусто — коридора нет."""
        if self.corridor is None:
            return ""
        return f"{self.corridor.range_text} ({self.corridor.models_text})"


@dataclass(frozen=True)
class Report:
    """Отчёт целиком (FR-32): параметры прогона и строки в порядке отчёта 1.10."""

    generated_at: datetime
    """Момент расчёта, UTC; инъектируется, а не берётся из «сейчас» (NFR-8)."""

    model: str
    step_seconds: float
    thresholds: RankingThresholds
    locations: tuple[LocationReport, ...]
    """Строки в порядке отчёта: рейтинг по FR-26, затем строки без данных (1.10)."""

    model_params: Mapping[str, float] = field(default_factory=dict)
    """Параметры модели из конфига — отчёт обязан их назвать (FR-32)."""

    dropped: tuple[DroppedLocation, ...] = ()
    """Локации, по которым прогон не состоялся, в порядке конфигурации (FR-32, FR-35).

    Пусто — прогон полный: посчитаны все локации, о которых просил конфиг.
    """

    def __post_init__(self) -> None:
        _check_order(self.locations)
        _check_dropped(self.locations, self.dropped)

    @property
    def ranked(self) -> tuple[LocationReport, ...]:
        """Локации рейтинга, по возрастанию места."""
        return tuple(item for item in self.locations if item.entry.rank is not None)

    @property
    def excluded(self) -> tuple[LocationReport, ...]:
        """Локации без места — считать нечего (FR-25), в порядке конфигурации."""
        return tuple(item for item in self.locations if item.entry.rank is None)

    @property
    def best(self) -> LocationReport | None:
        """Первое место рейтинга; ``None`` — в рейтинге никого не осталось."""
        ranked = self.ranked
        return ranked[0] if ranked else None

    @property
    def warning_lines(self) -> tuple[str, ...]:
        """Строки «имя: текст» по пометкам о пригодности (FR-25, FR-39).

        Сводным списком их печатает консоль (1.10, ICE-117): в ``md``/``pdf`` та
        же пометка стоит пунктом карточки своего водоёма.
        """
        return tuple(
            f"{item.name}: {note.text}" for item in self.locations for note in item.entry.warnings
        )

    @property
    def no_data_lines(self) -> tuple[str, ...]:
        """Строки «имя — причина» по локациям без данных — раздел «НЕТ ДАННЫХ» (FR-25, 1.10)."""
        return tuple(
            f"{item.name} — {note.text}" for item in self.excluded for note in item.entry.exclusions
        )

    @property
    def dropped_lines(self) -> tuple[str, ...]:
        """Строки «имя (id) — причина» по локациям без данных — в порядке конфигурации (FR-35)."""
        return tuple(item.text for item in self.dropped)

    @property
    def measurement_lines(self) -> tuple[str, ...]:
        """Строки «имя: замеры» — все замеры локаций в порядке отчёта (1.6, 1.10).

        Хроника замеров нужна каждому каналу: по ней видно, чем ряд подтверждён
        и чего в нём не хватает (P7), а не только то, что сказал последний замер.
        Локацию называет сама строка — замеров без водоёма не бывает, а иначе
        читателю списка пришлось бы сверять строку с таблицей по порядку.
        """
        return tuple(
            f"{item.name}: {item.measurements_text}"
            for item in self.locations
            if item.measurements
        )

    @property
    def step_hours(self) -> float:
        """Шаг расчёта в часах (FR-32: «шаг: 1 ч»)."""
        return self.step_seconds / SECONDS_PER_HOUR

    @property
    def source_summary(self) -> tuple[str, ...]:
        """Сводка источников прогона (FR-37, ICE-91): одна строка на источник.

        Собирает её :func:`sources_summary` — тем же правилом живёт подвал таблицы мест,
        но по локациям своей группы (ICE-119): у отчуждённой картинки свои источники.
        """
        return sources_summary(self.locations)

    def common_timezone(self) -> str | None:
        """Пояс, общий для всех локаций (FR-32); ``None`` — пояса разные."""
        return _common(item.meta.timezone for item in self.locations)

    def window_text(self) -> str | None:
        """Целевое окно, общее для всех локаций (FR-23); ``None`` — окна разные.

        Окно — от начала прогноза (или первого часа ряда) до последнего часа:
        именно по нему считаются ATDD, морозные часы и отсечка снега (ICE-42).
        """
        firsts = {item.forecast_from or item.first_utc for item in self.locations}
        lasts = {item.last_utc for item in self.locations}
        if len(firsts) != 1 or len(lasts) != 1:
            return None
        start, end = firsts.pop(), lasts.pop()
        if start is None or end is None:
            return None
        days = (end.date() - start.date()).days + 1
        return f"{moment_pair(start)} … {moment_pair(end)} ({days} сут)"


def sources_summary(locations: Iterable[LocationReport]) -> tuple[str, ...]:
    """Сводка источников по локациям: одна строка на источник (FR-37, ICE-91).

    Строка — «имя источника — лицензия и условия» со скобкой точек данных: точку
    выбирает локация (:attr:`LocationMeta.point`, FR-03), и она идёт списком в конце, а
    не встаёт в саму подпись источника, — иначе имя и лицензию отчёт повторял бы столько
    раз, сколько водоёмов в прогоне. Порядок — порядок локаций (устойчиво, NFR-8): у
    отчёта это порядок отчёта, а у таблицы мест — порядок её группы (ICE-119).

    Источник без короткой подписи (сторонний провайдер знает только полную атрибуцию)
    попадает сюда полной: о своём источнике молчит только тот, у кого его нет (FR-37).
    Зовёт функцию не только отчёт, но и таблица мест — каждая со своими локациями
    (ICE-119): картинку отчуждают отдельно, и чужие источники в её подвале читались бы
    как её собственные.
    """
    grouped: dict[str, list[str]] = {}
    for item in locations:
        meta = item.meta
        text = meta.source_summary or _source_text(meta)
        if not text:
            continue
        points = grouped.setdefault(text, [])
        if meta.point and meta.point not in points:
            points.append(meta.point)
    return tuple(
        f"{text} (точки данных: {'; '.join(points)})" if points else text
        for text, points in grouped.items()
    )


# --- Форматирование величин (P1: внутри СИ, см — только в строке) --------------


def cm_value(value_m: float) -> str:
    """Толщина в сантиметрах без единицы — для ячеек таблицы."""
    return f"{m_to_cm(value_m):.1f}"


def cm_text(value_m: float) -> str:
    """Толщина в сантиметрах с единицей — «8.4 см» (человекочитаемые форматы)."""
    return f"{cm_value(value_m)} см"


def number_text(value: float) -> str:
    """Число для машинных форматов: шесть значащих цифр, без хвостовых нулей.

    Шесть цифр хватает и миллиметрам (``0.084``), и градусо-суткам; формат один
    для ``csv`` и ``json``, поэтому выгрузки сравнимы между собой.
    """
    return f"{value:.6g}"


def named_slush_depth_m(snow_depth_m: float, slush_depth_m: float) -> float:
    """Толщина пропитанного низа, которую слова называют отдельным числом, м (ICE-131, ICE-132).

    ``0.0`` — слова называют слой целиком. Отдельным числом низ называется тогда,
    когда он виден в точности отчёта (:func:`cm_value` — десятые сантиметра) и
    отличается в ней от толщины слоя: «снежура 3.0 см, всего снега 8.0 см» читается,
    а «снежура 0.1 см, всего снега 8.0 см» у низа, пропитанного на волосок, читалось
    бы как ошибка — по числу выходило бы, что мокрого в слое нет, хотя заливка на
    дорожке есть (P1, P7). Пропитанное на доли миллиметра приходит и из расчёта:
    затопление впритык (``flood_depth_m``, 1.8.E п.9) поднимает воду над льдом на
    доли миллиметра. Печатается нулём и низ, равный в этой точности толщине слоя:
    отдельное число о нём сказало бы «весь снег мокрый» дважды.
    """
    soaked_cm = cm_value(slush_depth_m)
    if slush_depth_m <= 0.0 or soaked_cm in (cm_value(0.0), cm_value(snow_depth_m)):
        return 0.0
    return slush_depth_m


def snow_layer_text(
    snow_depth_m: float,
    *,
    slush: bool = False,
    slush_depth_m: float = 0.0,
) -> str:
    """Слова о слое наблюдения: «снег 8.0 см», «снежура 8.0 см» или оба числа (ICE-132).

    Слой назван тем, чем его заводит расчёт (P2): сухой снег — снегом, пропитанный
    водой — снежурой (1.8.E п.9). Одной толщины для этого мало: снежура бывает и
    названной целиком, и только низом (``slush_depth_m``, ICE-132), и по одному
    числу не прочитать, весь слой мокрый или его низ. Поэтому толщина низа попадает
    в слова только тогда, когда её видно числом: «снежура 3.0 см, всего снега
    8.0 см» — тогда как у пропитанного целиком слоя лишнее «всего» повторяло бы саму
    снежуру. Слово «всего» и стоит там, чтобы читатель не принял мокрые три
    сантиметра за весь снег. Какая именно толщина низа стоит числом, решает
    :func:`named_slush_depth_m`: низ, который в точности отчёта печатается нулём, о
    себе молчит, и слова называют слой.

    Функция одна на все каналы, которые называют замер: строку старта расчёта
    (``pipeline._measurement_note``), список замеров отчёта
    (:meth:`MeasurementRecord.values_text`) и подпись графика (``report.chart``):
    разойтись в словах об одном и том же замере они не могут (P2).
    """
    wet = snow_depth_m > 0.0 and (slush or slush_depth_m > 0.0)
    if not wet:
        return f"снег {cm_text(snow_depth_m)}"
    named = named_slush_depth_m(snow_depth_m, slush_depth_m)
    if named > 0.0:
        return f"снежура {cm_text(named)}, всего снега {cm_text(snow_depth_m)}"
    return f"снежура {cm_text(snow_depth_m)}"


def thresholds_line(thresholds: RankingThresholds) -> str:
    """Строка порогов для шапки (FR-39): по ней читатель понимает статусы."""
    return (
        f"катание ≥ {cm_value(thresholds.min_ice_m)} см, "
        f"комфорт ≥ {cm_value(thresholds.comfortable_ice_m)} см, "
        f"отсечка снега > {cm_value(thresholds.snow_max_m)} см"
    )


def as_local(moment: datetime, tz_name: str | None) -> tuple[datetime, str] | None:
    """Местное время точки и подпись пояса (FR-32).``None`` — пояса нет в базе.

    Базы зон IANA в Windows может не быть (``tzdata``), поэтому отсутствие зоны —
    не ошибка отчёта: он покажет UTC и не соврёт про местное время (NFR-5).
    """
    if not tz_name:
        return None
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    local = moment.astimezone(zone)
    label = local.tzname() or tz_name
    return local, label


def moment_pair(moment: datetime, tz_name: str | None = None) -> str:
    """Момент «UTC и локальное время точки» (FR-32): ``06:00 UTC (09:00 MSK)``.

    Когда пояс — UTC или его нет в базе, остаётся одно значение в UTC: дублировать
    одно и то же время в отчёте незачем.
    """
    base = f"{moment:%Y-%m-%d %H:%M} UTC"
    local = as_local(moment, tz_name)
    if local is None or local[1] == "UTC":
        return base
    return f"{base} ({local[0]:%Y-%m-%d %H:%M} {local[1]})"


def moment_text(moment: datetime, tz_name: str | None = None) -> str:
    """Момент в местном времени точки (FR-32): ``2026-11-24 21:00 MSK``.

    Местное время здесь главное, а UTC — нет: час полевого замера записан по
    часам локации (``locations[].timezone``, 1.6), и UTC показал бы не то число,
    что стоит в конфиге. Пояса нет в базе — остаётся UTC, как и у
    :func:`moment_pair`: время не выдумывается (NFR-5, P7).
    """
    local = as_local(moment, tz_name)
    if local is None:
        return f"{moment:%Y-%m-%d %H:%M} UTC"
    return f"{local[0]:%Y-%m-%d %H:%M} {local[1]}"


def iso_moment(moment: datetime) -> str:
    """Момент машинного формата: ISO-8601 в UTC (``csv``/``json``, FR-30)."""
    return moment.astimezone(timezone.utc).isoformat()


def day_columns(
    days: Sequence[date], target: date | None, *, max_columns: int = MAX_DAY_COLUMNS
) -> tuple[int, ...]:
    """Индексы суток для столбцов таблицы (FR-27: «толщина по суткам прогноза»).

    Суток в окне бывает много (прогон ``history`` — месяцы), поэтому набор
    ограничен: берутся первые и последние сутки с равномерным шагом, а целевые
    сутки (FR-24) — всегда. Набор и порядок детерминированы (NFR-8).
    """
    total = len(days)
    if total <= max_columns or max_columns < 3:
        return tuple(range(total))
    slots = max_columns - 2
    picked = {round(index * (total - 1) / slots) for index in range(slots + 1)}
    picked.add(days.index(target) if target is not None and target in days else total - 1)
    return tuple(sorted(picked))


# --- Сборка -------------------------------------------------------------------


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    """Уникальные непустые строки в порядке появления (атрибуция FR-37)."""
    seen: dict[str, None] = {}
    for value in values:
        if value:
            seen.setdefault(value, None)
    return tuple(seen)


def _source_text(meta: LocationMeta) -> str:
    """Источник без короткой подписи: его полная атрибуция (FR-37, ICE-91).

    Совпадающие строки схлопываются: у координатного источника архив и прогноз
    описываются одной атрибуцией, и повторять её в сводке дважды незачем.
    """
    return "; ".join(_unique((meta.archive_attribution, meta.forecast_attribution)))


def _common(values: Iterable[_T]) -> _T | None:
    """Единственное значение набора; ``None`` — значения разные или набора нет."""
    items = tuple(values)
    if not items:
        return None
    first = items[0]
    return first if all(item == first for item in items) else None


def _check_order(locations: Sequence[LocationReport]) -> None:
    """Проверить порядок отчёта: рейтинг с 1 по N, затем исключённые (1.10).

    Порядок задаёт :func:`build_report` по :class:`~icewizard.ranking.Ranking`;
    проверка ловит ошибку сборки на месте, а не в вёрстке (fail fast).
    """
    ranks = [item.entry.rank for item in locations if item.entry.rank is not None]
    if ranks != list(range(1, len(ranks) + 1)):
        raise ReportError(f"места в отчёте должны идти подряд с 1, получено {ranks}")
    ranked = [item.entry.rank is not None for item in locations]
    if ranked != sorted(ranked, reverse=True):
        raise ReportError("исключённые локации обязаны идти после рейтинга (1.10)")


def _check_dropped(locations: Sequence[LocationReport], dropped: Sequence[DroppedLocation]) -> None:
    """Проверить, что выпавшие локации не стоят ещё и строкой отчёта (FR-32, P7).

    Локация либо посчитана, либо нет — середины нет. Двойная запись означала бы
    отчёт, который сам себе противоречит: строка с толщиной и рядом «данных нет».
    Собирает отчёт конвейер (:func:`~icewizard.pipeline.run_pipeline`), но проверка
    живёт здесь: ошибку сборки надо ловить на сборке, а не в вёрстке (fail fast).
    """
    if not dropped:
        return
    rows = {item.location_id for item in locations}
    both = [item.location_id for item in dropped if item.location_id in rows]
    if both:
        raise ReportError("локации есть и в отчёте, и среди выпавших: " + ", ".join(both))


def _days_between(start: date, end: date) -> tuple[date, ...]:
    """Сутки от ``start`` до ``end`` включительно: ось картинки идёт календарём (1.10)."""
    if end < start:
        return ()
    return tuple(start + timedelta(days=offset) for offset in range((end - start).days + 1))


def _computed_day(series: HourlySeries, indexes: Sequence[int]) -> bool:
    """Состоялся ли в сутках расчёт: нужен хоть один час с температурой (ICE-90, P7).

    Без температуры шаг модели пропущен (``StatePoint.gap``), и лёд со снегом к
    концу суток остаются теми же, что были к концу прошлых: величина суток —
    перенесённая, а не посчитанная. Дорожки графика берут сутки из разбивки, а
    дорожки погоды в таких сутках пусты, поэтому сутки без расчёта — не сутки
    отчёта: их нет ни в таблице, ни в выгрузках, ни на оси картинки, а часы
    пропуска названы строкой «Данные» (``no_temp_hours``). Сутки, где хоть один
    час с температурой есть, остаются — часы без неё внутри них остаются
    пропуском, а не нулём.
    """
    return any(series.points[index].has_temp for index in indexes)


def _daily_breakdown(
    series: HourlySeries,
    states: StateSeries,
    timezone: str,
) -> tuple[DailyBreakdown, ...]:
    """Собрать сутки отчёта по ряду и состояниям (FR-27, FR-32).

    Сутки — календарные в поясе локации и покрывают всё окно ряда (архив и
    прогноз): так сутки ``md``/``csv``/``json``, столбцы ``+N`` ранжирования и
    график считаются по одной шкале, а картинка получает общую ось дат со стыком.
    Суток без единого часа с температурой в разбивке нет (ICE-90): шаг модели по
    таким часам пропущен, и величины суток были бы перенесёнными — а дорожки
    расчёта (лёд, снег, полоса коридора) тянулись бы на сутки дальше дорожек
    погоды. Температура, ветер и облачность суток считаются по часам, что есть в
    ряду: пропуски не подменяются нулём (P7), а ``hours < 24`` показывает, что
    сутки неполные. Толщина и снег берутся на **полдень** суток — тот же час, к
    которому владелец выезжает на лёд (``DAILY_NOON_HOUR``): поздний вечер
    воспринимается как следующие сутки, поэтому величину суток несёт полдень, как в
    ``h_ice_daily_m``, — и вместе с толщиной слоя берётся признак
    снежуры (1.8.E п.9): пропитан ли слой водой на тот же час (``slush``). Вместе с
    признаком берётся и толщина пропитанного низа (``h_slush_m``): низ пропитан либо
    на весь слой, либо на названную наблюдением часть (``slush_depth_m``, ICE-132), и
    по одному признаку этого не видно. Снос ветром берётся суммой часов (1.8.E п.10):
    у каждого часа унесённая масса уже переведена в высоту плотностью слоя того же часа
    (``StatePoint.h_snow_blown_m``), и складывается она как осадки — «сколько слоя
    ветер снял за сутки». Толщины у унесённого снега в слое нет, поэтому высота часа
    берётся готовой, а не пересчитывается от конца суток: к нему от слоя могло не
    остаться ничего. Осадки
    суток — сумма и свёртка видов часов
    (:func:`combine_precip_types`): дождь рядом со снегом дают смешанные осадки
    (ICE-87), а сутки без измеренных осадков остаются ``None``, не нулём (P7).
    """
    by_day = hours_by_day(series.points, timezone=timezone)
    rows: list[DailyBreakdown] = []
    previous: float | None = None
    for day in sorted(by_day):
        indexes = by_day[day]
        if not _computed_day(series, indexes):
            # Суток без расчёта в разбивке нет: состояние на пропущенных часах не
            # меняется, поэтому прирост следующих суток остаётся приростом за сутки.
            continue
        hour = daily_representative_index(series.points, indexes, timezone=timezone)
        h_ice_m = states.points[hour].h_ice_m
        temps = _values(series.points[index].temp_c for index in indexes)
        winds = _values(series.points[index].wind_ms for index in indexes)
        clouds = _values(series.points[index].cloud_fraction for index in indexes)
        precips = _values(series.points[index].precip_kg_m2 for index in indexes)
        kinds: list[PrecipType] = []
        for index in indexes:
            kind = series.points[index].precip_type
            if kind is not None:
                kinds.append(kind)
        # Ветер за сутки: сумма часов, а не величина на конец суток (1.8.E п.10) —
        # снесённого снега в слое уже нет, и «сколько его сняли» складывается, как
        # осадки. Высота каждого часа считается по плотности слоя того же часа.
        blown_m = sum(states.points[index].h_snow_blown_m for index in indexes)
        rows.append(
            DailyBreakdown(
                day=day,
                h_ice_m=h_ice_m,
                dh_m=None if previous is None else h_ice_m - previous,
                m_snow_kg_m2=states.points[hour].m_snow_kg_m2,
                h_snow_m=states.points[hour].h_snow_m,
                slush=states.points[hour].slush,
                h_slush_m=states.points[hour].h_slush_m,
                h_snow_blown_m=blown_m,
                temp_min_c=min(temps) if temps else None,
                temp_avg_c=sum(temps) / len(temps) if temps else None,
                temp_max_c=max(temps) if temps else None,
                wind_ms=sum(winds) / len(winds) if winds else None,
                cloud_fraction=sum(clouds) / len(clouds) if clouds else None,
                precip_kg_m2=sum(precips) if precips else None,
                precip_type=combine_precip_types(kinds) if kinds else None,
                atdd_c_day=k_s_to_c_day(atdd_k_s(temps, SECONDS_PER_HOUR)),
                hours=len(indexes),
            )
        )
        previous = h_ice_m
    return tuple(rows)


def _values(values: Iterable[float | None]) -> list[float]:
    """Числа из ряда величин без пропусков: ``None`` — не измерение и не ноль (P7)."""
    return [float(value) for value in values if value is not None]


def _daily_corridor(
    series: HourlySeries,
    timezone: str,
    preset_states: Mapping[str, StateSeries] | None,
) -> tuple[DailyCorridor, ...]:
    """Границы коридора пресетов на конец каждых суток окна (ICE-73, FR-40).

    Полоса на графике обязана считаться по тем же рядам, что коридор отчёта:
    ряды пресетов приходят из конвейера и совпадают с рядом прогона по индексам,
    иначе разброс показывал бы разницу входов, а не моделей. Пресет без ряда
    пропускается: пусть лучше полоса будет по двум методам, чем по выдуманным
    числам (P7). Нет рядов вовсе — нет и полосы. Сутки полосы — те же, что у
    разбивки отчёта: суток без единого часа расчёта в ней нет (ICE-90), поэтому
    полоса кончается там же, где дорожки погоды, а не тянется на сутки дальше.
    """
    if not preset_states:
        return ()
    for name, preset in preset_states.items():
        if preset.steps != len(series.points):
            raise ReportError(
                f"ряд пресета {name} — {preset.steps} шагов, у прогона {len(series.points)}: "
                "коридор обязан считаться по тому же ряду"
            )
    by_day = hours_by_day(series.points, timezone=timezone)
    rows: list[DailyCorridor] = []
    for day in sorted(by_day):
        indexes = by_day[day]
        if not _computed_day(series, indexes):
            continue  # суток без расчёта нет и у полосы: она идёт по суткам отчёта
        hour = daily_representative_index(series.points, indexes, timezone=timezone)
        values = [preset.points[hour].h_ice_m for preset in preset_states.values()]
        rows.append(DailyCorridor(day=day, low_m=min(values), high_m=max(values)))
    return tuple(rows)



def build_location_report(
    meta: LocationMeta,
    *,
    series: HourlySeries,
    states: StateSeries,
    entry: RankingEntry,
    thresholds: RankingThresholds | None = None,
    wind_blow_threshold_ms: float | None = None,
    forecast_from: datetime | None = None,
    corridor_states: Mapping[str, StateSeries] | None = None,
    measurements: Sequence[MeasurementRecord] = (),
    report_start: datetime | None = None,
    report_end: datetime | None = None,
) -> LocationReport:
    """Собрать строку отчёта по локации (FR-27, FR-32, FR-37).

    ``series`` и ``states`` — тот же отрезок времени, что ушёл в ранжирование:
    индексы часов и точек обязаны совпадать, иначе отчёт показал бы чужие числа.
    ``thresholds`` — пороги самой локации (1.6, ICE-34): по умолчанию глобальные.
    ``wind_blow_threshold_ms`` — порог сноса снега ветром (1.8.E п.10, ICE-135): его
    ставит конвейер по настройке локации, и по нему вёрстка рисует линию порога на
    дорожке ветра; ``None`` — снос в прогоне выключен, и порога на картинке нет.
    ``corridor_states`` — ряды пресетов по тому же отрезку (ICE-50): коридор
    берётся из них, а не считается здесь, потому что модели считает конвейер.
    ``measurements`` — полевые замеры локации (1.6, 1.10): их ставил в ряд
    конвейер, и он же знает, какие из них в ряд вошли. ``report_start``/
    ``report_end`` — окно отчёта (ICE-77): по нему строится ось суток картинки,
    и у всех локаций одного окна она получается одной длины (ICE-94).
    """
    if len(series.points) != states.steps:
        raise ReportError(
            f"{meta.location_id}: в ряду данных {len(series.points)} ч, "
            f"в ряду состояний {states.steps} — ряды обязаны совпадать по индексам"
        )
    daily = _daily_breakdown(series, states, meta.timezone)
    _check_daily_scale(meta, entry, daily)
    _check_report_window(meta, daily, report_start, report_end)
    return LocationReport(
        entry=entry,
        meta=meta,
        thresholds=thresholds if thresholds is not None else RankingThresholds(),
        wind_blow_threshold_ms=wind_blow_threshold_ms,
        daily=daily,
        hours=series.hours,
        coverage=series.coverage,
        gap_hours=series.missing_hours,
        no_temp_hours=series.no_temp_hours,
        seams=tuple(sorted(series.seams)),
        first_utc=series.first_utc,
        last_utc=series.last_utc,
        forecast_from=forecast_from,
        corridor=_corridor(meta, states, entry, corridor_states),
        corridor_daily=_daily_corridor(series, meta.timezone, corridor_states),
        measurements=tuple(measurements),
        report_start=report_start,
        report_end=report_end,
    )


def _check_report_window(
    meta: LocationMeta,
    daily: Sequence[DailyBreakdown],
    report_start: datetime | None,
    report_end: datetime | None,
) -> None:
    """Сверить сутки разбивки с окном отчёта (ICE-94): ось картинки их покрывает.

    Ось суток картинки идёт по окну отчёта, и одинаковой длины она получается
    только тогда, когда сутки разбивки в окно укладываются. Разойдись они —
    у локации объявились бы сутки за окном, и её картинка стала бы шире остальных,
    а сравнить водоёмы по горизонтали не вышло бы вовсе. Это ошибка сборки, а не
    повод молча обрезать найденные сутки (P7).
    """
    if report_start is None or report_end is None:
        return
    zone = local_zone(meta.timezone)
    first = report_start.astimezone(zone).date()
    last = report_end.astimezone(zone).date()
    outside = [row.day for row in daily if not first <= row.day <= last]
    if outside:
        days = ", ".join(day.isoformat() for day in outside)
        raise ReportError(
            f"{meta.location_id}: сутки {days} вне окна отчёта "
            f"{first.isoformat()}…{(last - timedelta(days=1)).isoformat()}: ось картинки "
            "обязана покрывать разбивку (ICE-94)"
        )


def _check_daily_scale(
    meta: LocationMeta, entry: RankingEntry, daily: Sequence[DailyBreakdown]
) -> None:
    """Сверить сутки отчёта с сутками ранжирования (FR-27): шкала суток одна.

    Ранжирование считает толщину по суткам в поясе локации и отдаёт её столбцами
    таблицы; отчёт строит те же сутки по ряду. Разойдись они — столбцы ``+N`` и
    разбивка показывали бы разные дни, и заметить это можно было бы только
    глазами. Расхождение — ошибка сборки, а не повод напечатать что придётся (P7).
    """
    for day, value in entry.h_ice_daily_m:
        row = next((item for item in daily if item.day == day), None)
        if row is None:
            raise ReportError(
                f"{meta.location_id}: суток {day.isoformat()} нет в разбивке отчёта, "
                "а ранжирование их посчитало"
            )
        if row.h_ice_m != value:
            raise ReportError(
                f"{meta.location_id}: толщина на полдень суток {day.isoformat()} — "
                f"{row.h_ice_m!r} в отчёте и {value!r} в ранжировании: "
                "шкала суток разошлась"
            )


def _corridor(
    meta: LocationMeta,
    states: StateSeries,
    entry: RankingEntry,
    preset_states: Mapping[str, StateSeries] | None,
) -> ModelCorridor | None:
    """Взять толщину пресетов в целевом моменте — коридор неопределённости (ICE-50).

    Ряды пресетов обязаны совпадать с рядом прогона по индексам: иначе коридор
    показал бы толщину другого часа, и разброс читался бы как физика. Целевого
    момента нет (нет данных или льда) — коридора тоже нет: сравнивать нечего (P7).
    Пресет без ряда пропускается, но пусть лучше пропуск виден в подписи, чем
    подставленное число: значение берётся только из посчитанного ряда.
    """
    if not preset_states or entry.target_time is None:
        return None
    index = entry.target_index
    if not 0 <= index < states.steps:
        raise ReportError(
            f"{meta.location_id}: целевой час {index} вне ряда ({states.steps} шагов)"
        )
    values: list[tuple[str, float]] = []
    for name in PRESET_MODELS:
        preset = preset_states.get(name)
        if preset is None:
            continue
        if preset.steps != states.steps:
            raise ReportError(
                f"{meta.location_id}: ряд пресета {name} — {preset.steps} шагов, "
                f"у прогона {states.steps}: коридор обязан считаться по тому же ряду"
            )
        values.append((name, preset.points[index].h_ice_m))
    return ModelCorridor(values=tuple(values)) if values else None


def build_report(
    *,
    generated_at: datetime,
    model: str,
    step_seconds: float,
    ranking: Ranking,
    thresholds: RankingThresholds,
    details: Mapping[str, LocationReport],
    model_params: Mapping[str, float] | None = None,
    dropped: Sequence[DroppedLocation] = (),
) -> Report:
    """Собрать отчёт: порядок строк берётся из ранжирования (FR-26, 1.10).

    ``details`` — подробности по локациям, ключ — ``location_id``. Локации без
    подробностей — ошибка сборки: молча выбросить строку из отчёта нельзя, а
    показать её без паспорта и атрибуции — значит нарушить FR-32 и FR-37.
    ``dropped`` — локации, по которым прогон не состоялся: строки в отчёте нет,
    но отчёт обязан назвать её и причину (FR-32, FR-35), потому что иначе пропажа
    водоёма читается как «его и не было».
    """
    if generated_at.tzinfo is None:
        raise ReportError("момент расчёта обязан быть с временной зоной (NFR-8)")
    missing = [entry.location_id for entry in ranking.entries if entry.location_id not in details]
    if missing:
        raise ReportError(f"нет данных отчёта по локациям: {', '.join(missing)}")
    return Report(
        generated_at=generated_at.astimezone(timezone.utc),
        model=model,
        step_seconds=step_seconds,
        thresholds=thresholds,
        locations=tuple(details[entry.location_id] for entry in ranking.entries),
        model_params=dict(model_params or {}),
        dropped=tuple(dropped),
    )
