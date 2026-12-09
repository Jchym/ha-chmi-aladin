"""DataUpdateCoordinator pro ČHMÚ Aladin."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import AladinClient, AladinError, ForecastData, HourlyPoint
from .const import DOMAIN

if TYPE_CHECKING:
    from .learner import AladinLearner

_LOGGER = logging.getLogger(__name__)

type AladinConfigEntry = ConfigEntry[AladinCoordinator]


class AladinCoordinator(DataUpdateCoordinator[ForecastData]):
    """Stahuje předpověď a poskytuje pomocné výpočty pro entity."""

    config_entry: AladinConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AladinConfigEntry,
        client: AladinClient,
        update_interval: timedelta,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self.client = client
        self.learner: AladinLearner | None = None

    async def _async_update_data(self) -> ForecastData:
        try:
            return await self.client.async_get_forecast()
        except AladinError as err:
            raise UpdateFailed(str(err)) from err

    # ---- pomocné výpočty -------------------------------------------------

    @staticmethod
    def local_day(offset_days: int = 0) -> date:
        return (dt_util.now() + timedelta(days=offset_days)).date()

    def slots_for_day(self, day: date) -> list[HourlyPoint]:
        """Hodinové intervaly, jejichž začátek spadá do místního dne `day`."""
        return [p for p in self.data.hourly if dt_util.as_local(p.start).date() == day]

    def remaining_today(
        self, getter: Callable[[HourlyPoint], float | None], now: datetime | None = None
    ) -> float:
        """Zbývající součet hodinové veličiny (Wh) od teď do konce dne."""
        now = now or dt_util.utcnow()
        today = dt_util.as_local(now).date()
        total = 0.0
        for point in self.slots_for_day(today):
            value = getter(point)
            if value is None:
                continue
            if point.start >= now:
                total += value
            elif point.end > now:
                total += value * (point.end - now).total_seconds() / 3600.0
        return total
