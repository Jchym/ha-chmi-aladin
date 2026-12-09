"""Konstanty integrace ČHMÚ Aladin."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "chmi_aladin"
ATTRIBUTION: Final = "Data: ČHMÚ ALADIN přes Open-Meteo.com (CC BY 4.0)"

API_URL: Final = "https://api.open-meteo.com/v1/forecast"
HISTORY_API_URL: Final = "https://historical-forecast-api.open-meteo.com/v1/forecast"
FORECAST_DAYS: Final = 3  # ALADIN pokrývá 3 dny, delší horizont vrací prázdné hodnoty

# Konfigurace (entry.data)
CONF_MODEL: Final = "model"

MODEL_SEAMLESS: Final = "chmi_aladin_seamless"
MODEL_CZ_1KM: Final = "chmi_aladin_cz_1km"
MODEL_CE_2KM: Final = "chmi_aladin_central_europe_2km"
MODELS: Final = [MODEL_SEAMLESS, MODEL_CZ_1KM, MODEL_CE_2KM]
MODEL_NAMES: Final = {
    MODEL_SEAMLESS: "ALADIN Seamless",
    MODEL_CZ_1KM: "ALADIN CZ 1 km",
    MODEL_CE_2KM: "ALADIN Central Europe 2,3 km",
}

# Volby (entry.options)
CONF_UPDATE_INTERVAL: Final = "update_interval"
CONF_INVERTER_KW: Final = "inverter_kw"  # společný střídač pro všechny plochy

# Podzáznam (subentry) = jedna FVE plocha
SUBENTRY_PLANE: Final = "plane"
CONF_ADD_PLANE: Final = "add_plane"

# Parametry plochy (subentry.data); ve verzi 1 byly v entry.options
CONF_PV_ENABLED: Final = "pv_enabled"  # jen pro migraci z verze 1
CONF_TILT: Final = "tilt"
CONF_AZIMUTH: Final = "azimuth"
CONF_KWP: Final = "kwp"
CONF_LOSSES: Final = "losses"
CONF_TEMP_COEFF: Final = "temp_coeff"

DEFAULT_UPDATE_INTERVAL: Final = 30  # minut
MIN_UPDATE_INTERVAL: Final = 10
DEFAULT_TILT: Final = 35
DEFAULT_AZIMUTH: Final = 180  # kompas: 180 = jih
DEFAULT_KWP: Final = 5.0
DEFAULT_LOSSES: Final = 14.0  # %
DEFAULT_INVERTER_KW: Final = 0.0  # 0 = bez omezení
DEFAULT_TEMP_COEFF: Final = -0.37  # %/°C (typický krystalický křemík)

# Samoučení (entry.options)
CONF_ACTUAL_SENSOR: Final = "actual_sensor"  # skutečná výroba (W nebo kWh)
CONF_SOC_SENSOR: Final = "soc_sensor"  # stav baterie (%), volitelné
CONF_RADIATION_SENSOR: Final = "radiation_sensor"  # záření z meteostanice (W/m²), volitelné
CONF_SOC_FULL: Final = "soc_full"  # % – nad touto hodnotou se hodina neučí
CONF_CORRECTION: Final = "correction"  # použít naučenou korekci v předpovědi
DEFAULT_SOC_FULL: Final = 95.0
LEARN_DAYS: Final = 365  # maximální stáří dat pro učení

NOCT: Final = 45.0  # °C, jmenovitá provozní teplota článku

ONE_HOUR: Final = timedelta(hours=1)
PAST_HOURS: Final = 72  # hodin zpět v předpovědi – stav sněhu na panelech
