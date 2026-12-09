"""Samoučící korekce předpovědi FVE (kalibrace + mapa stínění).

Čistý Python bez závislosti na Home Assistantu.

Princip:
- Ozáření panelu (GTI) se rozloží na přímou složku (DNI · cos úhlu dopadu)
  a zbytek (difuzní + odražená).
- Stín (strom, komín…) ubírá hlavně přímé slunce a závisí na poloze slunce
  na obloze, ne na hodině. Učí se proto mapa oblohy azimut × výška slunce,
  kde každé políčko má činitel propustnosti přímého slunce `s` (0 = úplný
  stín, 1 = bez stínu).
- Celková kalibrace `k` zachytí rozdíl mezi modelem a skutečností
  (ztráty, nepřesný výkon panelů…).

    korigovaný výkon = surový výkon · k · (f_beam · s + (1 − f_beam))

Statistika je robustní: v každém políčku se bere horní kvantil poměrů,
protože oblačnost, omezení výkonu (plná baterie) či sníh výsledek jen snižují.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from typing import Any

AZ_STEP = 10  # ° šířka políčka mapy v azimutu
EL_STEP = 5  # ° výška políčka mapy ve výšce slunce

MIN_ELEVATION = 3.0  # ° – nižší slunce se neučí (málo informace, velká chyba)
MIN_RAW_WH = 30.0  # Wh – příliš malá výroba se neučí
CLEAR_BEAM = 0.5  # podíl přímého slunce, od kterého je hodina „jasná“
QUANTILE = 0.65  # kvantil poměrů v políčku (mírně nad mediánem kvůli neodhaleným omezením)
SHRINK = 2.0  # síla přitahování málo podložených políček k 1 (bez stínu)
MIN_BIN_SAMPLES = 3
K_LIMITS = (0.2, 1.5)
S_LIMITS = (0.0, 1.2)


# ---- poloha slunce --------------------------------------------------------


def sun_position(moment: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Poloha slunce (NOAA). Vrací (azimut kompasový °, výška nad obzorem °)."""
    moment = moment.astimezone(timezone.utc)
    doy = moment.timetuple().tm_yday
    hour = moment.hour + moment.minute / 60 + moment.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )
    tst = hour * 60 + eqtime + 4 * lon
    ha = math.radians(tst / 4 - 180)
    phi = math.radians(lat)
    cos_zen = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    cos_zen = max(-1.0, min(1.0, cos_zen))
    elevation = 90 - math.degrees(math.acos(cos_zen))
    azimuth = math.degrees(
        math.atan2(math.sin(ha), math.cos(ha) * math.sin(phi) - math.tan(decl) * math.cos(phi))
    ) + 180
    return azimuth % 360, elevation


