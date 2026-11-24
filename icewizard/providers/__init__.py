"""Провайдеры погодных данных и реестр источников по типу (FR-06, NFR-10).

Реестр :data:`PROVIDER_REGISTRY` выбирает источник по строке ``providers[].type``
из конфига: добавление источника — новый модуль и запись в реестре, без ветвлений
по имени в вызывающем коде (NFR-10). Модуль источника регистрирует себя сам при
импорте.

Общий формат данных — :class:`HourlySeries`: часовой ряд в СИ со временем в UTC.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from .attribution import Attribution
from .base import (
    HOUR,
    HourlyPoint,
    HourlySeries,
    NoDataError,
    PrecipType,
    ProviderError,
    ProviderPoint,
    SeriesError,
    SeriesKind,
    WeatherProvider,
    hour_key,
    merge_series,
    to_utc,
)
from .http import Fetcher

__all__ = [
    "BUILTIN_PROVIDER_MODULES",
    "HOUR",
    "PLANNED_PROVIDER_TYPES",
    "PROVIDER_REGISTRY",
    "Attribution",
    "Fetcher",
    "HourlyPoint",
    "HourlySeries",
    "NoDataError",
    "PrecipType",
    "ProviderError",
    "ProviderPoint",
    "SeriesError",
    "SeriesKind",
    "UnknownProviderError",
    "WeatherProvider",
    "create_provider",
    "declared_provider_types",
    "hour_key",
    "known_provider_types",
    "merge_series",
    "register_provider",
    "to_utc",
]

#: Фабрика провайдера: принимает параметры записи ``providers[]`` из конфига.
ProviderFactory = Callable[..., WeatherProvider]


class UnknownProviderError(ValueError):
    """Запрошен тип провайдера, которого нет в реестре."""


#: Тип источника (как в конфиге) → фабрика. Инстанцирование — :func:`create_provider`.
PROVIDER_REGISTRY: dict[str, ProviderFactory] = {}

#: Типы, объявленные схемой конфигурации (1.6), но ещё не реализованные модулями
#: источников. Пока реестр не заполнен, это позволяет ``icewizard validate`` ловить
#: опечатку в ``providers[].type``; по мере появления модулей источников список
#: опускается (``rp5``, ``open-meteo``, ``met-no`` и ``noaa-isd`` из него уже исключены:
#: модули написаны).
PLANNED_PROVIDER_TYPES: frozenset[str] = frozenset(
    {
        "aisori",
        "nasa-power",
    }
)


def register_provider(type_name: str, factory: ProviderFactory) -> None:
    """Зарегистрировать источник по типу из конфига (``providers[].type``)."""
    if not type_name:
        raise ValueError("тип провайдера не может быть пустым")
    PROVIDER_REGISTRY[type_name] = factory


def known_provider_types() -> tuple[str, ...]:
    """Известные типы источников — для сообщений об ошибке и команды ``locations``."""
    return tuple(sorted(PROVIDER_REGISTRY))


def declared_provider_types() -> tuple[str, ...]:
    """Типы, допустимые в конфиге: реализованные в реестре и объявленные схемой (1.6)."""
    return tuple(sorted(set(PROVIDER_REGISTRY) | PLANNED_PROVIDER_TYPES))


def create_provider(type_name: str, **params: Any) -> WeatherProvider:
    """Создать провайдер по типу, передав параметры записи ``providers[]`` из конфига."""
    try:
        factory = PROVIDER_REGISTRY[type_name]
    except KeyError as exc:
        known = ", ".join(known_provider_types()) or "реестр пуст"
        raise UnknownProviderError(
            f"неизвестный тип провайдера {type_name!r}; доступны: {known}"
        ) from exc
    return factory(**params)


#: Модули встроенных источников: каждый при импорте регистрирует себя в реестре.
BUILTIN_PROVIDER_MODULES: tuple[str, ...] = ("rp5", "open_meteo", "met_no", "noaa_isd")


def _register_builtin_providers() -> None:
    """Подключить встроенные источники: их модули сами пишут себя в реестр (NFR-10)."""
    for module in BUILTIN_PROVIDER_MODULES:
        importlib.import_module(f".{module}", __package__)


_register_builtin_providers()
