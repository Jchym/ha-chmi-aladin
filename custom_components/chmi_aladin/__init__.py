"""Integrace ČHMÚ Aladin – předpověď počasí a osvitu (Open-Meteo)."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from types import MappingProxyType
from typing import Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change

from .api import AladinClient, PlaneConfig, PvSystem
from .learner import AladinLearner
from .const import (
    CONF_ACTUAL_SENSOR,
    CONF_AZIMUTH,
    CONF_CORRECTION,
    CONF_INVERTER_KW,
    CONF_KWP,
    CONF_LOSSES,
    CONF_MODEL,
    CONF_PV_ENABLED,
    CONF_TEMP_COEFF,
    CONF_TILT,
    CONF_UPDATE_INTERVAL,
    DEFAULT_AZIMUTH,
    DEFAULT_INVERTER_KW,
    DEFAULT_KWP,
    DEFAULT_LOSSES,
    DEFAULT_TEMP_COEFF,
    DEFAULT_TILT,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MODEL_SEAMLESS,
    SUBENTRY_PLANE,
)
from .coordinator import AladinConfigEntry, AladinCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.WEATHER]
PLANE_KEYS = (CONF_TILT, CONF_AZIMUTH, CONF_KWP, CONF_LOSSES, CONF_TEMP_COEFF)


def plane_from_subentry(subentry: ConfigSubentry) -> PlaneConfig:
    data = subentry.data
    return PlaneConfig(
        plane_id=subentry.subentry_id,
        name=subentry.title,
        tilt=float(data.get(CONF_TILT, DEFAULT_TILT)),
        azimuth=float(data.get(CONF_AZIMUTH, DEFAULT_AZIMUTH)),
        kwp=float(data.get(CONF_KWP, DEFAULT_KWP)),
        losses=float(data.get(CONF_LOSSES, DEFAULT_LOSSES)),
        temp_coeff=float(data.get(CONF_TEMP_COEFF, DEFAULT_TEMP_COEFF)),
    )


def pv_system_from_entry(entry: AladinConfigEntry) -> PvSystem | None:
    planes = tuple(
        plane_from_subentry(sub)
        for sub in entry.subentries.values()
        if sub.subentry_type == SUBENTRY_PLANE
    )
    if not planes:
        return None
    return PvSystem(
        planes=planes,
        inverter_kw=float(entry.options.get(CONF_INVERTER_KW, DEFAULT_INVERTER_KW)),
    )


async def async_setup_entry(hass: HomeAssistant, entry: AladinConfigEntry) -> bool:
    client = AladinClient(
        async_get_clientsession(hass),
        latitude=entry.data[CONF_LATITUDE],
        longitude=entry.data[CONF_LONGITUDE],
        model=entry.data.get(CONF_MODEL, MODEL_SEAMLESS),
        system=pv_system_from_entry(entry),
    )
    interval = timedelta(
        minutes=entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
    )
    coordinator = AladinCoordinator(hass, entry, client, interval)

    learner: AladinLearner | None = None
    if client.system is not None and entry.options.get(CONF_ACTUAL_SENSOR):
        learner = AladinLearner(hass, entry.entry_id, client, dict(entry.options))
        await learner.async_load()
        if entry.options.get(CONF_CORRECTION, True):
            client.correction = learner.model
    coordinator.learner = learner

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Hodnoty „teď“ se mění na přelomu hodin – přepočítat bez nového stahování.
    @callback
    def _hour_tick(_now: datetime) -> None:
        coordinator.async_update_listeners()

    entry.async_on_unload(
        async_track_time_change(hass, _hour_tick, minute=0, second=5)
    )

    if learner is not None:

        async def _async_learn(_now: datetime | None = None) -> None:
            if await learner.async_learn():
                if entry.options.get(CONF_CORRECTION, True):
                    client.correction = learner.model
                await coordinator.async_request_refresh()
            else:
                coordinator.async_update_listeners()

        # Učení na pozadí po startu (první běh projde celou historii) a pak denně.
        entry.async_create_background_task(
            hass, _async_learn(), f"{DOMAIN}_learn_{entry.entry_id}"
        )
        entry.async_on_unload(
            async_track_time_change(hass, _async_learn, hour=1, minute=20, second=0)
        )

        async def _async_snow(_now: datetime | None = None) -> None:
            if coordinator.data and await learner.async_check_snow(coordinator.data):
                await coordinator.async_request_refresh()

        # Hodinové statistiky jsou hotové pár minut po celé hodině.
        entry.async_on_unload(
            async_track_time_change(hass, _async_snow, minute=15, second=0)
        )
    # Změna voleb i přidání/úprava/odebrání plochy -> znovu načíst.
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: AladinConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AladinConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: AladinConfigEntry) -> bool:
    """Verze 1 (jedna plocha v options) -> verze 2 (plochy jako podzáznamy)."""
    if entry.version > 2:
        return False

    if entry.version == 1:
        old: dict[str, Any] = dict(entry.options)
        new_options = {
            CONF_UPDATE_INTERVAL: old.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
            CONF_INVERTER_KW: old.get(CONF_INVERTER_KW, DEFAULT_INVERTER_KW),
        }
        if old.get(CONF_PV_ENABLED):
            plane_data = {k: old[k] for k in PLANE_KEYS if k in old}
            hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(plane_data),
                    subentry_type=SUBENTRY_PLANE,
                    title="FVE",
                    unique_id=None,
                ),
            )
        # Ozáření panelu je nově senzor každé plochy; starý senzor odstranit.
        ent_reg = er.async_get(hass)
        if old_id := ent_reg.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_gti_now"
        ):
            ent_reg.async_remove(old_id)
        hass.config_entries.async_update_entry(entry, options=new_options, version=2)
        _LOGGER.info("Nastavení %s převedeno na verzi 2 (FVE plochy)", entry.title)

    return True
