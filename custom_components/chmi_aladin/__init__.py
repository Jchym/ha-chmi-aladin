"""Integrace ČHMÚ Aladin – předpověď počasí a osvitu (Open-Meteo)."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change

from .api import AladinClient, PvConfig
from .const import (
    CONF_AZIMUTH,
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
    MODEL_SEAMLESS,
)
from .coordinator import AladinConfigEntry, AladinCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.WEATHER]


def pv_config_from_options(options: dict) -> PvConfig | None:
    if not options.get(CONF_PV_ENABLED):
        return None
    return PvConfig(
        tilt=float(options.get(CONF_TILT, DEFAULT_TILT)),
        azimuth=float(options.get(CONF_AZIMUTH, DEFAULT_AZIMUTH)),
        kwp=float(options.get(CONF_KWP, DEFAULT_KWP)),
        losses=float(options.get(CONF_LOSSES, DEFAULT_LOSSES)),
        inverter_kw=float(options.get(CONF_INVERTER_KW, DEFAULT_INVERTER_KW)),
        temp_coeff=float(options.get(CONF_TEMP_COEFF, DEFAULT_TEMP_COEFF)),
    )


async def async_setup_entry(hass: HomeAssistant, entry: AladinConfigEntry) -> bool:
    client = AladinClient(
        async_get_clientsession(hass),
        latitude=entry.data[CONF_LATITUDE],
        longitude=entry.data[CONF_LONGITUDE],
        model=entry.data.get(CONF_MODEL, MODEL_SEAMLESS),
        pv=pv_config_from_options(dict(entry.options)),
    )
    interval = timedelta(
        minutes=entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
    )
    coordinator = AladinCoordinator(hass, entry, client, interval)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Hodnoty „teď“ se mění na přelomu hodin – přepočítat bez nového stahování.
    @callback
    def _hour_tick(_now: datetime) -> None:
        coordinator.async_update_listeners()

    entry.async_on_unload(
        async_track_time_change(hass, _hour_tick, minute=0, second=5)
    )
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: AladinConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AladinConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
