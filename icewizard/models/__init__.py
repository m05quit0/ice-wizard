"""Модели роста/таяния льда и их реестр по имени.

Реестр :data:`MODEL_REGISTRY` позволяет выбирать модель строкой из конфига
(``general.model``) без ветвлений по имени в ядре (NFR-10): добавление модели —
новый модуль и запись в реестре. Все модели — предельные случаи одного уравнения
(см. :mod:`icewizard.models.energy`).
"""

from __future__ import annotations

from typing import Any, cast

from .ajne import AjneModel, AjneParams
from .ashton import AshtonModel, AshtonParams
from .base import Forcing, IceModel, IceState, PrecipType, StepResult
from .energy import EnergyModel, EnergyParams
from .stefan import StefanModel, StefanParams

__all__ = [
    "MODEL_PARAMS",
    "MODEL_REGISTRY",
    "PRESET_MODELS",
    "WATER_BLIND_MODELS",
    "AjneModel",
    "AjneParams",
    "AshtonModel",
    "AshtonParams",
    "EnergyModel",
    "EnergyParams",
    "Forcing",
    "IceModel",
    "IceState",
    "PrecipType",
    "StepResult",
    "StefanModel",
    "StefanParams",
    "create_model",
]


class UnknownModelError(ValueError):
    """Запрошено имя модели, которого нет в реестре."""


#: Имя модели (как в конфиге) → класс. Инстанцирование — через :func:`create_model`.
MODEL_REGISTRY: dict[str, type[IceModel]] = {
    "energy": EnergyModel,
    "ajne": AjneModel,
    "ashton": AshtonModel,
    "stefan": StefanModel,
}

#: Имя модели → датакласс её параметров: по нему конфигурация проверяет ключи ``models.<имя>``.
MODEL_PARAMS: dict[str, type[Any]] = {
    "energy": EnergyParams,
    "ajne": AjneParams,
    "ashton": AshtonParams,
    "stefan": StefanParams,
}

#: Эмпирические пресеты того же уравнения — «коридор» отчёта (ICE-50, решение Q7).
#: Порядок фиксирован: он же порядок значений в отчёте. Ядро ``energy`` в коридор
#: не входит: оно и есть расчёт, а коридор показывает, насколько тот зависит от
#: выбора модели.
PRESET_MODELS: tuple[str, ...] = ("stefan", "ashton", "ajne")

#: Модели, которые не знают воды (1.8.B): их лёд водный столб не слушает — при ``T_w > 0``
#: и нарастает по одному морозу, и снизу не тает. Это эмпирические пресеты: табличные
#: формулы роста по температуре воздуха (1.8.C), в которых водного столба нет и взять его
#: неоткуда. Ядро ``energy`` воду знает: у него рост — поток через поверхность, и
#: температуру воды он обязан спросить (ICE-112).
#:
#: Состав совпадает с :data:`PRESET_MODELS` — там он назван ради «коридора» отчёта
#: (ICE-50), здесь ради льда в тёплой воде (ICE-112): без этого вода гасила бы рост
#: пресетов, и коридор показывал бы нули вместо разброса моделей (ICE-123).
WATER_BLIND_MODELS: frozenset[str] = frozenset(PRESET_MODELS)


def create_model(name: str, params: object | None = None) -> IceModel:
    """Создать модель по имени; ``params`` — готовые параметры (раздел ``models.<имя>``)."""
    try:
        model_cls = MODEL_REGISTRY[name]
    except KeyError as exc:
        known = ", ".join(sorted(MODEL_REGISTRY))
        raise UnknownModelError(f"неизвестная модель {name!r}; доступны: {known}") from exc
    if params is None:
        return model_cls()
    build = cast("Any", model_cls)
    return cast("IceModel", build(params))
