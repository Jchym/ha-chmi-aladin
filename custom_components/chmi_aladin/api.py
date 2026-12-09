"""Klient Open-Meteo pro model ČHMÚ ALADIN a výpočet výroby FVE.

Modul nezávisí na Home Assistantu (kromě aiohttp), aby šel testovat samostatně.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import aiohttp

from .const import API_URL, FORECAST_DAYS, NOCT, ONE_HOUR

HOURLY_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "apparent_temperature",
    "precipitation_probability",
    "precipitation",
    "weather_code",
    "pressure_msl",
    "cloud_cover",
    "visibility",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "is_day",
    "shortwave_radiation",
    "direct_radiation",
    "diffuse_radiation",
    "direct_normal_irradiance",
    "sunshine_duration",
]
CURRENT_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "apparent_temperature",
    "is_day",
    "precipitation",
    "weather_code",
    "cloud_cover",
    "pressure_msl",
    "visibility",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
]
DAILY_VARS = [
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_sum",
    "precipitation_probability_max",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "wind_direction_10m_dominant",
    "shortwave_radiation_sum",
    "sunshine_duration",
    "sunrise",
    "sunset",
]


class AladinError(Exception):
    """Chyba při komunikaci s API."""


@dataclass(frozen=True)
class PvConfig:
    """Parametry fotovoltaické plochy."""

    tilt: float  # 0 = vodorovně, 90 = svisle
    azimuth: float  # kompas: 0 = S, 90 = V, 180 = J, 270 = Z
    kwp: float
    losses: float = 14.0  # % systémové ztráty
    inverter_kw: float = 0.0  # 0 = bez omezení
    temp_coeff: float = -0.37  # %/°C

    @property
    def om_azimuth(self) -> float:
        """Azimut v konvenci Open-Meteo (0 = J, -90 = V, 90 = Z, ±180 = S)."""
        value = (self.azimuth - 180.0) % 360.0
        return value - 360.0 if value > 180.0 else value

    def power(self, gti: float | None, temperature: float | None) -> float:
        """Odhad průměrného AC výkonu [W] při ozáření panelu `gti` [W/m²]."""
        if not gti or gti <= 0:
            return 0.0
        power = self.kwp * gti  # kWp * (GTI / 1000 W/m²) * 1000 W/kW
        if temperature is not None:
            t_cell = temperature + gti / 800.0 * (NOCT - 20.0)
            power *= 1.0 + self.temp_coeff / 100.0 * (t_cell - 25.0)
        power *= 1.0 - self.losses / 100.0
        if self.inverter_kw > 0:
            power = min(power, self.inverter_kw * 1000.0)
        return max(power, 0.0)


@dataclass
class HourlyPoint:
    """Jedna hodina předpovědi.

    `time` je okamžik platnosti okamžitých veličin (teplota, vítr...).
    Radiace je průměr za předchozí hodinu, tj. za interval <start, time>.
    """

    time: datetime  # UTC
    values: dict[str, Any]
    gti: float | None = None
    pv_power: float | None = None  # W průměr = Wh za hodinu

    @property
    def start(self) -> datetime:
        return self.time - ONE_HOUR

    @property
    def end(self) -> datetime:
        return self.time

    def get(self, key: str) -> Any:
        return self.values.get(key)


@dataclass
class DailyPoint:
    """Jeden den předpovědi."""

    day: date  # místní datum podle polohy
    time: datetime  # UTC začátek dne
    values: dict[str, Any]

    def get(self, key: str) -> Any:
        return self.values.get(key)


@dataclass
class ForecastData:
    """Zpracovaná odpověď API."""

    latitude: float
    longitude: float
    elevation: float | None
    current: dict[str, Any]
    current_time: datetime | None
    hourly: list[HourlyPoint] = field(default_factory=list)
    daily: list[DailyPoint] = field(default_factory=list)
    pv: PvConfig | None = None

    def slot_at(self, moment: datetime) -> HourlyPoint | None:
        """Hodinový interval, do kterého spadá `moment` (start < moment <= end)."""
        for point in self.hourly:
            if point.start < moment <= point.end:
                return point
        return None

    def slot_after(self, moment: datetime, hours: int = 1) -> HourlyPoint | None:
        return self.slot_at(moment + timedelta(hours=hours))


def _ts(value: Any) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def parse_response(payload: dict[str, Any], pv: PvConfig | None) -> ForecastData:
    """Převede JSON (timeformat=unixtime) na ForecastData."""
    if payload.get("error"):
        raise AladinError(payload.get("reason", "Neznámá chyba API"))

    offset = timedelta(seconds=int(payload.get("utc_offset_seconds", 0)))
    current = dict(payload.get("current") or {})
    current_time = _ts(current.pop("time", None))
    current.pop("interval", None)

    data = ForecastData(
        latitude=payload.get("latitude"),
        longitude=payload.get("longitude"),
        elevation=payload.get("elevation"),
        current=current,
        current_time=current_time,
        pv=pv,
    )

    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    keys = [k for k in hourly if k != "time"]
    for idx, raw_time in enumerate(times):
        values = {k: hourly[k][idx] for k in keys}
        gti = values.pop("global_tilted_irradiance", None)
        point = HourlyPoint(time=_ts(raw_time), values=values, gti=gti)
        if pv is not None:
            point.pv_power = pv.power(gti, values.get("temperature_2m"))
        data.hourly.append(point)

    daily = payload.get("daily") or {}
    dtimes = daily.get("time") or []
    dkeys = [k for k in daily if k != "time"]
    for idx, raw_time in enumerate(dtimes):
        values = {k: daily[k][idx] for k in dkeys}
        for key in ("sunrise", "sunset"):
            values[key] = _ts(values.get(key))
        utc_start = _ts(raw_time)
        data.daily.append(
            DailyPoint(day=(utc_start + offset).date(), time=utc_start, values=values)
        )

    # Hodiny bez dat (konec horizontu modelu) vynecháme.
    data.hourly = [p for p in data.hourly if p.get("temperature_2m") is not None]
    data.daily = [d for d in data.daily if d.get("temperature_2m_max") is not None]
    return data


class AladinClient:
    """Asynchronní klient Open-Meteo / ČHMÚ ALADIN."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        latitude: float,
        longitude: float,
        model: str,
        pv: PvConfig | None = None,
    ) -> None:
        self._session = session
        self.latitude = latitude
        self.longitude = longitude
        self.model = model
        self.pv = pv

    def build_params(self) -> dict[str, str]:
        hourly = list(HOURLY_VARS)
        params = {
            "latitude": f"{self.latitude:.5f}",
            "longitude": f"{self.longitude:.5f}",
            "models": self.model,
            "timezone": "auto",
            "timeformat": "unixtime",
            "forecast_days": str(FORECAST_DAYS),
            "current": ",".join(CURRENT_VARS),
            "daily": ",".join(DAILY_VARS),
        }
        if self.pv is not None:
            hourly.append("global_tilted_irradiance")
            params["tilt"] = f"{self.pv.tilt:g}"
            params["azimuth"] = f"{self.pv.om_azimuth:g}"
        params["hourly"] = ",".join(hourly)
        return params

    async def async_get_forecast(self) -> ForecastData:
        try:
            async with asyncio.timeout(30):
                resp = await self._session.get(API_URL, params=self.build_params())
                payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise AladinError(f"Chyba spojení s Open-Meteo: {err}") from err
        if resp.status != 200:
            reason = payload.get("reason") if isinstance(payload, dict) else None
            raise AladinError(f"HTTP {resp.status}: {reason or 'neznámá chyba'}")
        return parse_response(payload, self.pv)
