"""Entita počasí s hodinovou a denní předpovědí."""

from __future__ import annotations

from typing import Any

from homeassistant.components.weather import (
    ATTR_CONDITION_CLEAR_NIGHT,
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_LIGHTNING_RAINY,
    ATTR_CONDITION_PARTLYCLOUDY,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SNOWY_RAINY,
    ATTR_CONDITION_SUNNY,
    Forecast,
    SingleCoordinatorWeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.const import (
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import ONE_HOUR
from .coordinator import AladinConfigEntry, AladinCoordinator
from .entity import AladinEntity

WMO_TO_CONDITION: dict[int, str] = {}
for _cond, _codes in {
    ATTR_CONDITION_SUNNY: (0, 1),
    ATTR_CONDITION_PARTLYCLOUDY: (2,),
    ATTR_CONDITION_CLOUDY: (3,),
    ATTR_CONDITION_FOG: (45, 48),
    ATTR_CONDITION_RAINY: (51, 53, 55, 61, 63, 80, 81),
    ATTR_CONDITION_POURING: (65, 82),
    ATTR_CONDITION_SNOWY_RAINY: (56, 57, 66, 67),
    ATTR_CONDITION_SNOWY: (71, 73, 75, 77, 85, 86),
    ATTR_CONDITION_LIGHTNING_RAINY: (95, 96, 99),
}.items():
    for _code in _codes:
        WMO_TO_CONDITION[_code] = _cond


def wmo_condition(code: Any, is_day: Any = 1) -> str | None:
    if code is None:
        return None
    cond = WMO_TO_CONDITION.get(int(code))
    if cond == ATTR_CONDITION_SUNNY and is_day == 0:
        return ATTR_CONDITION_CLEAR_NIGHT
    return cond


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AladinConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([AladinWeather(entry.runtime_data)])


class AladinWeather(AladinEntity, SingleCoordinatorWeatherEntity[AladinCoordinator]):
    """Počasí z modelu ALADIN."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_native_visibility_unit = UnitOfLength.KILOMETERS
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_HOURLY | WeatherEntityFeature.FORECAST_DAILY
    )

    def __init__(self, coordinator: AladinCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_weather"

    @property
    def _cur(self) -> dict[str, Any]:
        return self.coordinator.data.current

    @property
    def condition(self) -> str | None:
        return wmo_condition(self._cur.get("weather_code"), self._cur.get("is_day"))

    @property
    def native_temperature(self) -> float | None:
        return self._cur.get("temperature_2m")

    @property
    def native_apparent_temperature(self) -> float | None:
        return self._cur.get("apparent_temperature")

    @property
    def native_dew_point(self) -> float | None:
        return self._cur.get("dew_point_2m")

    @property
    def humidity(self) -> float | None:
        return self._cur.get("relative_humidity_2m")

    @property
    def native_pressure(self) -> float | None:
        return self._cur.get("pressure_msl")

    @property
    def cloud_coverage(self) -> float | None:
        return self._cur.get("cloud_cover")

    @property
    def native_visibility(self) -> float | None:
        vis = self._cur.get("visibility")
        return None if vis is None else round(vis / 1000.0, 1)

    @property
    def native_wind_speed(self) -> float | None:
        return self._cur.get("wind_speed_10m")

    @property
    def native_wind_gust_speed(self) -> float | None:
        return self._cur.get("wind_gusts_10m")

    @property
    def wind_bearing(self) -> float | None:
        return self._cur.get("wind_direction_10m")

    @callback
    def _async_forecast_hourly(self) -> list[Forecast] | None:
        start = dt_util.utcnow() - ONE_HOUR
        result: list[Forecast] = []
        for p in self.coordinator.data.hourly:
            if p.time < start:
                continue
            item = Forecast(
                datetime=p.time.isoformat(),
                condition=wmo_condition(p.get("weather_code"), p.get("is_day")),
                native_temperature=p.get("temperature_2m"),
                native_apparent_temperature=p.get("apparent_temperature"),
                native_dew_point=p.get("dew_point_2m"),
                humidity=p.get("relative_humidity_2m"),
                native_precipitation=p.get("precipitation"),
                precipitation_probability=p.get("precipitation_probability"),
                native_pressure=p.get("pressure_msl"),
                cloud_coverage=p.get("cloud_cover"),
                native_wind_speed=p.get("wind_speed_10m"),
                native_wind_gust_speed=p.get("wind_gusts_10m"),
                wind_bearing=p.get("wind_direction_10m"),
            )
            result.append(item)
        return result

    @callback
    def _async_forecast_daily(self) -> list[Forecast] | None:
        today = dt_util.now().date()
        return [
            Forecast(
                datetime=d.time.isoformat(),
                condition=wmo_condition(d.get("weather_code")),
                native_temperature=d.get("temperature_2m_max"),
                native_templow=d.get("temperature_2m_min"),
                native_precipitation=d.get("precipitation_sum"),
                precipitation_probability=d.get("precipitation_probability_max"),
                native_wind_speed=d.get("wind_speed_10m_max"),
                native_wind_gust_speed=d.get("wind_gusts_10m_max"),
                wind_bearing=d.get("wind_direction_10m_dominant"),
            )
            for d in self.coordinator.data.daily
            if d.day >= today
        ]
