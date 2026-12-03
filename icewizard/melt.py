"""Таяние льда (1.8.D, FR-17): то же уравнение с обратным знаком плюс пресеты.

В ядре ``energy`` отдельной «модели таяния» нет (решения Q14/Q15): тот же поток
``q = (h_air·T_air − q_rad(f)) / (1 + h_air·R_total)`` при ``q > 0`` идёт вниз и
съедает лёд — равенство ветвей проверено численно до 1e−12. Пресеты
``ajne``/``ashton``/``stefan`` — табличные формулы роста с жёстким гейтом
``T_air ≥ 0 → рост 0``, таяния в них нет вовсе, поэтому 1.8.D добавляет его
отдельно. Модуль собирает это в явный переключатель ``melt.model``:

* ``conductive`` (**по умолчанию**) — таяние тем же уравнением с воздушным слоем,
  излучением и сопротивлениями льда и снега; применяется к пресетам (для
  ``energy`` это тождество — ядро тает само);
* ``degree_day`` — линейная модель по ATDD (Murfitt et al.):
  ``Δh = −k_melt · ATDD``, ``k_melt = melt.degree_factor_m_per_c_day``
  (дефолт 0.005 м/(°C·сут) = 5 мм/сут на 1 °C);
* ``none`` — таяния нет (только отладка: в отчёте должно быть предупреждение).

Двойного счёта нет: модуль вмешивается лишь тогда, когда час не пропущен и
базовая модель таяния не дала (``q ≤ 0``). Порядок «сначала тает снег, потом лёд»
(1.8.D) ведёт модуль снега (1.8.E, ICE-38); здесь талая вода расходуется на лёд.

Нижнюю границу ``h_ice ≥ 0`` держат :class:`MeltAwareModel` и
:func:`~icewizard.state.integrate`: обнуление — валидный результат (статус
``no_ice``), а не ошибка расчёта. Теплозапас воды в ветви таяния (1.8.B/1.8.D,
ICE-112) ведётся не здесь, а водным столбом: пока ``T_w > 0``, вода ест лёд снизу
(``onset.WaterColumn.ice_melt_m``) и не даёт ему расти, пока он не встал, — опция
``onset.water_warming``. Ветви не подменяют друг друга: поверхностное таяние считает
поток через верхнюю границу, а вода отдаёт льду собственную теплоту снизу, — это
разные поверхности и разные потоки (1.8.C и 1.8.D).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, cast

from .models import EnergyModel, EnergyParams, IceModel
from .models.base import Forcing, IceState, StepResult
from .units import RHO_L_J_M3, SECONDS_PER_DAY

__all__ = [
    "DEFAULT_DEGREE_FACTOR_M_PER_C_DAY",
    "DEFAULT_MELT_MODEL",
    "MELT_MODELS",
    "MELT_REGISTRY",
    "ConductiveMelt",
    "DegreeDayMelt",
    "MeltAwareModel",
    "MeltModel",
    "MeltParams",
    "NoMelt",
    "UnknownMeltError",
    "create_melt",
    "wrap_with_melt",
]

#: Виды таяния (1.8.D): единый поток, градусо-сутки, отладка без таяния.
MELT_MODELS: frozenset[str] = frozenset({"conductive", "degree_day", "none"})

DEFAULT_MELT_MODEL: str = "conductive"
"""Вид таяния по умолчанию — то же уравнение, что и рост (решения Q14/Q15)."""

DEFAULT_DEGREE_FACTOR_M_PER_C_DAY: float = 0.005
"""Скорость таяния на градусо-сутки тепла, м/(°C·сут).

.. note::
   ``[!]`` Порядок величины взят из вывода «таяние идёт быстрее роста» (1.8.D) и
   линейной модели Murfitt et al. (90 ATDD — эмпирическая отсечка «водоём чист
   ото льда»); точное значение подлежит калибровке (Q9, ICE-49).
