"""Модели роста/таяния льда и их реестр по имени.

Реестр :data:`MODEL_REGISTRY` позволяет выбирать модель строкой из конфига
(``general.model``) без ветвлений по имени в ядре (NFR-10): добавление модели —
новый модуль и запись в реестре. Все модели — предельные случаи одного уравнения
(см. :mod:`iceradar.models.energy`).
"""

from __future__ import annotations

from .ajne import AjneModel
from .ashton import AshtonModel
from .base import Forcing, IceModel, IceState, StepResult
from .energy import EnergyModel
from .stefan import StefanModel

__all__ = [
    "MODEL_REGISTRY",
    "AjneModel",
    "AshtonModel",
    "EnergyModel",
    "Forcing",
    "IceModel",
    "IceState",
    "StepResult",
    "StefanModel",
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


def create_model(name: str) -> IceModel:
    """Создать модель по имени с параметрами по умолчанию (первоисточник)."""
    try:
        model_cls = MODEL_REGISTRY[name]
    except KeyError as exc:
        known = ", ".join(sorted(MODEL_REGISTRY))
        raise UnknownModelError(f"неизвестная модель {name!r}; доступны: {known}") from exc
    return model_cls()
