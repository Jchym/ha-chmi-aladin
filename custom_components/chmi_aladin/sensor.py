"""Senzory osvitu a odhadu výroby FVE (celkem i po plochách)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfEnergy,
    UnitOfIrradiance,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import HourlyPoint, PlaneConfig
from .coordinator import AladinConfigEntry, AladinCoordinator
from .entity import AladinEntity
from .learning import RISK_NAMES

UNIT_KWH_M2 = "kWh/m²"

Getter = Callable[[HourlyPoint], float | None]
# value_fn(coordinator, plane_id) – plane_id je None pro celkové/lokalitní senzory
ValueFn = Callable[[AladinCoordinator, str | None], Any]


@dataclass(frozen=True, kw_only=True)
class AladinSensorDescription(SensorEntityDescription):
    value_fn: ValueFn
    attrs_fn: ValueFn | None = None


# ---- výběr veličin --------------------------------------------------------


def _val(key: str) -> Callable[[str | None], Getter]:
    return lambda _pid: lambda p: p.get(key)


def _pv(pid: str | None) -> Getter:
    if pid is None:
        return lambda p: p.pv_total
    return lambda p: p.pv.get(pid)


def _gti(pid: str | None) -> Getter:
    return lambda p: p.gti.get(pid) if pid else None


def _snow(pid: str | None) -> Getter:
    """Pokrytí panelů sněhem v %."""
    if pid is None:
        return lambda p: p.snow_total * 100
    return lambda p: p.snow.get(pid, 0.0) * 100


_GHI = _val("shortwave_radiation")
_SUN = _val("sunshine_duration")


# ---- výpočty --------------------------------------------------------------


def _slot(offset_hours: int, sel: Callable[[str | None], Getter]) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> Any:
        point = c.data.slot_after(dt_util.utcnow(), offset_hours)
        if point is None:
            return None
        value = sel(pid)(point)
        return None if value is None else round(value, 1)

    return _fn


def _day_sum(
    offset_days: int, sel: Callable[[str | None], Getter], scale: float, nd: int
) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> float | None:
        getter = sel(pid)
        slots = c.slots_for_day(c.local_day(offset_days))
        values = [v for p in slots if (v := getter(p)) is not None]
        if not values:
            return None
        return round(sum(max(v, 0.0) for v in values) * scale, nd)

    return _fn


def _remaining(sel: Callable[[str | None], Getter]) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> float:
        return round(c.remaining_today(sel(pid)) / 1000.0, 2)

    return _fn


def _hourly_attrs(offset_days: int, fields: dict[str, Callable[[str | None], Getter]]) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> dict[str, Any]:
        day = c.local_day(offset_days)
        getters = {key: sel(pid) for key, sel in fields.items()}
        rows = []
        for p in c.slots_for_day(day):
            row: dict[str, Any] = {"period_start": dt_util.as_local(p.start).isoformat()}
            for key, getter in getters.items():
                value = getter(p)
                row[key] = None if value is None else round(value, 1)
            rows.append(row)
        return {"date": day.isoformat(), "hourly": rows}

    return _fn


def _best(c: AladinCoordinator, offset_days: int, pid: str | None) -> HourlyPoint | None:
    getter = _pv(pid)
    slots = [p for p in c.slots_for_day(c.local_day(offset_days)) if getter(p)]
    return max(slots, key=getter, default=None)


def _peak_power(offset_days: int) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> float:
        best = _best(c, offset_days, pid)
        return round(_pv(pid)(best)) if best else 0

    return _fn


def _peak_time(offset_days: int) -> ValueFn:
    def _fn(c: AladinCoordinator, pid: str | None) -> datetime | None:
        best = _best(c, offset_days, pid)
        return best.start if best else None

    return _fn


_RAD_FIELDS = {
    "ghi": _GHI,
    "dni": _val("direct_normal_irradiance"),
    "dhi": _val("diffuse_radiation"),
    "cloud_cover": _val("cloud_cover"),
}
_PV_FIELDS = {
    "pv_wh": _pv,
    "pv_wh_raw": lambda _pid: lambda p: p.pv_raw_total,  # bez naučené korekce a sněhu
    "snow": _snow,
    "morning_risk": lambda _pid: lambda p: p.morning_risk if p.morning_hour is not None else None,
    "temperature": _val("temperature_2m"),
}
_PLANE_FIELDS = {
    "pv_wh": _pv,
    "gti": _gti,
    "snow": _snow,
    "temperature": _val("temperature_2m"),
}

_IRR = dict(
    native_unit_of_measurement=UnitOfIrradiance.WATTS_PER_SQUARE_METER,
    device_class=SensorDeviceClass.IRRADIANCE,
    state_class=SensorStateClass.MEASUREMENT,
)
_KWH_M2 = dict(native_unit_of_measurement=UNIT_KWH_M2, icon="mdi:sun-wireless")
_PV_POWER = dict(
    native_unit_of_measurement=UnitOfPower.WATT,
    device_class=SensorDeviceClass.POWER,
    state_class=SensorStateClass.MEASUREMENT,
)
_PV_ENERGY = dict(
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    device_class=SensorDeviceClass.ENERGY,
    suggested_display_precision=2,
)
_HOURS = dict(
    native_unit_of_measurement=UnitOfTime.HOURS,
    device_class=SensorDeviceClass.DURATION,
    icon="mdi:weather-sunny",
)

# Senzory lokality (osvit, počasí) – vždy
LOCATION_SENSORS: tuple[AladinSensorDescription, ...] = (
    AladinSensorDescription(key="ghi_now", translation_key="ghi_now", value_fn=_slot(0, _GHI), **_IRR),
    AladinSensorDescription(key="ghi_next_hour", translation_key="ghi_next_hour", value_fn=_slot(1, _GHI), **_IRR),
    AladinSensorDescription(key="dni_now", translation_key="dni_now", value_fn=_slot(0, _val("direct_normal_irradiance")), entity_registry_enabled_default=False, **_IRR),
    AladinSensorDescription(key="dhi_now", translation_key="dhi_now", value_fn=_slot(0, _val("diffuse_radiation")), entity_registry_enabled_default=False, **_IRR),
    AladinSensorDescription(key="radiation_today", translation_key="radiation_today", value_fn=_day_sum(0, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(0, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="radiation_remaining_today", translation_key="radiation_remaining_today", value_fn=_remaining(_GHI), **_KWH_M2),
    AladinSensorDescription(key="radiation_tomorrow", translation_key="radiation_tomorrow", value_fn=_day_sum(1, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(1, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="radiation_day_2", translation_key="radiation_day_2", value_fn=_day_sum(2, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(2, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="sunshine_today", translation_key="sunshine_today", value_fn=_day_sum(0, _SUN, 1 / 3600, 1), **_HOURS),
    AladinSensorDescription(key="sunshine_tomorrow", translation_key="sunshine_tomorrow", value_fn=_day_sum(1, _SUN, 1 / 3600, 1), **_HOURS),
    AladinSensorDescription(key="cloud_cover", translation_key="cloud_cover", value_fn=lambda c, _pid: c.data.current.get("cloud_cover"), native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT, icon="mdi:weather-cloudy"),
)

# Výroba FVE – celkem za všechny plochy (po ořezu střídačem) i za každou plochu
PV_SENSORS: tuple[AladinSensorDescription, ...] = (
    AladinSensorDescription(key="pv_power_now", translation_key="pv_power_now", value_fn=_slot(0, _pv), **_PV_POWER),
    AladinSensorDescription(key="pv_power_next_hour", translation_key="pv_power_next_hour", value_fn=_slot(1, _pv), **_PV_POWER),
    AladinSensorDescription(key="pv_energy_today", translation_key="pv_energy_today", value_fn=_day_sum(0, _pv, 0.001, 2), attrs_fn=_hourly_attrs(0, _PV_FIELDS), **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_remaining_today", translation_key="pv_energy_remaining_today", value_fn=_remaining(_pv), **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_tomorrow", translation_key="pv_energy_tomorrow", value_fn=_day_sum(1, _pv, 0.001, 2), attrs_fn=_hourly_attrs(1, _PV_FIELDS), **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_day_2", translation_key="pv_energy_day_2", value_fn=_day_sum(2, _pv, 0.001, 2), attrs_fn=_hourly_attrs(2, _PV_FIELDS), **_PV_ENERGY),
)

# Jen celkové
TOTAL_ONLY_SENSORS: tuple[AladinSensorDescription, ...] = (
    AladinSensorDescription(key="pv_peak_power_today", translation_key="pv_peak_power_today", value_fn=_peak_power(0), native_unit_of_measurement=UnitOfPower.WATT, device_class=SensorDeviceClass.POWER),
    AladinSensorDescription(key="pv_peak_time_today", translation_key="pv_peak_time_today", value_fn=_peak_time(0), device_class=SensorDeviceClass.TIMESTAMP),
    AladinSensorDescription(key="pv_peak_power_tomorrow", translation_key="pv_peak_power_tomorrow", value_fn=_peak_power(1), native_unit_of_measurement=UnitOfPower.WATT, device_class=SensorDeviceClass.POWER),
    AladinSensorDescription(key="pv_peak_time_tomorrow", translation_key="pv_peak_time_tomorrow", value_fn=_peak_time(1), device_class=SensorDeviceClass.TIMESTAMP),
)

# Jen pro plochu
PLANE_ONLY_SENSORS: tuple[AladinSensorDescription, ...] = (
    AladinSensorDescription(key="gti_now", translation_key="gti_now", value_fn=_slot(0, _gti), **_IRR),
)


def _accuracy_value(c: AladinCoordinator, _pid: str | None) -> float | None:
    acc = c.learner.acc_30 if c.learner else None
    return acc.get("ratio_corrected") if acc else None


def _accuracy_attrs(c: AladinCoordinator, _pid: str | None) -> dict[str, Any]:
    learner = c.learner
    return {
        "posledni_7_dni": learner.acc_7 if learner else None,
        "poslednich_30_dni": learner.acc_30 if learner else None,
        "vysvetleni": (
            "Poměr skutečné výroby k předpovědi (100 % = přesně). Počítá se jen "
            "z hodin, kdy výroba nebyla omezená plnou baterií. ratio_raw = bez "
            "korekce, ratio_corrected = s naučenou korekcí."
        ),
    }


def _calibration_value(c: AladinCoordinator, _pid: str | None) -> float | None:
    model = c.learner.model if c.learner else None
    return round(model.k * 100, 1) if model and model.samples >= 10 else None


def _calibration_attrs(c: AladinCoordinator, _pid: str | None) -> dict[str, Any]:
    learner = c.learner
    if learner is None:
        return {}
    model = learner.model
    shade = []
    if model:
        shade = [
            {"azimut": az, "vyska": el, "propustnost": s, "hodin": model.counts.get((az, el), 0)}
            for (az, el), s in sorted(model.shade.items())
        ]
    return {
        "korekce_zapnuta": c.client.correction is not None,
        "hodin_k_uceni": model.samples if model else 0,
        "jasnych_hodin": model.clear_samples if model else 0,
        "posledni_uceni": learner.last_learned.isoformat() if learner.last_learned else None,
        "chyba": learner.last_error,
        "meteostanice": model.station if model else None,
        "hodin_bez_soc": model.no_soc if model else 0,
        "hodin_se_snehem": model.snow if model else 0,
        "hodin_snih_podle_vyroby": model.snow_lying if model else 0,
        "ranni_ztrata": [
            {
                "typ": RISK_NAMES.get(risk, risk),
                "hodina_po_vychodu": hour + 1,
                "cinitel": factor,
                "hodin": model.morning_counts.get((risk, hour), 0),
            }
            for (risk, hour), factor in sorted(model.morning.items())
        ]
        if model
        else [],
        "stineni_pocet_policek": sum(1 for s in shade if s["propustnost"] < 0.8),
        "mapa_stineni": shade,
    }


LEARNING_SENSORS: tuple[AladinSensorDescription, ...] = (
    AladinSensorDescription(
        key="pv_accuracy",
        translation_key="pv_accuracy",
        value_fn=_accuracy_value,
        attrs_fn=_accuracy_attrs,
        native_unit_of_measurement=PERCENTAGE,
        icon="mdi:target",
    ),
    AladinSensorDescription(
        key="pv_calibration",
        translation_key="pv_calibration",
        value_fn=_calibration_value,
        attrs_fn=_calibration_attrs,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:tune-variant",
    ),
)


def _plane_description(desc: AladinSensorDescription) -> AladinSensorDescription:
    """U plochy ukazovat hodinový rozpis včetně ozáření panelu."""
    if desc.attrs_fn is None:
        return desc
    offset = {"pv_energy_today": 0, "pv_energy_tomorrow": 1, "pv_energy_day_2": 2}[desc.key]
    return replace(desc, attrs_fn=_hourly_attrs(offset, _PLANE_FIELDS))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AladinConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[AladinSensor] = [
        AladinSensor(coordinator, desc) for desc in LOCATION_SENSORS
    ]
    system = coordinator.data.system
    if coordinator.data.has_pv:
        entities += [
            AladinSensor(coordinator, desc) for desc in PV_SENSORS + TOTAL_ONLY_SENSORS
        ]
        if coordinator.learner is not None:
            entities += [AladinSensor(coordinator, desc) for desc in LEARNING_SENSORS]
    async_add_entities(entities)

    if system is None:
        return
    for plane in system.planes:
        async_add_entities(
            [
                AladinSensor(coordinator, _plane_description(desc), plane)
                for desc in PLANE_ONLY_SENSORS + PV_SENSORS
            ],
            config_subentry_id=plane.plane_id,
        )


class AladinSensor(AladinEntity, SensorEntity):
    """Senzor odvozený z předpovědi."""

    entity_description: AladinSensorDescription

    def __init__(
        self,
        coordinator: AladinCoordinator,
        description: AladinSensorDescription,
        plane: PlaneConfig | None = None,
    ) -> None:
        super().__init__(coordinator, plane)
        self.entity_description = description
        self._plane_id = plane.plane_id if plane else None
        owner = self._plane_id or coordinator.config_entry.entry_id
        self._attr_unique_id = f"{owner}_{description.key}"

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator, self._plane_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator, self._plane_id)