"""


@dataclass(frozen=True)
class MeltParams:
    """Параметры таяния (раздел ``melt`` конфига, 1.8.D)."""

    model: str = DEFAULT_MELT_MODEL
    degree_factor_m_per_c_day: float = DEFAULT_DEGREE_FACTOR_M_PER_C_DAY
    solar: bool = False
    albedo_ice: float = 0.5
    albedo_snow: float = 0.8


class MeltModel(Protocol):
    """Вклад таяния за один шаг (1.8.D)."""

    name: str
    params: MeltParams

    def melt_step(
        self, state: IceState, forcing: Forcing, dt_s: float, growth: StepResult
    ) -> StepResult | None:
        """Шаг таяния или ``None``, если в этом часу таяния нет."""
        ...


class ConductiveMelt:
    """Таяние тем же потоком, что и рост: ядро ``energy`` в ветви ``q > 0`` (1.8.D).

    Ядро считает одну цепь «воздух → снег → лёд»; при ``q > 0`` поток идёт вниз.
    Пресетам, у которых этой ветви нет, модуль добавляет её, поэтому таяние
    пресета описывается теми же коэффициентами ``h_eff(V)``/``q_rad(f)`` и теми же
    сопротивлениями ``R_total`` (решение Q15: «воздушный слой в цепи есть»).
    """

    name = "conductive"

    def __init__(self, params: MeltParams | None = None, *, kernel: EnergyModel | None = None):
        self.params = params or MeltParams()
        self.kernel = kernel or EnergyModel(
            EnergyParams(
                solar=self.params.solar,
                albedo_ice=self.params.albedo_ice,
                albedo_snow=self.params.albedo_snow,
            )
        )

    def melt_step(
        self, state: IceState, forcing: Forcing, dt_s: float, growth: StepResult
    ) -> StepResult | None:
        """Поток того же уравнения, если он направлен вниз (``q > 0``)."""
        if growth.gap or growth.q_w_m2 > 0.0 or forcing.temp_c is None:
            # Пропуск часа, либо базовая модель уже отдала таяние (ядро energy).
            return None
        result = self.kernel.step(state, forcing, dt_s)
        if result.gap or result.q_w_m2 <= 0.0:
            return None
        return result


class DegreeDayMelt:
    """Линейное таяние по градусо-суткам тепла (ATDD): ``Δh = −k_melt · ATDD``.

    Модель 1.8.D для пресетов: ``k_melt`` = ``degree_factor_m_per_c_day``.
    Поток для отчёта восстанавливается из приращения (``q = −Δh·ρ·L/Δt``),
    поэтому час таяния виден как «поток вниз» (``growing == False``).
    """

    name = "degree_day"

    def __init__(self, params: MeltParams | None = None):
        self.params = params or MeltParams()

    def melt_step(
        self, state: IceState, forcing: Forcing, dt_s: float, growth: StepResult
    ) -> StepResult | None:
        if growth.gap or growth.q_w_m2 > 0.0 or forcing.temp_c is None:
            return None
        degree_days = max(0.0, float(forcing.temp_c)) * dt_s / SECONDS_PER_DAY
        dh_ice_m = -self.params.degree_factor_m_per_c_day * degree_days
        if dh_ice_m == 0.0:
            return None
        return StepResult(
            q_w_m2=-dh_ice_m / dt_s * RHO_L_J_M3,
            dh_ice_m=dh_ice_m,
            dh_ice_m_per_s=dh_ice_m / dt_s,
        )


class NoMelt:
    """Таяния нет (``melt.model: none``): только отладка, в отчёте — предупреждение."""

    name = "none"

    def __init__(self, params: MeltParams | None = None):
        self.params = params or MeltParams(model=self.name)

    def melt_step(
        self, state: IceState, forcing: Forcing, dt_s: float, growth: StepResult
    ) -> StepResult | None:
        """Всегда ``None``: модель остаётся такой, какой её дал базовый рост."""
        return None


#: Имя вида таяния (как в конфиге) → класс. Сборка — через :func:`create_melt`.
MELT_REGISTRY: dict[str, type[Any]] = {
    "conductive": ConductiveMelt,
    "degree_day": DegreeDayMelt,
    "none": NoMelt,
}


class UnknownMeltError(ValueError):
    """Запрошен вид таяния, которого нет в реестре."""


def create_melt(params: MeltParams | str | None = None) -> MeltModel:
    """Собрать вид таяния по параметрам ``melt`` (или по имени) — 1.8.D."""
    active = MeltParams(model=params) if isinstance(params, str) else (params or MeltParams())
    try:
        melt_cls = MELT_REGISTRY[active.model]
    except KeyError as exc:
        known = ", ".join(sorted(MELT_REGISTRY))
        raise UnknownMeltError(
            f"неизвестный вид таяния {active.model!r}; доступны: {known}"
        ) from exc
    return cast("MeltModel", melt_cls(active))


class MeltAwareModel:
    """Модель с таянием: рост считает базовой моделью, таяние — модулем 1.8.D.

    Обёртка нужна пресетам (``ajne``/``ashton``/``stefan``): у них нет ветви
    таяния, и при ``T_air > 0`` шаг возвращает нулевое приращение. Таяние
    добавляется к приращению роста; если сумма уводит лёд ниже нуля, приращение
    усекается до ``−h_ice`` — обнуление это валидный результат (``no_ice``),
    состояние «отрицательный лёд» запрещено (1.8.D).
    """

    def __init__(self, base: IceModel, melt: MeltModel) -> None:
        self.base = base
        self.melt = melt
        self.name = f"{base.name}+{melt.name}"

    def step(self, state: IceState, forcing: Forcing, dt_s: float) -> StepResult:
        growth = self.base.step(state, forcing, dt_s)
        if growth.gap:
            return growth
        melted = self.melt.melt_step(state, forcing, dt_s, growth)
        if melted is None:
            return growth
        dh_ice_m = growth.dh_ice_m + melted.dh_ice_m
        if state.h_ice_m + dh_ice_m <= 0.0:
            dh_ice_m = -state.h_ice_m
        return StepResult(
            q_w_m2=melted.q_w_m2,
            dh_ice_m=dh_ice_m,
            dh_ice_m_per_s=dh_ice_m / dt_s,
        )


def wrap_with_melt(base: IceModel, params: MeltParams | str | None = None) -> MeltAwareModel:
    """Добавить таяние к модели (``melt.model: none`` — тоже обёртка, ради метки)."""
    return MeltAwareModel(base, create_melt(params))
