"""Senzory osvitu a odhadu výroby FVE."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfIrradiance,
    UnitOfPower,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import HourlyPoint
from .coordinator import AladinConfigEntry, AladinCoordinator
from .entity import AladinEntity

UNIT_KWH_M2 = "kWh/m²"


@dataclass(frozen=True, kw_only=True)
class AladinSensorDescription(SensorEntityDescription):
    value_fn: Callable[[AladinCoordinator], Any]
    attrs_fn: Callable[[AladinCoordinator], dict[str, Any]] | None = None
    pv_only: bool = False


# ---- pomocné funkce -------------------------------------------------------


def _slot_value(offset_hours: int, attr: str) -> Callable[[AladinCoordinator], Any]:
    def _fn(c: AladinCoordinator) -> Any:
        point = c.data.slot_after(dt_util.utcnow(), offset_hours)
        if point is None:
            return None
        value = getattr(point, attr) if attr in ("gti", "pv_power") else point.get(attr)
        return None if value is None else round(value, 1)

    return _fn


def _day_sum(
    offset_days: int, getter: Callable[[HourlyPoint], float | None], scale: float, nd: int
) -> Callable[[AladinCoordinator], float | None]:
    def _fn(c: AladinCoordinator) -> float | None:
        slots = c.slots_for_day(c.local_day(offset_days))
        values = [v for p in slots if (v := getter(p)) is not None]
        if not values:
            return None
        return round(sum(max(v, 0.0) for v in values) * scale, nd)

    return _fn


def _hourly_attrs(
    offset_days: int, fields: dict[str, Callable[[HourlyPoint], Any]]
) -> Callable[[AladinCoordinator], dict[str, Any]]:
    def _fn(c: AladinCoordinator) -> dict[str, Any]:
        day = c.local_day(offset_days)
        rows = []
        for p in c.slots_for_day(day):
            row: dict[str, Any] = {"period_start": dt_util.as_local(p.start).isoformat()}
            for key, getter in fields.items():
                value = getter(p)
                row[key] = None if value is None else round(value, 1)
            rows.append(row)
        return {"date": day.isoformat(), "hourly": rows}

    return _fn


def _peak(offset_days: int) -> tuple[Callable, Callable]:
    def _best(c: AladinCoordinator) -> HourlyPoint | None:
        slots = [p for p in c.slots_for_day(c.local_day(offset_days)) if p.pv_power]
        return max(slots, key=lambda p: p.pv_power, default=None)

    def _power(c: AladinCoordinator) -> float | None:
        best = _best(c)
        return round(best.pv_power) if best else 0

    def _time(c: AladinCoordinator) -> datetime | None:
        best = _best(c)
        return best.start if best else None

    return _power, _time


def _remaining_pv(c: AladinCoordinator) -> float | None:
    value = c.remaining_today("pv_power")
    return None if value is None else round(value / 1000.0, 2)


def _remaining_ghi(c: AladinCoordinator) -> float | None:
    value = c.remaining_today("shortwave_radiation")
    return None if value is None else round(value / 1000.0, 2)


_GHI = lambda p: p.get("shortwave_radiation")  # noqa: E731
_PV = lambda p: p.pv_power  # noqa: E731
_SUN = lambda p: p.get("sunshine_duration")  # noqa: E731

_RAD_FIELDS = {
    "ghi": _GHI,
    "dni": lambda p: p.get("direct_normal_irradiance"),
    "dhi": lambda p: p.get("diffuse_radiation"),
    "cloud_cover": lambda p: p.get("cloud_cover"),
}
_PV_FIELDS = {"pv_wh": _PV, "gti": lambda p: p.gti, "temperature": lambda p: p.get("temperature_2m")}

_peak_today_power, _peak_today_time = _peak(0)
_peak_tomorrow_power, _peak_tomorrow_time = _peak(1)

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

SENSORS: tuple[AladinSensorDescription, ...] = (
    # --- osvit ---
    AladinSensorDescription(key="ghi_now", translation_key="ghi_now", value_fn=_slot_value(0, "shortwave_radiation"), **_IRR),
    AladinSensorDescription(key="ghi_next_hour", translation_key="ghi_next_hour", value_fn=_slot_value(1, "shortwave_radiation"), **_IRR),
    AladinSensorDescription(key="dni_now", translation_key="dni_now", value_fn=_slot_value(0, "direct_normal_irradiance"), entity_registry_enabled_default=False, **_IRR),
    AladinSensorDescription(key="dhi_now", translation_key="dhi_now", value_fn=_slot_value(0, "diffuse_radiation"), entity_registry_enabled_default=False, **_IRR),
    AladinSensorDescription(key="gti_now", translation_key="gti_now", value_fn=_slot_value(0, "gti"), pv_only=True, **_IRR),
    AladinSensorDescription(key="radiation_today", translation_key="radiation_today", value_fn=_day_sum(0, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(0, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="radiation_remaining_today", translation_key="radiation_remaining_today", value_fn=_remaining_ghi, **_KWH_M2),
    AladinSensorDescription(key="radiation_tomorrow", translation_key="radiation_tomorrow", value_fn=_day_sum(1, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(1, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="radiation_day_2", translation_key="radiation_day_2", value_fn=_day_sum(2, _GHI, 0.001, 2), attrs_fn=_hourly_attrs(2, _RAD_FIELDS), **_KWH_M2),
    AladinSensorDescription(key="sunshine_today", translation_key="sunshine_today", value_fn=_day_sum(0, _SUN, 1 / 3600, 1), native_unit_of_measurement=UnitOfTime.HOURS, device_class=SensorDeviceClass.DURATION, icon="mdi:weather-sunny"),
    AladinSensorDescription(key="sunshine_tomorrow", translation_key="sunshine_tomorrow", value_fn=_day_sum(1, _SUN, 1 / 3600, 1), native_unit_of_measurement=UnitOfTime.HOURS, device_class=SensorDeviceClass.DURATION, icon="mdi:weather-sunny"),
    AladinSensorDescription(key="cloud_cover", translation_key="cloud_cover", value_fn=lambda c: c.data.current.get("cloud_cover"), native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT, icon="mdi:weather-cloudy"),
    # --- FVE ---
    AladinSensorDescription(key="pv_power_now", translation_key="pv_power_now", value_fn=_slot_value(0, "pv_power"), pv_only=True, **_PV_POWER),
    AladinSensorDescription(key="pv_power_next_hour", translation_key="pv_power_next_hour", value_fn=_slot_value(1, "pv_power"), pv_only=True, **_PV_POWER),
    AladinSensorDescription(key="pv_energy_today", translation_key="pv_energy_today", value_fn=_day_sum(0, _PV, 0.001, 2), attrs_fn=_hourly_attrs(0, _PV_FIELDS), pv_only=True, **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_remaining_today", translation_key="pv_energy_remaining_today", value_fn=_remaining_pv, pv_only=True, **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_tomorrow", translation_key="pv_energy_tomorrow", value_fn=_day_sum(1, _PV, 0.001, 2), attrs_fn=_hourly_attrs(1, _PV_FIELDS), pv_only=True, **_PV_ENERGY),
    AladinSensorDescription(key="pv_energy_day_2", translation_key="pv_energy_day_2", value_fn=_day_sum(2, _PV, 0.001, 2), attrs_fn=_hourly_attrs(2, _PV_FIELDS), pv_only=True, **_PV_ENERGY),
    AladinSensorDescription(key="pv_peak_power_today", translation_key="pv_peak_power_today", value_fn=_peak_today_power, pv_only=True, native_unit_of_measurement=UnitOfPower.WATT, device_class=SensorDeviceClass.POWER),
    AladinSensorDescription(key="pv_peak_time_today", translation_key="pv_peak_time_today", value_fn=_peak_today_time, pv_only=True, device_class=SensorDeviceClass.TIMESTAMP),
    AladinSensorDescription(key="pv_peak_power_tomorrow", translation_key="pv_peak_power_tomorrow", value_fn=_peak_tomorrow_power, pv_only=True, native_unit_of_measurement=UnitOfPower.WATT, device_class=SensorDeviceClass.POWER),
    AladinSensorDescription(key="pv_peak_time_tomorrow", translation_key="pv_peak_time_tomorrow", value_fn=_peak_tomorrow_time, pv_only=True, device_class=SensorDeviceClass.TIMESTAMP),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AladinConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    has_pv = coordinator.data.pv is not None
    async_add_entities(
        AladinSensor(coordinator, desc)
        for desc in SENSORS
        if has_pv or not desc.pv_only
    )


class AladinSensor(AladinEntity, SensorEntity):
    """Senzor odvozený z předpovědi."""

    entity_description: AladinSensorDescription

    def __init__(
        self, coordinator: AladinCoordinator, description: AladinSensorDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{description.key}"

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
