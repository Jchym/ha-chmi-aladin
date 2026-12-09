"""Config flow pro ČHMÚ Aladin."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AladinClient, AladinError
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
    DOMAIN,
    MIN_UPDATE_INTERVAL,
    MODEL_SEAMLESS,
    MODELS,
)


def _num(min_v: float, max_v: float, step: float, unit: str | None = None):
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=min_v,
            max=max_v,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _pv_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_TILT, default=defaults.get(CONF_TILT, DEFAULT_TILT)
            ): _num(0, 90, 1, "°"),
            vol.Required(
                CONF_AZIMUTH, default=defaults.get(CONF_AZIMUTH, DEFAULT_AZIMUTH)
            ): _num(0, 360, 1, "°"),
            vol.Required(CONF_KWP, default=defaults.get(CONF_KWP, DEFAULT_KWP)): _num(
                0.1, 1000, 0.01, "kWp"
            ),
            vol.Required(
                CONF_LOSSES, default=defaults.get(CONF_LOSSES, DEFAULT_LOSSES)
            ): _num(0, 50, 0.5, "%"),
            vol.Required(
                CONF_INVERTER_KW,
                default=defaults.get(CONF_INVERTER_KW, DEFAULT_INVERTER_KW),
            ): _num(0, 1000, 0.1, "kW"),
            vol.Required(
                CONF_TEMP_COEFF,
                default=defaults.get(CONF_TEMP_COEFF, DEFAULT_TEMP_COEFF),
            ): _num(-1, 0, 0.01, "%/°C"),
        }
    )


class AladinConfigFlow(ConfigFlow, domain=DOMAIN):
    """Průvodce přidáním integrace."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._title: str = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AladinOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            lat = float(user_input[CONF_LOCATION][CONF_LATITUDE])
            lon = float(user_input[CONF_LOCATION][CONF_LONGITUDE])
            client = AladinClient(
                async_get_clientsession(self.hass), lat, lon, user_input[CONF_MODEL]
            )
            try:
                data = await client.async_get_forecast()
            except AladinError:
                errors["base"] = "cannot_connect"
            else:
                if not data.hourly:
                    errors["base"] = "no_data"
            if not errors:
                self._data = {
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                    CONF_MODEL: user_input[CONF_MODEL],
                }
                self._title = user_input[CONF_NAME]
                if user_input[CONF_PV_ENABLED]:
                    return await self.async_step_pv()
                await self._async_set_uid(None)
                return self.async_create_entry(
                    title=self._title,
                    data=self._data,
                    options={
                        CONF_PV_ENABLED: False,
                        CONF_UPDATE_INTERVAL: DEFAULT_UPDATE_INTERVAL,
                    },
                )

        home = {
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
        }
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=self.hass.config.location_name or "Domov"
                ): str,
                vol.Required(CONF_LOCATION, default=home): selector.LocationSelector(
                    selector.LocationSelectorConfig(radius=False)
                ),
                vol.Required(CONF_MODEL, default=MODEL_SEAMLESS): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=MODELS, translation_key="model"
                    )
                ),
                vol.Required(CONF_PV_ENABLED, default=True): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_pv(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            await self._async_set_uid(user_input)
            return self.async_create_entry(
                title=self._title,
                data=self._data,
                options={
                    CONF_PV_ENABLED: True,
                    CONF_UPDATE_INTERVAL: DEFAULT_UPDATE_INTERVAL,
                    **user_input,
                },
            )
        return self.async_show_form(step_id="pv", data_schema=_pv_schema({}))

    async def _async_set_uid(self, pv: dict[str, Any] | None) -> None:
        uid = f"{self._data[CONF_LATITUDE]:.4f}_{self._data[CONF_LONGITUDE]:.4f}"
        if pv:
            uid += f"_{pv[CONF_TILT]:g}_{pv[CONF_AZIMUTH]:g}"
        await self.async_set_unique_id(uid)
        self._abort_if_unique_id_configured()


class AladinOptionsFlow(OptionsFlow):
    """Úprava nastavení (interval, FVE)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._opts = {**self.config_entry.options, **user_input}
            if user_input[CONF_PV_ENABLED]:
                return await self.async_step_pv()
            return self.async_create_entry(data=self._opts)

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_UPDATE_INTERVAL,
                    default=opts.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
                ): _num(MIN_UPDATE_INTERVAL, 360, 1, "min"),
                vol.Required(
                    CONF_PV_ENABLED, default=opts.get(CONF_PV_ENABLED, False)
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_pv(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={**self._opts, **user_input})
        return self.async_show_form(
            step_id="pv", data_schema=_pv_schema(dict(self.config_entry.options))
        )
