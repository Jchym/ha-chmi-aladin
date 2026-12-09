"""Config flow pro ČHMÚ Aladin (lokalita + FVE plochy jako podzáznamy)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AladinClient, AladinError
from .const import (
    CONF_ADD_PLANE,
    CONF_AZIMUTH,
    CONF_INVERTER_KW,
    CONF_KWP,
    CONF_LOSSES,
    CONF_MODEL,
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
    SUBENTRY_PLANE,
)

PLANE_KEYS = (CONF_TILT, CONF_AZIMUTH, CONF_KWP, CONF_LOSSES, CONF_TEMP_COEFF)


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


def _plane_schema(defaults: dict[str, Any], name: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=name): str,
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
                CONF_TEMP_COEFF,
                default=defaults.get(CONF_TEMP_COEFF, DEFAULT_TEMP_COEFF),
            ): _num(-1, 0, 0.01, "%/°C"),
        }
    )


def _inverter_field(default: float) -> dict:
    return {vol.Required(CONF_INVERTER_KW, default=default): _num(0, 1000, 0.1, "kW")}


def _split_plane(user_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return user_input[CONF_NAME], {k: user_input[k] for k in PLANE_KEYS}


class AladinConfigFlow(ConfigFlow, domain=DOMAIN):
    """Průvodce přidáním integrace."""

    VERSION = 2

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._title: str = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AladinOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_PLANE: PlaneSubentryFlow}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            lat = float(user_input[CONF_LOCATION][CONF_LATITUDE])
            lon = float(user_input[CONF_LOCATION][CONF_LONGITUDE])
            await self.async_set_unique_id(f"{lat:.4f}_{lon:.4f}")
            self._abort_if_unique_id_configured()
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
                if user_input[CONF_ADD_PLANE]:
                    return await self.async_step_plane()
                return self._create(None)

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
                vol.Required(CONF_ADD_PLANE, default=True): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_plane(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """První FVE plocha + společný střídač (další plochy se přidají později)."""
        if user_input is not None:
            return self._create(user_input)
        schema = _plane_schema({}, "FVE").extend(_inverter_field(DEFAULT_INVERTER_KW))
        return self.async_show_form(step_id="plane", data_schema=schema)

    @callback
    def _create(self, plane_input: dict[str, Any] | None) -> ConfigFlowResult:
        options = {
            CONF_UPDATE_INTERVAL: DEFAULT_UPDATE_INTERVAL,
            CONF_INVERTER_KW: DEFAULT_INVERTER_KW,
        }
        subentries: list[ConfigSubentryData] = []
        if plane_input is not None:
            options[CONF_INVERTER_KW] = plane_input[CONF_INVERTER_KW]
            name, plane = _split_plane(plane_input)
            subentries.append(
                ConfigSubentryData(
                    data=plane, subentry_type=SUBENTRY_PLANE, title=name, unique_id=None
                )
            )
        return self.async_create_entry(
            title=self._title, data=self._data, options=options, subentries=subentries
        )


class PlaneSubentryFlow(ConfigSubentryFlow):
    """Přidání a úprava FVE plochy."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        if user_input is not None:
            name, plane = _split_plane(user_input)
            return self.async_create_entry(title=name, data=plane)
        count = sum(
            1
            for s in self._get_entry().subentries.values()
            if s.subentry_type == SUBENTRY_PLANE
        )
        return self.async_show_form(
            step_id="user", data_schema=_plane_schema({}, f"FVE {count + 1}")
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            name, plane = _split_plane(user_input)
            return self.async_update_and_abort(
                self._get_entry(), subentry, title=name, data=plane
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_plane_schema(dict(subentry.data), subentry.title),
        )


class AladinOptionsFlow(OptionsFlow):
    """Úprava nastavení (interval, společný střídač)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={**self.config_entry.options, **user_input})

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_UPDATE_INTERVAL,
                    default=opts.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
                ): _num(MIN_UPDATE_INTERVAL, 360, 1, "min"),
                **_inverter_field(opts.get(CONF_INVERTER_KW, DEFAULT_INVERTER_KW)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
