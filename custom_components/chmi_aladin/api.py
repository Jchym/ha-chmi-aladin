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
class PlaneConfig:
    """Jedna fotovoltaická plocha (string / orientace)."""

    plane_id: str
    name: str
    tilt: float  # 0 = vodorovně, 90 = svisle
    azimuth: float  # kompas: 0 = S, 90 = V, 180 = J, 270 = Z
    kwp: float
    losses: float = 14.0  # % systémové ztráty
    temp_coeff: float = -0.37  # %/°C

    @property
    def om_azimuth(self) -> float:
        """Azimut v konvenci Open-Meteo (0 = J, -90 = V, 90 = Z, ±180 = S)."""
        value = (self.azimuth - 180.0) % 360.0
        return value - 360.0 if value > 180.0 else value

    def power(self, gti: float | None, temperature: float | None) -> float:
        """Odhad průměrného výkonu [W] (bez ořezu střídačem) při ozáření `gti` [W/m²]."""
        if not gti or gti <= 0:
            return 0.0
        power = self.kwp * gti  # kWp * (GTI / 1000 W/m²) * 1000 W/kW
        if temperature is not None:
            t_cell = temperature + gti / 800.0 * (NOCT - 20.0)
            power *= 1.0 + self.temp_coeff / 100.0 * (t_cell - 25.0)
        power *= 1.0 - self.losses / 100.0
        return max(power, 0.0)


@dataclass(frozen=True)
class PvSystem:
    """Celá FVE: plochy a společný střídač."""

    planes: tuple[PlaneConfig, ...]
    inverter_kw: float = 0.0  # 0 = bez omezení


@dataclass
class HourlyPoint:
    """Jedna hodina předpovědi.

    `time` je okamžik platnosti okamžitých veličin (teplota, vítr...).
    Radiace je průměr za předchozí hodinu, tj. za interval <start, time>.
    """

    time: datetime  # UTC
    values: dict[str, Any]
    gti: dict[str, float | None] = field(default_factory=dict)  # plane_id -> W/m²
    pv: dict[str, float] = field(default_factory=dict)  # plane_id -> W (po ořezu)
    pv_total: float | None = None  # W po ořezu střídačem; None = bez FVE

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
    system: PvSystem | None = None

    @property
    def has_pv(self) -> bool:
        return self.system is not None and bool(self.system.planes)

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


def _check(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AladinError("Neočekávaná odpověď API")
    if payload.get("error"):
        raise AladinError(payload.get("reason", "Neznámá chyba API"))
    return payload


def parse_response(
    payload: dict[str, Any],
    system: PvSystem | None = None,
    plane_gti: dict[str, dict[int, float | None]] | None = None,
) -> ForecastData:
    """Převede JSON (timeformat=unixtime) na ForecastData.

    `plane_gti` je pro každou plochu mapování unix čas -> GTI.
    """
    _check(payload)
    plane_gti = plane_gti or {}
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
        system=system,
    )

    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    keys = [k for k in hourly if k != "time"]
    for idx, raw_time in enumerate(times):
        values = {k: hourly[k][idx] for k in keys}
        if values.get("temperature_2m") is None:
            continue  # konec horizontu modelu
        point = HourlyPoint(time=_ts(raw_time), values=values)
        if data.has_pv:
            _compute_pv(point, system, plane_gti, int(raw_time))
        data.hourly.append(point)

    daily = payload.get("daily") or {}
    dtimes = daily.get("time") or []
    dkeys = [k for k in daily if k != "time"]
    for idx, raw_time in enumerate(dtimes):
        values = {k: daily[k][idx] for k in dkeys}
        if values.get("temperature_2m_max") is None:
            continue
        for key in ("sunrise", "sunset"):
            values[key] = _ts(values.get(key))
        utc_start = _ts(raw_time)
        data.daily.append(
            DailyPoint(day=(utc_start + offset).date(), time=utc_start, values=values)
        )
    return data


def _compute_pv(
    point: HourlyPoint,
    system: PvSystem,
    plane_gti: dict[str, dict[int, float | None]],
    unix_time: int,
) -> None:
    """Spočítá výkon ploch a ořízne celkový výkon společným střídačem.

    Při ořezu se výkon jednotlivých ploch poměrně sníží, aby jejich součet
    odpovídal celku.
    """
    temperature = point.get("temperature_2m")
    raw: dict[str, float] = {}
    for plane in system.planes:
        gti = plane_gti.get(plane.plane_id, {}).get(unix_time)
        point.gti[plane.plane_id] = gti
        raw[plane.plane_id] = plane.power(gti, temperature)
    total = sum(raw.values())
    limit = system.inverter_kw * 1000.0
    scale = limit / total if limit > 0 and total > limit else 1.0
    point.pv = {pid: value * scale for pid, value in raw.items()}
    point.pv_total = total * scale


class AladinClient:
    """Asynchronní klient Open-Meteo / ČHMÚ ALADIN."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        latitude: float,
        longitude: float,
        model: str,
        system: PvSystem | None = None,
    ) -> None:
        self._session = session
        self.latitude = latitude
        self.longitude = longitude
        self.model = model
        self.system = system

    def _base_params(self) -> dict[str, str]:
        return {
            "latitude": f"{self.latitude:.5f}",
            "longitude": f"{self.longitude:.5f}",
            "models": self.model,
            "timezone": "auto",
            "timeformat": "unixtime",
            "forecast_days": str(FORECAST_DAYS),
        }

    def build_params(self) -> dict[str, str]:
        """Parametry hlavního dotazu (počasí a horizontální ozáření)."""
        return {
            **self._base_params(),
            "current": ",".join(CURRENT_VARS),
            "hourly": ",".join(HOURLY_VARS),
            "daily": ",".join(DAILY_VARS),
        }

    def build_plane_params(self, plane: PlaneConfig) -> dict[str, str]:
        """Parametry dotazu na ozáření nakloněné plochy."""
        return {
            **self._base_params(),
            "hourly": "global_tilted_irradiance",
            "tilt": f"{plane.tilt:g}",
            "azimuth": f"{plane.om_azimuth:g}",
        }

    async def _fetch(self, params: dict[str, str]) -> dict[str, Any]:
        try:
            async with asyncio.timeout(30):
                resp = await self._session.get(API_URL, params=params)
                payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise AladinError(f"Chyba spojení s Open-Meteo: {err}") from err
        if resp.status != 200:
            reason = payload.get("reason") if isinstance(payload, dict) else None
            raise AladinError(f"HTTP {resp.status}: {reason or 'neznámá chyba'}")
        return _check(payload)

    async def async_get_forecast(self) -> ForecastData:
        planes = self.system.planes if self.system else ()
        results = await asyncio.gather(
            self._fetch(self.build_params()),
            *(self._fetch(self.build_plane_params(p)) for p in planes),
        )
        plane_gti: dict[str, dict[int, float | None]] = {}
        for plane, payload in zip(planes, results[1:]):
            hourly = payload.get("hourly") or {}
            plane_gti[plane.plane_id] = dict(
                zip(hourly.get("time") or [], hourly.get("global_tilted_irradiance") or [])
            )
        return parse_response(results[0], self.system, plane_gti)
