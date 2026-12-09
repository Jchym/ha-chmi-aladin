"""Binární senzor: sníh na panelech FVE."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import HourlyPoint
from .coordinator import AladinConfigEntry, AladinCoordinator
from .entity import AladinEntity

SNOW_ON = 0.5  # pokrytí, od kterého je „sníh na panelech“
SNOW_CLEAR = 0.1  # pokrytí, pod kterým jsou panely „čisté“


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AladinConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.data.has_pv:
        async_add_entities([AladinSnowSensor(coordinator)])


class AladinSnowSensor(AladinEntity, BinarySensorEntity):
    """Leží na panelech sníh? (model ze sněžení a teploty, opravený podle výroby)."""

    _attr_translation_key = "snow_on_panels"

    def __init__(self, coordinator: AladinCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_snow_on_panels"

    def _now(self) -> HourlyPoint | None:
        return self.coordinator.data.slot_at(dt_util.utcnow())

    @property
    def is_on(self) -> bool | None:
        point = self._now()
        return None if point is None else point.snow_total >= SNOW_ON

    @property
    def icon(self) -> str:
        return "mdi:snowflake-alert" if self.is_on else "mdi:snowflake-off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        now = dt_util.utcnow()
        point = self._now()
        coverage = point.snow_total if point else 0.0
        clear_at: datetime | None = None
        if coverage >= SNOW_CLEAR:
            clear_at = next(
                (p.start for p in data.hourly if p.start > now and p.snow_total < SNOW_CLEAR),
                None,
            )
        next_snow = next(
            (
                p.start
                for p in data.hourly
                if p.start > now and p.snow_total >= SNOW_ON and coverage < SNOW_ON
            ),
            None,
        )
        override = self.coordinator.client.snow_override
        return {
            "pokryti": round(coverage * 100),
            "predpokladane_ocisteni": (
                dt_util.as_local(clear_at).isoformat() if clear_at else None
            ),
            "zasnezeni_ocekavano": (
                dt_util.as_local(next_snow).isoformat() if next_snow else None
            ),
            "oprava_podle_vyroby": (
                {
                    "hodina": dt_util.as_local(
                        dt_util.utc_from_timestamp(override[0])
                    ).isoformat(),
                    "stav": "sníh leží" if override[1] >= SNOW_ON else "čisté panely",
                }
                if override
                else None
            ),
        }
