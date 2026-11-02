"""Провайдеры погодных данных и реестр источников по типу (FR-06, NFR-10).

Реестр :data:`PROVIDER_REGISTRY` выбирает источник по строке ``providers[].type``
из конфига: добавление источника — новый модуль и запись в реестре, без ветвлений
по имени в вызывающем коде (NFR-10). Модуль источника регистрирует себя сам при
импорте.

Общий формат данных — :class:`HourlySeries`: часовой ряд в СИ со временем в UTC.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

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

__all__ = [
    "HOUR",
    "PROVIDER_REGISTRY",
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


def register_provider(type_name: str, factory: ProviderFactory) -> None:
    """Зарегистрировать источник по типу из конфига (``providers[].type``)."""
    if not type_name:
        raise ValueError("тип провайдера не может быть пустым")
    PROVIDER_REGISTRY[type_name] = factory


def known_provider_types() -> tuple[str, ...]:
    """Известные типы источников — для сообщений об ошибке и команды ``locations``."""
    return tuple(sorted(PROVIDER_REGISTRY))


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
