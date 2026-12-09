"""Společná základní entita."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_MODEL, DOMAIN, MODEL_NAMES, MODEL_SEAMLESS
from .coordinator import AladinCoordinator


class AladinEntity(CoordinatorEntity[AladinCoordinator]):
    """Základ pro entity integrace."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: AladinCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        model = entry.data.get(CONF_MODEL, MODEL_SEAMLESS)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="ČHMÚ / Open-Meteo",
            model=MODEL_NAMES.get(model, model),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://open-meteo.com/en/docs/chmi-api",
        )
