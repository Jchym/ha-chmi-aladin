"""Napojení odhadu výroby FVE na Energy dashboard Home Assistantu."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_solar_forecast(
    hass: HomeAssistant, config_entry_id: str
) -> dict[str, dict[str, float | int]] | None:
    """Vrátí předpověď výroby ve Wh po hodinách (klíč = začátek hodiny)."""
    entry = hass.config_entries.async_get_entry(config_entry_id)
    if entry is None or entry.domain != DOMAIN:
        return None
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or coordinator.data is None or coordinator.data.pv is None:
        return None
    return {
        "wh_hours": {
            point.start.isoformat(): round(point.pv_power or 0)
            for point in coordinator.data.hourly
        }
    }