def hour_sun(period_start: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Poloha slunce uprostřed hodinového intervalu."""
    return sun_position(period_start + timedelta(minutes=30), lat, lon)


def beam_fraction(
    tilt: float,
    plane_azimuth: float,
    sun_az: float,
    sun_el: float,
    dni: float | None,
    gti: float | None,
) -> float:
    """Podíl přímého slunce na ozáření panelu (0–1)."""
    if not gti or gti <= 0 or not dni or dni <= 0 or sun_el <= 0:
        return 0.0
    el = math.radians(sun_el)
    t = math.radians(tilt)
    cos_aoi = math.cos(el) * math.sin(t) * math.cos(
        math.radians(sun_az - plane_azimuth)
    ) + math.sin(el) * math.cos(t)
    beam = dni * max(cos_aoi, 0.0)
    return max(0.0, min(1.0, beam / gti))


# ---- model ----------------------------------------------------------------


def bin_of(sun_az: float, sun_el: float) -> tuple[int, int]:
    az = int(sun_az // AZ_STEP) * AZ_STEP % 360
    el = int(max(sun_el, 0.0) // EL_STEP) * EL_STEP
    return az, el


@dataclass
class ShadingModel:
    """Naučená korekce."""

    k: float = 1.0
    shade: dict[tuple[int, int], float] = field(default_factory=dict)
    counts: dict[tuple[int, int], int] = field(default_factory=dict)
    samples: int = 0
    clear_samples: int = 0

    def factor(self, sun_az: float, sun_el: float, f_beam: float) -> float:
        s = self.shade.get(bin_of(sun_az, sun_el), 1.0)
        return self.k * (f_beam * s + (1.0 - f_beam))

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "samples": self.samples,
            "clear_samples": self.clear_samples,
            "bins": [[az, el, s, self.counts.get((az, el), 0)] for (az, el), s in self.shade.items()],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ShadingModel:
        model = cls(
            k=float(data.get("k", 1.0)),
            samples=int(data.get("samples", 0)),
            clear_samples=int(data.get("clear_samples", 0)),
        )
        for az, el, s, n in data.get("bins", []):
            model.shade[(int(az), int(el))] = float(s)
            model.counts[(int(az), int(el))] = int(n)
        return model


@dataclass
class Sample:
    """Jedna hodina pro učení (vše za celou FVE)."""

    start: int  # unix čas začátku hodiny
    actual_wh: float
    raw_wh: float  # surová předpověď (bez korekce a bez ořezu střídačem)
    f_beam: float  # podíl přímého slunce (vážený výkonem ploch)
    sun_az: float
    sun_el: float
    soc_max: float | None = None

    def to_list(self) -> list[Any]:
        return [
            self.start,
            round(self.actual_wh, 1),
            round(self.raw_wh, 1),
            round(self.f_beam, 3),
            round(self.sun_az, 1),
            round(self.sun_el, 1),
            None if self.soc_max is None else round(self.soc_max, 1),
        ]

    @classmethod
    def from_list(cls, row: list[Any]) -> Sample:
        return cls(*row)


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def usable(sample: Sample, soc_full: float | None, clip_wh: float | None) -> bool:
    """Lze hodinu použít k učení?"""
    if sample.sun_el < MIN_ELEVATION or sample.raw_wh < MIN_RAW_WH:
        return False
    if soc_full is not None and sample.soc_max is not None and sample.soc_max >= soc_full:
        return False  # plná baterie -> výkon mohl být omezen
    if clip_wh and sample.raw_wh >= 0.95 * clip_wh:
        return False  # ořez střídačem
    return sample.actual_wh >= 0


def fit(
    samples: list[Sample],
    soc_full: float | None = None,
    clip_wh: float | None = None,
) -> ShadingModel:
    """Naučí kalibraci `k` a mapu stínění ze vzorků."""
    good = [s for s in samples if usable(s, soc_full, clip_wh)]
    model = ShadingModel(samples=len(good))
    if len(good) < 10:
        return model

    clear = [s for s in good if s.f_beam >= CLEAR_BEAM]
    model.clear_samples = len(clear)

    # 1) kalibrace k: horní kvantil poměrů po políčkách, pak „typické nestíněné“ políčko
    by_bin: dict[tuple[int, int], list[Sample]] = defaultdict(list)
    for s in clear:
        by_bin[bin_of(s.sun_az, s.sun_el)].append(s)
    bin_ratios = [
        _quantile([s.actual_wh / s.raw_wh for s in group], QUANTILE)
        for group in by_bin.values()
        if len(group) >= 3
    ]
    if len(bin_ratios) >= 5:
        k = _quantile(bin_ratios, 0.75)
    else:
        k = _quantile([s.actual_wh / s.raw_wh for s in good], QUANTILE)
    model.k = max(K_LIMITS[0], min(K_LIMITS[1], k))

    # 2) stínění přímého slunce v každém políčku
    for key, group in by_bin.items():
        if len(group) < MIN_BIN_SAMPLES:
            continue
        values = [
            (s.actual_wh / s.raw_wh / model.k - (1.0 - s.f_beam)) / s.f_beam for s in group
        ]
        est = _quantile(values, QUANTILE)
        n = len(group)
        shrunk = (n * est + SHRINK * 1.0) / (n + SHRINK)
        model.shade[key] = round(max(S_LIMITS[0], min(S_LIMITS[1], shrunk)), 3)
        model.counts[key] = n
    return model


def accuracy(
    samples: list[Sample],
    model: ShadingModel | None,
    since: int,
    soc_full: float | None,
    clip_wh: float | None,
) -> dict[str, Any] | None:
    """Poměr skutečnost / předpověď (surová i korigovaná) za období od `since`."""
    rows = [
        s
        for s in samples
        if s.start >= since and usable(s, soc_full, clip_wh)
    ]
    if not rows:
        return None
    actual = sum(s.actual_wh for s in rows)
    raw = sum(s.raw_wh for s in rows)
    corrected = sum(
        s.raw_wh * (model.factor(s.sun_az, s.sun_el, s.f_beam) if model else 1.0)
        for s in rows
    )
    return {
        "hours": len(rows),
        "actual_kwh": round(actual / 1000, 2),
        "raw_kwh": round(raw / 1000, 2),
        "corrected_kwh": round(corrected / 1000, 2),
        "ratio_raw": round(actual / raw * 100, 1) if raw else None,
        "ratio_corrected": round(actual / corrected * 100, 1) if corrected else None,
        # průměrná absolutní hodinová chyba vůči skutečnosti
        "mae_raw_wh": round(sum(abs(s.actual_wh - s.raw_wh) for s in rows) / len(rows), 1),
        "mae_corrected_wh": round(
            sum(
                abs(
                    s.actual_wh
                    - s.raw_wh * (model.factor(s.sun_az, s.sun_el, s.f_beam) if model else 1.0)
                )
                for s in rows
            )
            / len(rows),
            1,
        ),
    }
