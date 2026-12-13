"""Samoučení v Home Assistantu: sběr dat ze statistik a údržba modelu."""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Any

from homeassistant.const import UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import AladinClient, AladinError, ForecastData
from .const import (
    CONF_ACTUAL_SENSOR,
    CONF_RADIATION_SENSOR,
    CONF_SOC_FULL,
    CONF_SOC_SENSOR,
    DEFAULT_SOC_FULL,
    DOMAIN,
    LEARN_DAYS,
)
from .learning import (
    MODEL_VERSION,
    SNOW_RECENT_HOURS,
    Sample,
    ShadingModel,
    accuracy,
    fit,
    snow_check,
)

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
POWER_UNITS = {u.value for u in UnitOfPower}
ENERGY_UNITS = {u.value for u in UnitOfEnergy}


class AladinLearner:
    """Sbírá skutečnou výrobu ze statistik HA, páruje ji s daty modelu
    a učí korekci předpovědi."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: AladinClient,
        options: dict[str, Any],
    ) -> None:
        self.hass = hass
        self.client = client
        self.actual_sensor: str = options[CONF_ACTUAL_SENSOR]
        self.soc_sensor: str | None = options.get(CONF_SOC_SENSOR) or None
        self.radiation_sensor: str | None = options.get(CONF_RADIATION_SENSOR) or None
        self.require_soc: bool = self.soc_sensor is not None
        self.soc_full: float = float(options.get(CONF_SOC_FULL, DEFAULT_SOC_FULL))
        system = client.system
        self.clip_wh: float | None = (
            system.inverter_kw * 1000.0 if system and system.inverter_kw > 0 else None
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORE_VERSION, f"{DOMAIN}.{entry_id}.learning"
        )
        self.samples: dict[int, Sample] = {}
        self.model: ShadingModel | None = None
        self.last_learned: datetime | None = None
        self.last_error: str | None = None
        self.acc_7: dict[str, Any] | None = None
        self.acc_30: dict[str, Any] | None = None

    # ---- konfigurace a úložiště ------------------------------------------

    def _signature(self) -> str:
        """Změní-li se cokoli, co ovlivňuje uložené vzorky, začne se znovu."""
        system = self.client.system
        planes = sorted(
            (p.tilt, p.azimuth, p.kwp, p.losses, p.temp_coeff)
            for p in (system.planes if system else ())
        )
        raw = json.dumps(
            [MODEL_VERSION, self.actual_sensor, self.soc_sensor, self.radiation_sensor,
             self.client.model,
             round(self.client.latitude, 4), round(self.client.longitude, 4), planes]
        )
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if not data or data.get("signature") != self._signature():
            if data:
                _LOGGER.info("Změnilo se nastavení FVE nebo senzorů, učení začíná znovu")
            return
        self.samples = {row[0]: Sample.from_list(row) for row in data.get("samples", [])}
        if data.get("model"):
            self.model = ShadingModel.from_dict(data["model"])
        if data.get("last_learned"):
            self.last_learned = dt_util.parse_datetime(data["last_learned"])
        self._update_accuracy()

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "signature": self._signature(),
                "samples": [s.to_list() for s in sorted(self.samples.values(), key=lambda s: s.start)],
                "model": self.model.to_dict() if self.model else None,
                "last_learned": self.last_learned.isoformat() if self.last_learned else None,
            }
        )

    # ---- sníh podle skutečné výroby ---------------------------------------

    async def async_check_snow(self, data: ForecastData) -> bool:
        """Porovná poslední hodiny výroby s předpovědí a opraví stav sněhu.

        Vrací True, pokud se oprava změnila (je třeba přepočítat předpověď).
        """
        now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        start = now - timedelta(hours=4)
        try:
            actual = await self._async_actual_by_hour(start, now)
            soc = await self._async_soc_by_hour(start, now) if self.soc_sensor else {}
        except (ValueError, KeyError) as err:
            _LOGGER.debug("Kontrola sněhu: %s", err)
            return False
        new = snow_check(
            data.hourly, actual, soc, self.soc_full, self.require_soc,
            self.client.snow_override, int(now.timestamp()),
        )
        if new == self.client.snow_override:
            return False
        _LOGGER.info("Sníh na panelech podle výroby: %s", new)
        self.client.snow_override = new
        return True

    # ---- učení -----------------------------------------------------------

    async def async_learn(self) -> bool:
        """Doplní nové hodiny a přeučí model. Vrací True, pokud se model změnil."""
        now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        oldest = now - timedelta(days=LEARN_DAYS)
        start = (
            datetime.fromtimestamp(max(self.samples), tz=dt_util.UTC) + timedelta(hours=1)
            if self.samples
            else oldest
        )
        try:
            if start < now - timedelta(hours=2):
                await self._async_collect(start, now)
        except (AladinError, ValueError, KeyError) as err:
            self.last_error = str(err)
            _LOGGER.warning("Učení FVE: nepodařilo se načíst data: %s", err)
            return False

        cutoff = int(oldest.timestamp())
        self.samples = {t: s for t, s in self.samples.items() if t >= cutoff}
        self.model = fit(
            list(self.samples.values()), self.soc_full, self.clip_wh, self.require_soc
        )
        self.last_learned = dt_util.utcnow()
        self.last_error = None
        self._update_accuracy()
        await self._async_save()
        _LOGGER.info(
            "Učení FVE: %d vzorků (%d jasných), kalibrace %.2f, políček stínu %d",
            self.model.samples, self.model.clear_samples, self.model.k, len(self.model.shade),
        )
        return True

    def _update_accuracy(self) -> None:
        now = dt_util.utcnow()
        self.acc_7 = accuracy(
            list(self.samples.values()), self.model,
            int((now - timedelta(days=7)).timestamp()), self.soc_full, self.clip_wh,
            self.require_soc,
        )
        self.acc_30 = accuracy(
            list(self.samples.values()), self.model,
            int((now - timedelta(days=30)).timestamp()), self.soc_full, self.clip_wh,
            self.require_soc,
        )

    async def _async_collect(self, start: datetime, end: datetime) -> None:
        actual = await self._async_actual_by_hour(start, end)
        if not actual:
            _LOGGER.debug("Učení FVE: senzor %s nemá statistiky v období", self.actual_sensor)
            return
        first = datetime.fromtimestamp(min(actual), tz=dt_util.UTC)
        soc = await self._async_soc_by_hour(first, end) if self.soc_sensor else {}
        ghi_meas = (
            await self._async_mean_by_hour(self.radiation_sensor, first, end)
            if self.radiation_sensor
            else {}
        )

        history = await self.client.async_get_history(
            dt_util.as_local(first).date() - timedelta(days=3),
            dt_util.as_local(end).date(),
        )
        # sněžení za posledních 72 h ke každé hodině (pro „sníh podle výroby“)
        snow72: dict[int, float] = {}
        window: list[tuple[int, float]] = []
        total = 0.0
        for point in sorted(history, key=lambda p: p.start):
            key = int(point.start.timestamp())
            fall = point.get("snowfall") or 0.0
            window.append((key, fall))
            total += fall
            while window and window[0][0] <= key - SNOW_RECENT_HOURS * 3600:
                total -= window.pop(0)[1]
            snow72[key] = max(total, 0.0)
        added = 0
        for point in history:
            key = int(point.start.timestamp())
            wh = actual.get(key)
            if wh is None or point.pv_raw_total is None or point.sun_el <= 0:
                continue  # bez dat nebo noc (z noci se nic nenaučí)
            self.samples[key] = Sample(
                start=key,
                actual_wh=wh,
                raw_wh=point.pv_raw_total,
                f_beam=point.f_beam,
                sun_az=point.sun_az,
                sun_el=point.sun_el,
                soc_max=soc.get(key),
                ghi_fc=point.get("shortwave_radiation"),
                ghi_meas=ghi_meas.get(key),
                snow=point.snow_total,
                temp=point.get("temperature_2m"),
                dew=point.get("dew_point_2m"),
                risk=point.morning_risk,
                morning_hour=point.morning_hour,
                snow72=snow72.get(key, 0.0),
            )
            added += 1
        _LOGGER.debug("Učení FVE: přidáno %d hodin od %s", added, first)

    async def _async_stats(
        self, statistic_id: str, start: datetime, end: datetime, types: set[str]
    ) -> list[dict[str, Any]]:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
            statistics_during_period,
        )

        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start,
            end,
            {statistic_id},
            "hour",
            {"power": UnitOfPower.WATT, "energy": UnitOfEnergy.WATT_HOUR},
            types,
        )
        return result.get(statistic_id, [])

    @staticmethod
    def _ts(value: Any) -> int:
        if isinstance(value, datetime):
            return int(value.timestamp())
        return int(value)

    async def _async_actual_by_hour(self, start: datetime, end: datetime) -> dict[int, float]:
        """Skutečná výroba ve Wh za každou hodinu (klíč = začátek hodiny)."""
        state = self.hass.states.get(self.actual_sensor)
        unit = state.attributes.get("unit_of_measurement") if state else None
        if unit in ENERGY_UNITS:
            rows = await self._async_stats(self.actual_sensor, start, end, {"change"})
            return {
                self._ts(r["start"]): max(float(r["change"]), 0.0)
                for r in rows
                if r.get("change") is not None
            }
        # výkon (W/kW): hodinový průměr ve W = Wh za hodinu
        rows = await self._async_stats(self.actual_sensor, start, end, {"mean"})
        return {
            self._ts(r["start"]): max(float(r["mean"]), 0.0)
            for r in rows
            if r.get("mean") is not None
        }

    async def _async_mean_by_hour(
        self, statistic_id: str, start: datetime, end: datetime
    ) -> dict[int, float]:
        rows = await self._async_stats(statistic_id, start, end, {"mean"})
        return {
            self._ts(r["start"]): max(float(r["mean"]), 0.0)
            for r in rows
            if r.get("mean") is not None
        }

    async def _async_soc_by_hour(self, start: datetime, end: datetime) -> dict[int, float]:
        rows = await self._async_stats(self.soc_sensor, start, end, {"max", "mean"})
        result: dict[int, float] = {}
        for r in rows:
            value = r.get("max") if r.get("max") is not None else r.get("mean")
            if value is not None:
                result[self._ts(r["start"])] = float(value)
        return result
