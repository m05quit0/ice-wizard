"""Ранжирование водоёмов по толщине льда и пометки о пригодности (1.4.E, FR-24…FR-27).

Модуль — шаг конвейера 1.8.F перед отчётом: он не ходит в сеть и не читает файлы
(P2), а принимает уже посчитанные ряды (часовые данные и состояния льда) вместе с
параметрами разделов ``data`` и ``snow``. Порядок работы задан FR-24…FR-26:

1. **Целевой момент** (FR-24): **полдень** ближайших суток по часам локации
   (:data:`TARGET_NOON_HOUR`) — время, к которому владелец выезжает на лёд. Сутки
   цели отсчитываются от момента прогона (:attr:`RankingInput.now`): отчёт,
   собранный ночью (до :data:`TARGET_NIGHT_HOURS` часов), целится в сегодняшний
   полдень — поехать ещё успевают сегодня, — а собранный днём и вечером в
   завтрашний. Отсчёт идёт от момента прогона, а не от начала прогноза: стык
   архива и прогноза бывает раньше (ряд собран из нескольких источников), и цель,
   отсчитанная от стыка, попадала бы в сутки, которых прогноз не касается. Толщина
   берётся в найденный час.
2. **Пометки о пригодности** (FR-25, FR-39): лёд ниже порога, ``no_ice`` (льда
   нет), ``snow_blocked`` (FR-23), активное таяние за последние сутки, оттепель в
   целевом окне. Пометка не отнимает место: локация остаётся в рейтинге и в
   отчёте (:attr:`RankingEntry.warnings`). Из рейтинга уводит только то, по чему
   считать нечего, — ряда нет вовсе или покрытие ниже ``data.min_coverage``
   (:attr:`RankingEntry.exclusions`, раздел «НЕТ ДАННЫХ» 1.10).
3. **Сортировка** (FR-26): толщина льда по убыванию, тай-брейкеры — меньше масса
   снега, меньше ATDD в окне, больше морозных часов, меньше риск-флагов
   ``hazards``, затем ``location_id`` (устойчивый порядок при полном равенстве).

**Целевое окно** — отрезок ряда от начала прогноза
(:attr:`RankingInput.forecast_from`) до последнего часа ряда: в нём считаются
ATDD, морозные и тёплые часы, и на нём же проверяется отсечка снега (FR-23 «в
целевом окне»). Если начало прогноза не задано, окном считается весь ряд.
«Последние сутки» для FR-25 — это 24 часа, заканчивающиеся целевым часом
(:data:`THAWING_WINDOW_HOURS`): при более коротком ряде берётся весь ряд.

**Пригодность к целевому моменту — не приговор водоёму.** Пусть завтра кататься
нельзя: через несколько дней лёд нарастит толщину, и тот же водоём станет годен, —
а проект ведёт обзор широкого набора водоёмов, разнесённых в пространстве и во
времени. Поэтому непригодность читается пометкой, а не пропажей из рейтинга; с
неё же видно, кому лёд ещё не встал, а кто уже ушёл под воду.

Сутки разбивки (:attr:`RankingEntry.h_ice_daily_m`) и сами целевые сутки —
календарные в поясе локации (:func:`local_zone`), а не UTC: сутки у водоёма
кончаются в его полночь, и отчёт, график и выгрузки обязаны считать их одинаково.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
from enum import Enum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .providers.base import HourlyPoint, HourlySeries, hour_key
from .snow import DEFAULT_MAX_DEPTH_M
from .state import StatePoint, StateSeries
from .units import SECONDS_PER_HOUR, atdd_k_s, k_s_to_c_day, m_to_cm, m_to_mm

__all__ = [
    "DAILY_NOON_HOUR",
    "DEFAULT_COMFORTABLE_ICE_M",
    "DEFAULT_MIN_COVERAGE",
    "DEFAULT_MIN_ICE_M",
    "EXCLUSION_COVERAGE_LOW",
    "EXCLUSION_NO_DATA",
    "TARGET_NIGHT_HOURS",
    "TARGET_NOON_HOUR",
    "THAWING_WINDOW_HOURS",
    "WARNING_ICE_BELOW_COMFORTABLE",
    "WARNING_ICE_BELOW_MIN",
    "WARNING_MELT_24H",
    "WARNING_NO_ICE",
    "WARNING_SNOW_BLOCKED",
    "WARNING_THAW_IN_FORECAST",
    "Ranking",
    "RankingEntry",
    "RankingError",
    "RankingInput",
    "RankingNote",
    "RankingParams",
    "RankingStatus",
    "RankingThresholds",
    "daily_representative_index",
    "hours_by_day",
    "local_zone",
    "rank_locations",
    "sort_key",
    "target_index",
]

# --- Значения по умолчанию (разделы ``ranking``/``safety``/``data`` конфига, 1.6) --

#: Час цели по часам локации (FR-24): полдень — время, к которому владелец
#: выезжает на лёд, поэтому отчёт и отвечает на вопрос «каким лёд будет к полудню».
TARGET_NOON_HOUR = 12

#: Час, которым представлены сутки отчёта по часам локации (FR-27): полдень — тот же
#: час, к которому владелец выезжает на лёд. Величину суток в разбивке, столбцах ``+N``
#: и на графике несёт он, а не последний час: поздний вечер воспринимается владельцем
#: как следующие сутки, а катание идёт днём.
DAILY_NOON_HOUR = TARGET_NOON_HOUR

#: Длина ночи по часам локации (FR-24), ч. Отчёт, собранный ночью (до этого часа),
#: целится в **сегодняшний** полдень: поехать ещё успевают сегодня. Собранный днём
#: и вечером — в завтрашний: сегодняшний полдень уже прошёл или проходит.
TARGET_NIGHT_HOURS = 4

#: Длина окна «активное таяние в последние 24 ч» (FR-25), ч.
THAWING_WINDOW_HOURS = 24

#: Порог пригодности по толщине льда ``safety.min_ice_m`` (FR-25), м.
DEFAULT_MIN_ICE_M = 0.07

#: Комфортная толщина льда ``safety.comfortable_ice_m`` (FR-39), м.
DEFAULT_COMFORTABLE_ICE_M = 0.10

#: Минимальная доля заполненных часов ряда ``data.min_coverage`` (FR-25).
DEFAULT_MIN_COVERAGE = 0.9


# --- Коды причин и пометок (FR-25, FR-27, FR-39) -------------------------------
# Коды машинные: отчёт и CLI сопоставляют их с расшифровкой, тесты — с поведением,
# а текст готовится здесь, чтобы формулировка была одна на весь продукт.
# Причины (``EXCLUSION_*``) уводят локацию из рейтинга: место по толщине ей не
# поставить. Пометки (``WARNING_*``) идут рядом с величинами и место не отнимают:
# непригодность к целевому моменту временна, а обзор ведётся по всему набору.

#: Данных за период нет — считать нечего: ни целевого часа, ни толщины.
EXCLUSION_NO_DATA = "no_data"

#: Покрытие ряда ниже ``data.min_coverage``: ряду нельзя доверять (FR-25).
EXCLUSION_COVERAGE_LOW = "coverage_low"

#: Льда к целевому моменту нет: покров растаял (FR-25).
WARNING_NO_ICE = "no_ice"

#: Толщина ниже ``safety.min_ice_m`` (FR-25).
WARNING_ICE_BELOW_MIN = "ice_below_min"

#: Снег глубже ``snow.max_depth_m`` (FR-23, FR-25).
WARNING_SNOW_BLOCKED = "snow_blocked"

#: Активное таяние за последние сутки (FR-25, FR-39).
WARNING_MELT_24H = "melt_24h"

#: Оттепель в целевом окне (FR-25, FR-39).
WARNING_THAW_IN_FORECAST = "thaw_in_forecast"

#: Лёд выше безопасного порога, но ниже комфортного (FR-39, 1.10).
WARNING_ICE_BELOW_COMFORTABLE = "ice_below_comfortable"

_TEXT_NO_DATA = "данных за период нет: расчёт невозможен"
_TEXT_NO_ICE = "льда нет: покров растаял к целевому моменту"
_TEXT_THAWING_NOW = "в последние 24 ч шло таяние (поток тепла вниз)"
_TEXT_THAW = "в целевом окне была оттепель (T_air > 0 °C)"


# --- Статусы и ошибки ранжирования (FR-24, FR-27) -----------------------------


class RankingError(ValueError):
    """Ранжирование невозможно: ряд не согласован (код возврата 3).

    Целевой момент ранжирование находит само и подменить себя не даёт, поэтому
    ошибка осталась одна: пустой ряд (или ряд, разошедшийся с рядом состояний).
    """


class RankingStatus(str, Enum):
    """Статус локации в отчёте (FR-27).

    ``EXCLUDED`` — у локации нет места: считать нечего (нет ряда или покрытие
    ниже порога). Все прочие отличия от ``OK`` — пометки о пригодности к целевому
    моменту (``WARN``), и место у такой локации остаётся.
    """

    OK = "OK"
    WARN = "WARN"
    EXCLUDED = "EXCLUDED"


# --- Пояс локации -------------------------------------------------------------


def local_zone(name: str | None) -> tzinfo:
    """Пояс локации по имени IANA; нет базы зон — UTC (NFR-5, NFR-8).

    Сутки отчёта календарные, поэтому их границы надо на что-то опереть: пояс
    берётся из ``locations[].timezone`` (он же ``LocationMeta.timezone``). В
    Windows без пакета ``tzdata`` базы зон может не быть вовсе — тогда сутки
    считаются по UTC, то есть ровно так, как отчёт и печатает время: выдумывать
    местное смещение вслепую нельзя (P7), а падать из-за окружения — тем более.
    """
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# --- Сутки отчёта: разбивка по часам и полдень как представитель ---------------


def hours_by_day(hours: Sequence[HourlyPoint], *, timezone: str = "UTC") -> dict[date, list[int]]:
    """Индексы часов ряда по суткам пояса локации: сутки календарные (FR-32, ICE-90).

    Общий разбор и для суточной разбивки отчёта, и для столбцов ``+N``
    ранжирования: ряды обязаны считаться по одним суткам, иначе шкала суток
    разъедется (:func:`icewizard.report.model._check_daily_scale`). Часы идут по
    возрастанию времени, поэтому индексы суток тоже.
    """
    zone = local_zone(timezone)
    by_day: dict[date, list[int]] = {}
    for index, hour in enumerate(hours):
        by_day.setdefault(hour.time_utc.astimezone(zone).date(), []).append(index)
    return by_day


def daily_representative_index(
    hours: Sequence[HourlyPoint], indexes: Sequence[int], *, timezone: str = "UTC"
) -> int:
    """Индекс часа, которым представлены сутки: полдень по часам локации (FR-27).

    Владелец выезжает на лёд днём, а поздний вечер воспринимает как следующие
    сутки, поэтому величину суток несёт полдень (:data:`DAILY_NOON_HOUR`), а не
    последний час. Берётся последний час суток не позже полудня; если сутки
    целиком после полудня (крайние сутки окна бывают неполными), берётся первый
    час суток — ближайший к полудню. Правило одно на разбивку отчёта и столбцы
    ``+N``: разойдись они — :func:`icewizard.report.model._check_daily_scale` упал
    бы, а глазами расхождение заметить нельзя.
    """
    zone = local_zone(timezone)
    chosen = indexes[0]
    for index in indexes:
        if hours[index].time_utc.astimezone(zone).hour <= DAILY_NOON_HOUR:
            chosen = index
        else:
            break
    return chosen


# --- Параметры, пороги и вход ранжирования ------------------------------------


@dataclass(frozen=True)
class RankingParams:
    """Что одинаково для всего прогона: порог покрытия ряда ``data.min_coverage`` (FR-25).

    Пороги толщины сюда не входят: они задаются по локации
    (:class:`RankingThresholds`, наследование — ``config.Thresholds``, ICE-34), а
    здесь только то, что одинаково для всего прогона.

    Настроек пригодности здесь нет (ICE-116): жёстких фильтров, выключающих
    локацию из рейтинга, больше не существует — непригодность к целевому моменту
    помечается, а не убирает водоём из обзора. Из рейтинга уводит только то, по
    чему считать нечего: ряда нет вовсе или покрытие ниже :attr:`min_coverage`.

    Целевого дня среди параметров нет: целевой момент — полдень ближайших суток от
    момента прогона (:data:`TARGET_NOON_HOUR`, FR-24), и выбирать его в конфиге нечего.
    """

    min_coverage: float = DEFAULT_MIN_COVERAGE


@dataclass(frozen=True)
class RankingThresholds:
    """Пороги локации для ранжирования (1.6, ICE-34).

    Значения приходят из ``safety``/``snow`` с переопределением в
    ``locations[].thresholds`` — сборка уже сделана :class:`icewizard.config.Thresholds`.
    """

    min_ice_m: float = DEFAULT_MIN_ICE_M
    comfortable_ice_m: float = DEFAULT_COMFORTABLE_ICE_M
    snow_max_m: float = DEFAULT_MAX_DEPTH_M


@dataclass(frozen=True)
class RankingNote:
    """Причина без места (FR-25) или пометка о пригодности (FR-39) — с готовым текстом."""

    code: str
    """Машинный код (``ice_below_min``, ``snow_blocked``, …): по нему строится расшифровка."""

    text: str
    """Текст для отчёта; имя локации добавляет вызывающий (``Озеро X — лёд 4.1 см …``)."""

    def __str__(self) -> str:
        """Текстовое представление совпадает с текстом отчёта."""
        return self.text


@dataclass(frozen=True)
class RankingInput:
    """Прогон одной локации: часовой ряд, ряд состояний льда и пороги (FR-24…FR-27).

    ``series`` и ``states`` — один и тот же отрезок времени: состояния получены
    :func:`icewizard.state.integrate` по этому ряду, поэтому индексы часов и точек
    совпадают (проверяется при сборке). ``forecast_from`` — момент стыка архива и
    прогноза: он задаёт целевое окно; ``None`` — окном считается весь ряд.
    """

    location_id: str
    name: str
    series: HourlySeries
    states: StateSeries
    thresholds: RankingThresholds = field(default_factory=RankingThresholds)
    hazards: tuple[str, ...] = ()
    """Риск-флаги локации из конфига (родники, ключи, течение) — тай-брейкер FR-26."""

    forecast_from: datetime | None = None
    """Первый час прогноза, UTC; ``None`` — начало прогноза неизвестно (весь ряд — окно)."""

    now: datetime | None = None
    """Момент прогона, UTC (``RunSettings.now``): от него отсчитываются сутки цели.

    ``None`` — момента прогона нет, и отсчёт идёт от ``forecast_from``, а без него —
    от первого часа ряда (FR-24). Момент прогона, а не стык архива и прогноза: стык
    бывает раньше, и цель, отсчитанная от него, попадала бы в сутки, которых прогноз
    не касается.
    """

    timezone: str = "UTC"
    """Пояс локации (``locations[].timezone``): в нём считаются сутки разбивки.

    Сутки — календарные в поясе водоёма, а не UTC: в поясе владельца сутки
    кончаются в его полночь, а величину суток несёт их полдень (FR-24…FR-27).
    """

    def __post_init__(self) -> None:
        if len(self.series.points) != self.states.steps:
            raise RankingError(
                f"{self.location_id}: в ряду данных {len(self.series.points)} ч, "
                f"в ряду состояний {self.states.steps} — ряды обязаны совпадать по индексам"
            )
        if self.forecast_from is not None:
            object.__setattr__(self, "forecast_from", hour_key(self.forecast_from))


# --- Строка и итог ранжирования -----------------------------------------------


@dataclass(frozen=True)
class RankingEntry:
    """Строка отчёта: место, толщина, снег, статус и поводы (FR-27)."""

    location_id: str
    name: str
    status: RankingStatus
    h_ice_m: float
    """Толщина льда в целевой момент, м (факт расчёта — не поток ``q_w_m2``)."""

    target_index: int
    """Индекс целевого часа в ряду (``-1``… при отсутствии данных)."""

    target_time: datetime | None
    """Момент целевого часа, UTC; ``None`` — данных нет и момента тоже."""

    h_ice_daily_m: tuple[tuple[date, float], ...] = ()
    """Толщина льда на полдень каждых суток целевого окна (FR-27: «по суткам прогноза»).

    Сутки — календарные в поясе локации (:attr:`timezone`), а не UTC: ровно те же,
    что в суточной разбивке отчёта и на графике, поэтому столбцы ``+N`` и сутки
    отчёта не разъезжаются даже у водоёма с поясом, отличным от UTC. Величину
    суток несёт полдень (``DAILY_NOON_HOUR``), а не последний час. Суток без
    единого часа с температурой здесь нет (ICE-90): расчёт по ним не шёл, и
    величина суток была бы перенесённой с прошлых суток.
    """

    timezone: str = "UTC"
    """Пояс локации (``locations[].timezone``): в нём считаются сутки разбивки."""

    dh_24h_m: float | None = None

    """Прирост льда за последние сутки до целевого момента, м; ``None`` — ряда не хватило."""

    h_ice_start_m: float | None = None
    """Толщина льда на начало целевого окна, м — колонка «Лёд сегодня» (FR-27).

    Это последний час архива перед прогнозом: «сегодня» для прогона. ``None`` —
    окно начинается с первого часа ряда (прогон по одному архиву), и толщины
    «до окна» в ряду просто нет.
    """

    m_snow_kg_m2: float = 0.0
    h_snow_m: float = 0.0
    slush: bool = False
    """Слой в целевой момент был снежурой — пропитан водой (1.8.E п.9).

    Снежура — снег, утопивший лёд (или лёгший в воду, если льда нет): поры заняты
    водой, и она держит тот же объём, что занимал сухой слой, поэтому толщина слоя
    считается по плотности сухой упаковки, а плотность и теплопроводность — по
    плотности снежуры (``snow.slush_density_kg_m3``). Одним числом ``h_snow_m``
    состояние слоя не описывается, поэтому флаг стоит рядом с толщиной: он говорит о
    том же моменте и о том же слое. График помечает такие сутки заливкой от нулевой
    линии до пропитанного низа, а толщину слоя называет шапка картинки — там же, где
    стоит и подпись дорожки (P1). Мокрым бывает и не весь слой: у наблюдения с
    названной толщиной низа (``slush_depth_m``, ICE-132) пропитан только низ, и его
    несёт :attr:`h_slush_m`.
    """

    h_slush_m: float = 0.0
    """Толщина пропитанного водой низа слоя в целевой момент, м (1.8.E п.9, ICE-131).

    ``0.0`` — слой сухой. Низ пропитан либо на всю толщину (``slush: true`` без
    названной толщины), либо на названную наблюдением часть (``slush_depth_m``,
    ICE-132): верх над ней остаётся сухим снегом. То же число, что и в суточной
    разбивке (``DailyBreakdown.h_slush_m``): до него заливка снежуры на дорожке, а
    шапка картинки называет им и весь слой (P2).
    """

    coverage: float = 0.0
    atdd_c_day: float = 0.0
    """Градусо-сутки оттепели в целевом окне, °C·сут (тай-брейкер FR-26)."""

    frost_hours: int = 0
    """Часы с ``T_air < 0`` в целевом окне (тай-брейкер FR-26)."""

    hazards: tuple[str, ...] = ()
    warnings: tuple[RankingNote, ...] = ()
    """Пометки о пригодности к целевому моменту (FR-25, FR-39).

    Место они не отнимают: лёд ниже порога, льда нет, снег глубже отсечки, таяние
    за сутки, оттепель в окне, лёд ниже комфорта. Непригодность временна — через
    несколько дней водоём нарастит лёд, — а обзор ведётся по всему набору, поэтому
    пометка стоит рядом с величинами, а не вместо строки.
    """

    exclusions: tuple[RankingNote, ...] = ()
    """Причины, по которым места нет вовсе: считать нечего (FR-25).

    Пусто — локация в рейтинге. Непусто — ряда нет или покрытие ниже
    ``data.min_coverage``; такая строка идёт в раздел «НЕТ ДАННЫХ» (1.10).
    """

    rank: int | None = None
    """Место в рейтинге с 1; ``None`` — места нет: данных не хватает."""

    @property
    def is_ranked(self) -> bool:
        """Попала ли локация в рейтинг (место есть — данных хватило)."""
        return not self.exclusions

    @property
    def exclusion(self) -> RankingNote | None:
        """Первая причина, по которой места нет — её показывает столбец «Статус» (1.10)."""
        return self.exclusions[0] if self.exclusions else None

    @property
    def h_ice_mm(self) -> float:
        """Толщина льда в целевой момент, мм."""
        return m_to_mm(self.h_ice_m)

    def ice_on(self, day: date) -> float | None:
        """Толщина льда на полдень суток ``day`` в поясе локации; ``None`` — таких суток нет."""
        for item, value in self.h_ice_daily_m:
            if item == day:
                return value
        return None

    @property
    def target_day(self) -> date | None:
        """Сутки целевого момента в поясе локации (FR-24); ``None`` — момента нет."""
        if self.target_time is None:
            return None
        return self.target_time.astimezone(local_zone(self.timezone)).date()

    @property
    def slush_in_water(self) -> bool:
        """Слой в целевой момент лежит в воде: пропитан водой, а льда под ним нет (1.8.E п.9).

        Так выглядят сутки, где под мокрым слоем льда нет: замер «льда нет»
        (``ice_thickness_m: 0``, 1.6) ставит слой в воду, и он стоит там, пока его час
        не посчитан, — пропуск часа состояния не меняет (ICE-90). Первый посчитанный
        час решает место заново: морозный морозит воду пор в тонкий лёд (п.9), а тёплый
        сносит слой — со льдом и без него снега не бывает (п.5).
        """
        return self.slush and self.h_ice_m <= 0.0

    @property
    def snow_level_m(self) -> float:
        """Уровень слоя в целевой момент со знаком: ``-h_snow_m`` — слой лежит в воде.

        Та же величина, что и в суточной разбивке (``DailyBreakdown.snow_level_m``), и
        то же правило: знак ставит место слоя, а не его состояние. Шапка картинки называет
        слой по :attr:`h_snow_m` и :attr:`slush_in_water` — оба из того же часа целевого
        момента (P2), — поэтому пересчитывать знак ей не приходится.
        """
        return -self.h_snow_m if self.slush_in_water else self.h_snow_m


@dataclass(frozen=True)
class Ranking:
    """Итог ранжирования: места и локации без данных (FR-24…FR-27)."""

    ranked: tuple[RankingEntry, ...] = ()
    excluded: tuple[RankingEntry, ...] = ()
    """Локации без места — считать нечего (1.10: «НЕТ ДАННЫХ»), в порядке входа."""

    @property
    def entries(self) -> tuple[RankingEntry, ...]:
        """Все локации в порядке отчёта: сначала рейтинг, затем без данных (1.10)."""
        return self.ranked + self.excluded

    @property
    def best(self) -> RankingEntry | None:
        """Первое место рейтинга; ``None`` — в рейтинге никого не осталось."""
        return self.ranked[0] if self.ranked else None

    @property
    def warning_lines(self) -> tuple[str, ...]:
        """Строки «имя: текст» по всем пометкам прогона (FR-32, FR-39).

        Сводка консоли (1.10, ICE-117): у неё нет карточек водоёмов, а в столбце
        «Статус» стоит лишь первая пометка короткой подписью.
        """
        return tuple(
            f"{entry.name}: {note.text}" for entry in self.entries for note in entry.warnings
        )

    @property
    def no_data_lines(self) -> tuple[str, ...]:
        """Строки «имя — причина» по локациям без места — раздел «НЕТ ДАННЫХ» (FR-25, 1.10)."""
        return tuple(
            f"{entry.name} — {note.text}" for entry in self.excluded for note in entry.exclusions
        )


# --- Алгоритм -----------------------------------------------------------------


def target_index(
    hours: Sequence[HourlyPoint],
    *,
    now: datetime | None = None,
    forecast_from: datetime | None = None,
    timezone: str | None = None,
) -> int:
    """Индекс целевого часа ряда — полдень ближайших суток от момента прогона (FR-24).

    Цель — **полдень** (:data:`TARGET_NOON_HOUR`): к нему владелец и выезжает на лёд,
    поэтому отчёт отвечает не о конце суток, а о том часе, в который на лёд встают.
    Сутки цели — ближайшие от момента прогона: отчёт, собранный ночью (по часам
    локации — до :data:`TARGET_NIGHT_HOURS` часов), целится в **сегодняшний** полдень
    (поехать ещё успевают сегодня), а собранный днём и вечером — в **завтрашний**.

    Часы локации, а не UTC (:func:`local_zone`): полдень у водоёма местный — тот же
    пояс, в котором отчёт считает сутки разбивки (ICE-73). Отсчёт идёт от момента
    прогона, а не от начала прогноза: стык архива и прогноза бывает раньше (ряд
    собран из нескольких источников), и цель, отсчитанная от стыка, попадала бы в
    сутки, которых прогноз не касается.

    ``now`` — момент прогона; без него отсчёт идёт от ``forecast_from``, а без него —
    от первого часа ряда. Цели в ряду нет — берётся ближайший к ней час: последний,
    если ряд кончился раньше цели, и первый, если ряд начинается позже неё. Отчёт
    называет фактический момент, поэтому подмена не остаётся незамеченной.
    """
    if not hours:
        raise RankingError("ряд пуст: целевой момент не определить")
    zone = local_zone(timezone)
    anchor = now if now is not None else forecast_from
    if anchor is None:
        anchor = hours[0].time_utc
    local = anchor.astimezone(zone)
    #: Ночью цель — сегодняшний полдень, днём и вечером — завтрашний (FR-24).
    day = local.date() + timedelta(days=1 if local.hour >= TARGET_NIGHT_HOURS else 0)
    moment = datetime(day.year, day.month, day.day, TARGET_NOON_HOUR, tzinfo=zone)
    earlier = [index for index, hour in enumerate(hours) if hour.time_utc <= moment]
    return earlier[-1] if earlier else 0


def sort_key(entry: RankingEntry) -> tuple[float, float, float, int, int, str]:
    """Ключ порядка FR-26: толщина, снег, ATDD, морозные часы, риск-флаги, ``id``.

    Читается как «кто выше»: толщина по убыванию (знак минус), масса снега и ATDD —
    по возрастанию, морозные часы — по убыванию, число ``hazards`` — по возрастанию.
    Последний элемент — ``location_id``: при полном равенстве порядок всё равно
    устойчив и воспроизводим (NFR-8).

    Пригодность в ключ не входит (ICE-105): она отвечает на другой вопрос — можно ли
    кататься — и считается по порогам своей локации (FR-25), поэтому место может
    поставить непригодную локацию выше пригодной. Это не ошибка порядка, а его
    правило: место занимает толщина льда, а пригодность суток читают по заливке клетки
    картинки мест (ICE-104).
    """
    return (
        -entry.h_ice_m,
        entry.m_snow_kg_m2,
        entry.atdd_c_day,
        -entry.frost_hours,
        len(entry.hazards),
        entry.location_id,
    )


def rank_locations(
    locations: Iterable[RankingInput], *, params: RankingParams | None = None
) -> Ranking:
    """Ранжировать локации: места, пометки и строки без данных (FR-24…FR-27).

    Каждая локация получает статус (``OK`` / ``WARN`` / ``EXCLUDED``) и либо место,
    либо причину, по которой места нет. Место получают все, по кому ряд посчитан:
    непригодность к целевому моменту не уводит водоём из обзора, она помечается
    (FR-25). Порядок результата: рейтинг по FR-26, затем строки без данных — в
    порядке входа (порядке конфигурации), как их печатает отчёт 1.10.
    """
    active = params if params is not None else RankingParams()
    entries = [_evaluate(item, active) for item in locations]
    ranked = sorted((entry for entry in entries if entry.is_ranked), key=sort_key)
    numbered = tuple(
        replace(entry, rank=position) for position, entry in enumerate(ranked, start=1)
    )
    without_data = tuple(entry for entry in entries if not entry.is_ranked)
    return Ranking(ranked=numbered, excluded=without_data)


# --- Вспомогательные расчёты окна ----------------------------------------------


@dataclass(frozen=True)
class _WindowMetrics:
    """Сводка целевого окна: тепло, мороз, оттепель и снег (FR-23, FR-26)."""

    atdd_c_day: float
    frost_hours: int
    thaw_hours: int
    h_snow_max_m: float


def _window_metrics(hours: Sequence[HourlyPoint], points: Sequence[StatePoint]) -> _WindowMetrics:
    """Посчитать то, что FR-23 и FR-26 берут «в окне»: ATDD, мороз, оттепель, снег.

    Пропуски температуры не идут ни в ATDD, ни в счёт часов (P7): подменять их нулём
    нельзя. Снег берётся максимумом за окно — отсечка FR-23 срабатывает на любом часе.
    """
    temps: list[float] = []
    for hour in hours:
        if hour.temp_c is not None:
            temps.append(hour.temp_c)
    return _WindowMetrics(
        atdd_c_day=k_s_to_c_day(atdd_k_s(temps, SECONDS_PER_HOUR)),
        frost_hours=sum(1 for temp in temps if temp < 0.0),
        thaw_hours=sum(1 for temp in temps if temp > 0.0),
        h_snow_max_m=max((point.h_snow_m for point in points), default=0.0),
    )


def _window_start(hours: Sequence[HourlyPoint], forecast_from: datetime | None) -> int:
    """Индекс начала целевого окна: первый час не раньше начала прогноза (FR-23, FR-26).

    Без начала прогноза окном считается весь ряд (архив + прогноз целиком).
    """
    if forecast_from is None:
        return 0
    for index, hour in enumerate(hours):
        if hour.time_utc >= forecast_from:
            return index
    return len(hours) - 1


def _daily_ice(
    hours: Sequence[HourlyPoint],
    points: Sequence[StatePoint],
    start: int,
    *,
    timezone: str = "UTC",
) -> tuple[tuple[date, float], ...]:
    """Толщина льда на полдень каждых суток целевого окна (FR-27, колонки «+1 … +7»).

    Сутки — календарные в поясе локации (``timezone``), как и вся суточная
    разбивка отчёта: столбцы таблицы, сутки ``md``/``csv``/``json`` и график
    обязаны говорить про одни и те же сутки. Величину суток несёт полдень
    (:func:`daily_representative_index`), а не последний час: поздний вечер
    воспринимается как следующие сутки. Часов без данных в списке нет вовсе: у
    пропуска берётся соседний час, а не выдуманный ноль (P7). Суток, в которых не
    нашлось ни одного часа с температурой, в списке тоже нет (ICE-90): расчёт по
    ним не шёл, величина суток была бы перенесённой, и отчёт показывал бы сутки
    прогноза, которых в ряду не было. Правило суток то же, что у разбивки отчёта
    (:func:`icewizard.report.model._daily_breakdown`), поэтому сутки ``+N`` и сутки
    отчёта не разъезжаются (``_check_daily_scale``).
    """
    by_day = hours_by_day(hours, timezone=timezone)
    daily: dict[date, float] = {}
    for day in sorted(by_day):
        indexes = by_day[day]
        if indexes[-1] < start:
            continue  # сутки целиком до окна: их в столбцах нет
        if not any(hours[index].has_temp for index in indexes):
            continue  # суток без единого часа расчёта нет (ICE-90)
        chosen = daily_representative_index(hours, indexes, timezone=timezone)
        daily[day] = points[chosen].h_ice_m
    return tuple(daily.items())


def _cm(value_m: float) -> str:
    """Толщина в сантиметрах для текста отчёта: внутри СИ, см — только в строке (P1)."""
    return f"{m_to_cm(value_m):.1f} см"


# --- Строка отчёта -------------------------------------------------------------


def _evaluate(item: RankingInput, params: RankingParams) -> RankingEntry:
    """Посчитать целевые величины, поставить пометки и собрать строку отчёта (FR-24…FR-27).

    Из рейтинга уводит только то, по чему считать нечего: ряда нет вовсе или
    покрытие ниже ``data.min_coverage``. Лёд ниже порога, его отсутствие, глубокий
    снег, таяние и оттепель — пометки: место по толщине остаётся, а обзор водоёма
    не теряется (FR-25, ICE-116).
    """
    hours = item.series.points
    thresholds = item.thresholds
    coverage = item.series.coverage
    if not hours or item.states.steps == 0:
        return RankingEntry(
            location_id=item.location_id,
            name=item.name,
            status=RankingStatus.EXCLUDED,
            h_ice_m=0.0,
            target_index=0,
            target_time=None,
            timezone=item.timezone,
            coverage=coverage,
            hazards=item.hazards,
            exclusions=(RankingNote(EXCLUSION_NO_DATA, _TEXT_NO_DATA),),
        )
    points = item.states.points
    index = target_index(
        hours, now=item.now, forecast_from=item.forecast_from, timezone=item.timezone
    )
    point = points[index]
    window_from = _window_start(hours, item.forecast_from)
    filter_from = min(window_from, index)
    metrics = _window_metrics(hours[filter_from : index + 1], points[filter_from : index + 1])
    melt_24h = any(
        hour.q_w_m2 > 0.0 and not hour.gap
        for hour in points[max(0, index - THAWING_WINDOW_HOURS + 1) : index + 1]
    )
    dh_24h = (
        point.h_ice_m - points[index - THAWING_WINDOW_HOURS].h_ice_m
        if index >= THAWING_WINDOW_HOURS
        else None
    )
    exclusions: list[RankingNote] = []
    warnings: list[RankingNote] = []
    if point.h_ice_m <= 0.0:
        warnings.append(RankingNote(WARNING_NO_ICE, _TEXT_NO_ICE))
    elif point.h_ice_m < thresholds.min_ice_m:
        warnings.append(
            RankingNote(
                WARNING_ICE_BELOW_MIN,
                f"лёд {_cm(point.h_ice_m)} < порога {_cm(thresholds.min_ice_m)}",
            )
        )
    if not item.series.coverage_ok(params.min_coverage):
        exclusions.append(
            RankingNote(
                EXCLUSION_COVERAGE_LOW,
                f"покрытие данными {coverage:.0%} < {params.min_coverage:.0%}",
            )
        )
    if metrics.h_snow_max_m > thresholds.snow_max_m:
        warnings.append(
            RankingNote(
                WARNING_SNOW_BLOCKED,
                f"снег {_cm(metrics.h_snow_max_m)} глубже отсечки {_cm(thresholds.snow_max_m)}",
            )
        )
    if melt_24h:
        warnings.append(RankingNote(WARNING_MELT_24H, _TEXT_THAWING_NOW))
    if metrics.thaw_hours:
        warnings.append(RankingNote(WARNING_THAW_IN_FORECAST, _TEXT_THAW))
    if thresholds.min_ice_m <= point.h_ice_m < thresholds.comfortable_ice_m:
        warnings.append(
            RankingNote(
                WARNING_ICE_BELOW_COMFORTABLE,
                f"лёд {_cm(point.h_ice_m)} ниже комфорта {_cm(thresholds.comfortable_ice_m)}",
            )
        )
    if exclusions:
        status = RankingStatus.EXCLUDED
    elif warnings:
        status = RankingStatus.WARN
    else:
        status = RankingStatus.OK
    return RankingEntry(
        location_id=item.location_id,
        name=item.name,
        status=status,
        h_ice_m=point.h_ice_m,
        target_index=index,
        target_time=hours[index].time_utc,
        h_ice_daily_m=_daily_ice(hours, points, window_from, timezone=item.timezone),
        timezone=item.timezone,
        dh_24h_m=dh_24h,
        h_ice_start_m=points[window_from - 1].h_ice_m if window_from > 0 else None,
        m_snow_kg_m2=point.m_snow_kg_m2,
        h_snow_m=point.h_snow_m,
        slush=point.slush,
        h_slush_m=point.h_slush_m,
        coverage=coverage,
        atdd_c_day=metrics.atdd_c_day,
        frost_hours=metrics.frost_hours,
        hazards=item.hazards,
        warnings=tuple(warnings),
        exclusions=tuple(exclusions),
    )
