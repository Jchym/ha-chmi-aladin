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

# Verze výpočtu surové předpovědi – při změně se uložené vzorky zahodí a učí se znovu.
MODEL_VERSION = 5  # 2 = IAM, 3 = sníh, 4 = ranní námraza/rosa, 5 = sníh podle výroby

# Meteostanice: filtr hodin/dní, kdy předpověď počasí nesouhlasila se skutečností
STATION_DAY_TOLERANCE = 0.2  # ±20 % denního součtu (po odečtení systematické odchylky čidla)
STATION_HOUR_RANGE = (0.6, 1.6)  # hrubý hodinový nesoulad
STATION_MIN_GHI = 50.0  # W/m² – slabší hodiny se hodinově nefiltrují
STATION_HOUR_MIN_ELEVATION = 15.0  # ° – při nízkém slunci čidla zkreslují, hodinově se nefiltruje
STATION_BIAS_WINDOW_DAYS = 15  # ± dnů pro klouzavou odchylku čidla
STATION_BIAS_MIN_DAYS = 7  # méně dnů v okně -> celková odchylka
STATION_MAX_BAD_SHARE = 0.6  # víc vyřazených dnů -> stanice se nepoužije
STATION_MAX_BAD_HOUR_SHARE = 0.3  # víc nesouhlasných hodin -> jen denní filtr

# Ztráty odrazem na skle (model Martin & Ruiz 2001)
IAM_AR = 0.16  # typické sklo bez antireflexní vrstvy
IAM_DIFFUSE = 0.95  # průměrná propustnost pro rozptýlené a odražené světlo

# Sníh na panelech (zjednodušený model Marion et al. 2013, NREL)
SNOW_COVER_CM = 1.0  # cm čerstvého sněhu, který panely zakryje
SNOW_MAX_TEMP = 2.0  # °C – při vyšší teplotě srážky na panelech neleží
SNOW_RESET_HOURS = 6  # hodin bez sněžení -> nedokončené sněžení se zapomene
SNOW_SLIDE = 0.197  # podíl panelu, který za hodinu sjede (· sin sklonu)
SNOW_SLIDE_M = -80.0  # W/m²/°C – sjíždí, když T_vzduchu > GTI / m
SNOW_LEARN_MAX = 0.05  # hodiny s větším pokrytím se neučí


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


def incidence_cos(tilt: float, plane_azimuth: float, sun_az: float, sun_el: float) -> float:
    """Kosinus úhlu dopadu slunce na panel (0 = slunce z boku nebo za panelem)."""
    if sun_el <= 0:
        return 0.0
    el = math.radians(sun_el)
    t = math.radians(tilt)
    value = math.cos(el) * math.sin(t) * math.cos(
        math.radians(sun_az - plane_azimuth)
    ) + math.sin(el) * math.cos(t)
    return max(0.0, min(1.0, value))


def iam_beam(cos_aoi: float) -> float:
    """Podíl přímého slunce, který projde sklem (1 = kolmý dopad)."""
    if cos_aoi <= 0:
        return 0.0
    return (1 - math.exp(-cos_aoi / IAM_AR)) / (1 - math.exp(-1 / IAM_AR))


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
    beam = dni * incidence_cos(tilt, plane_azimuth, sun_az, sun_el)
    return max(0.0, min(1.0, beam / gti))


def optical(f_beam: float, cos_aoi: float) -> tuple[float, float]:
    """Optické ztráty odrazem.

    Vrací (činitel pro celé ozáření panelu, podíl přímého slunce po průchodu sklem).
    """
    beam = f_beam * iam_beam(cos_aoi)
    diffuse = (1.0 - f_beam) * IAM_DIFFUSE
    total = beam + diffuse
    return total, (beam / total if total > 0 else 0.0)


# ---- sníh na panelech -----------------------------------------------------


@dataclass
class PanelSnow:
    """Stav sněhu na jedné ploše (pokrytí 0–1)."""

    tilt: float
    coverage: float = 0.0
    fresh_cm: float = 0.0  # čerstvý sníh od posledního zakrytí
    dry_hours: int = 0  # hodin bez sněžení

    def add_snowfall(self, snowfall_cm: float | None, temperature: float | None) -> None:
        """Započte sněžení za hodinu; dost čerstvého sněhu panel zakryje."""
        if snowfall_cm and snowfall_cm > 0 and (
            temperature is None or temperature <= SNOW_MAX_TEMP
        ):
            self.fresh_cm += snowfall_cm
            self.dry_hours = 0
            if self.fresh_cm >= SNOW_COVER_CM:
                self.coverage = 1.0
                self.fresh_cm = 0.0
        else:
            self.dry_hours += 1
            if self.dry_hours >= SNOW_RESET_HOURS:
                self.fresh_cm = 0.0

    def slide(self, temperature: float | None, gti: float | None) -> None:
        """Sjíždění sněhu za hodinu (teplo nebo slunce, které panel ohřeje)."""
        if self.coverage <= 0 or temperature is None:
            return
        if temperature > (gti or 0.0) / SNOW_SLIDE_M:
            rate = SNOW_SLIDE * math.sin(math.radians(max(self.tilt, 0.0)))
            self.coverage = max(0.0, self.coverage - max(rate, 0.02))


SNOW_CHECK_MIN_WH = 150.0  # Wh – menší očekávaná výroba se na „čisté panely“ neposuzuje
SNOW_CLEAR_RATIO = 0.6  # výroba aspoň 60 % očekávané -> panely jsou čisté
SNOW_COVERED_RATIO = 0.15  # výroba pod 15 % očekávané -> sníh leží
SNOW_COVERED_MIN_WH = 350.0  # Wh – „sníh leží“ jen při očekávané výrobě aspoň ~350 W
SNOW_CLEAR_SKY_BEAM = 0.4  # jasno podle ALADINu: podíl přímého slunce na panelu
SNOW_RECENT_HOURS = 72  # sněžení za tolik hodin zpět
SNOW_OVERRIDE_HOURS = 72  # jak dlouho platí oprava podle výroby


def snow_lying(
    expected_wh: float, actual_wh: float, f_beam: float, recent_snow_cm: float
) -> bool:
    """Ukazuje výroba sníh na panelech, i když ho model nečeká?

    Platí pro jednu hodinu:
    - předpověď čeká aspoň ~350 W (za úsvitu a soumraku je 15 % jen šum
      a mapa stínění tam s nízkou výrobou počítá oprávněně),
    - je jasno podle ALADINu (ne podle meteostanice, ta může být ráno ve stínu),
    - v posledních 72 h napadl aspoň 1 cm sněhu,
    - výroba je pod 15 % očekávané.
    Plnou baterii (omezený výkon) musí vyloučit volající.
    """
    return (
        expected_wh >= SNOW_COVERED_MIN_WH
        and f_beam >= SNOW_CLEAR_SKY_BEAM
        and recent_snow_cm >= SNOW_COVER_CM
        and actual_wh <= SNOW_COVERED_RATIO * expected_wh
    )


def snow_check(
    points: list[Any],
    actual: dict[int, float],
    soc: dict[int, float],
    soc_full: float | None,
    require_soc: bool,
    override: tuple[int, float] | None,
    now_ts: int,
) -> tuple[int, float] | None:
    """Opraví stav sněhu podle skutečné výroby za poslední hodiny.

    `points` jsou hodinové body předpovědi (atributy start, pv_nosnow_total,
    snow_total, f_beam, get("snowfall")), `actual` výroba Wh po hodinách.
    Vrací novou opravu (unix začátek hodiny, pokrytí) nebo tu původní.
    """
    if override and override[0] < now_ts - SNOW_OVERRIDE_HOURS * 3600:
        override = None
    by_start = {int(p.start.timestamp()): p for p in points}
    for key in sorted(actual):
        point = by_start.get(key)
        if point is None or not point.pv_nosnow_total:
            continue
        expected = point.pv_nosnow_total
        if expected < SNOW_CHECK_MIN_WH:
            continue
        level = soc.get(key)
        if require_soc and level is None:
            continue
        if soc_full is not None and level is not None and level >= soc_full:
            continue  # plná baterie – nízká výroba nic neříká
        if point.snow_total >= 0.5 and actual[key] >= SNOW_CLEAR_RATIO * expected:
            override = (key, 0.0)
        elif point.snow_total < 0.5:
            recent = sum(
                p.get("snowfall") or 0.0
                for t, p in by_start.items()
                if key - SNOW_RECENT_HOURS * 3600 < t <= key
            )
            if snow_lying(expected, actual[key], point.f_beam, recent):
                override = (key, 1.0)  # sníh leží – i pro předpověď na zbytek dne
    return override


# ---- ranní námraza a rosa -------------------------------------------------

RISK_NONE = 0
RISK_DEW = 1  # rosa: noc blízko nasycení (T − Td ≤ 2 K)
RISK_FROST = 2  # námraza: noc s teplotou ≤ 1 °C
FROST_TEMP = 1.0  # °C – minimum noční teploty pro námrazu
DEW_SPREAD = 2.0  # K – minimum rozdílu teploty a rosného bodu pro rosu
MORNING_HOURS = 4  # kolik hodin po východu se ranní ztráta učí a používá
MIN_NIGHT_HOURS = 4  # méně nočních hodin v datech -> riziko neznámé
MORNING_SHRINK = 3.0  # přitahování málo podložených činitelů k 1
MORNING_MIN_SAMPLES = 3
MORNING_LIMITS = (0.1, 1.05)
RISK_NAMES = {RISK_DEW: "rosa", RISK_FROST: "námraza"}


@dataclass
class MorningTracker:
    """Prochází hodiny po sobě a určuje riziko námrazy/rosy pro ráno.

    V noci (slunce pod obzorem) sbírá minimum teploty a rozdílu teploty
    a rosného bodu. Pro prvních `MORNING_HOURS` hodin po východu vrací
    (riziko, hodina po východu), jinak (RISK_NONE, None).
    """

    night_hours: int = 0
    min_temp: float | None = None
    min_spread: float | None = None
    risk: int = RISK_NONE
    hour: int | None = None  # hodina po východu (0 = první hodina se sluncem)

    def step(
        self, sun_el: float, temperature: float | None, dew_point: float | None
    ) -> tuple[int, int | None]:
        if sun_el <= 0:
            if self.hour is not None:  # začíná nová noc
                self.night_hours = 0
                self.min_temp = self.min_spread = None
                self.hour = None
            if temperature is not None:
                self.night_hours += 1
                self.min_temp = (
                    temperature if self.min_temp is None else min(self.min_temp, temperature)
                )
                if dew_point is not None:
                    spread = temperature - dew_point
                    self.min_spread = (
                        spread if self.min_spread is None else min(self.min_spread, spread)
                    )
            return RISK_NONE, None
        if self.hour is None:  # východ slunce: vyhodnotit uplynulou noc
            self.hour = 0
            self.risk = RISK_NONE
            if self.night_hours >= MIN_NIGHT_HOURS and self.min_temp is not None:
                if self.min_temp <= FROST_TEMP:
                    self.risk = RISK_FROST
                elif self.min_spread is not None and self.min_spread <= DEW_SPREAD:
                    self.risk = RISK_DEW
        else:
            self.hour += 1
        if self.hour < MORNING_HOURS:
            return self.risk, self.hour
        return RISK_NONE, None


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
    station: dict[str, Any] | None = None  # souhrn filtru meteostanice
    no_soc: int = 0  # hodin vyřazených kvůli chybějícímu SOC
    snow: int = 0  # hodin vyřazených kvůli sněhu na panelech (model)
    snow_lying: int = 0  # hodin vyřazených, protože výroba ukázala ležící sníh
    # ranní ztráta: (riziko, hodina po východu) -> činitel výkonu, a počty hodin
    morning: dict[tuple[int, int], float] = field(default_factory=dict)
    morning_counts: dict[tuple[int, int], int] = field(default_factory=dict)

    def factor(
        self,
        sun_az: float,
        sun_el: float,
        f_beam: float,
        risk: int = RISK_NONE,
        morning_hour: int | None = None,
    ) -> float:
        s = self.shade.get(bin_of(sun_az, sun_el), 1.0)
        value = self.k * (f_beam * s + (1.0 - f_beam))
        if risk and morning_hour is not None:
            value *= self.morning.get((risk, morning_hour), 1.0)
        return value

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "samples": self.samples,
            "clear_samples": self.clear_samples,
            "station": self.station,
            "no_soc": self.no_soc,
            "snow": self.snow,
            "snow_lying": self.snow_lying,
            "morning": [
                [r, h, f, self.morning_counts.get((r, h), 0)]
                for (r, h), f in self.morning.items()
            ],
            "bins": [[az, el, s, self.counts.get((az, el), 0)] for (az, el), s in self.shade.items()],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ShadingModel:
        model = cls(
            k=float(data.get("k", 1.0)),
            samples=int(data.get("samples", 0)),
            clear_samples=int(data.get("clear_samples", 0)),
            station=data.get("station"),
            no_soc=int(data.get("no_soc", 0)),
            snow=int(data.get("snow", 0)),
            snow_lying=int(data.get("snow_lying", 0)),
        )
        for r, h, f, n in data.get("morning", []):
            model.morning[(int(r), int(h))] = float(f)
            model.morning_counts[(int(r), int(h))] = int(n)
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
    ghi_fc: float | None = None  # předpověď globálního záření (W/m²) z modelu
    ghi_meas: float | None = None  # změřené záření z meteostanice (W/m²)
    snow: float = 0.0  # odhad pokrytí panelů sněhem (0–1, vážený výkonem)
    temp: float | None = None  # teplota vzduchu (°C)
    dew: float | None = None  # rosný bod (°C)
    risk: int = RISK_NONE  # riziko námrazy/rosy z uplynulé noci
    morning_hour: int | None = None  # hodina po východu slunce (jen ráno)
    snow72: float = 0.0  # sněžení (cm) za posledních 72 h podle ALADINu

    @property
    def risky_morning(self) -> bool:
        return self.risk != RISK_NONE and self.morning_hour is not None

    def to_list(self) -> list[Any]:
        def r(value: float | None, nd: int = 1) -> float | None:
            return None if value is None else round(value, nd)

        return [
            self.start,
            round(self.actual_wh, 1),
            round(self.raw_wh, 1),
            round(self.f_beam, 3),
            round(self.sun_az, 1),
            round(self.sun_el, 1),
            r(self.soc_max),
            r(self.ghi_fc),
            r(self.ghi_meas),
            round(self.snow, 2),
            r(self.temp),
            r(self.dew),
            self.risk,
            self.morning_hour,
            round(self.snow72, 1),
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


def _robust_bias(values: list[float], start: float | None = None) -> float | None:
    """Medián poměrů dnů, které se předpovědi blíží.

    Iterativně, aby dny s chybnou předpovědí (mlha, nečekaná oblačnost)
    odhad nestáhly.
    """
    if not values:
        return None
    bias = start or _quantile(values, 0.5)
    if not bias:
        return None
    for _ in range(5):
        near = [r for r in values if abs(r / bias - 1) <= STATION_DAY_TOLERANCE]
        if len(near) < 3:
            break
        bias = _quantile(near, 0.5)
    return bias


def station_mismatch(samples: list[Sample]) -> tuple[set[int], dict[str, Any] | None]:
    """Hodiny, kdy předpověď počasí nesouhlasila s meteostanicí.

    Porovnává se hlavně denní součet záření (odolné vůči krátkému zastínění
    čidla), hodinově se vyřadí jen hrubé nesoulady při vyšším slunci.
    Systematická odchylka čidla se odečte; počítá se klouzavě z okolních
    dnů, protože levná čidla (přepočet z luxů) mění odchylku s ročním obdobím.
    Vrací (množinu začátků vyřazených hodin, souhrn pro diagnostiku).
    """
    measured = [s for s in samples if s.ghi_meas is not None and s.ghi_fc is not None]
    if len(measured) < 48:
        return set(), None
    days: dict[int, list[Sample]] = defaultdict(list)
    for s in measured:
        days[s.start // 86400].append(s)
    ratios: dict[int, float] = {}
    for day, group in days.items():
        fc = sum(s.ghi_fc for s in group)
        meas = sum(s.ghi_meas for s in group)
        if fc >= 300 and meas > 0:  # Wh/m² – jinak den nemá vypovídací hodnotu
            ratios[day] = meas / fc
    if len(ratios) < 3:
        return set(), None

    global_bias = _robust_bias(list(ratios.values())) or 1.0
    bias: dict[int, float] = {}
    for day in ratios:
        window = [
            r for d, r in ratios.items() if abs(d - day) <= STATION_BIAS_WINDOW_DAYS
        ]
        local = (
            _robust_bias(window)
            if len(window) >= STATION_BIAS_MIN_DAYS
            else None
        )
        bias[day] = local or global_bias

    bad_days = {
        d for d, r in ratios.items() if abs(r / bias[d] - 1) > STATION_DAY_TOLERANCE
    }
    latest = bias[max(bias)]
    summary: dict[str, Any] = {
        "pouzito": True,
        "odchylka_cidla": round(latest, 3),
        "odchylka_rozsah": [round(min(bias.values()), 3), round(max(bias.values()), 3)],
        "dnu_porovnano": len(ratios),
        "dnu_vyrazeno": len(bad_days),
    }
    if len(bad_days) > STATION_MAX_BAD_SHARE * len(ratios):
        # Nesoulad je tak častý, že vina bude spíš na čidle než na předpovědi.
        summary["pouzito"] = False
        summary["duvod"] = "čidlo nesouhlasí s předpovědí ve většině dnů – stanice se nepoužívá"
        summary["hodin_vyrazeno"] = 0
        return set(), summary

    excluded = {s.start for s in measured if s.start // 86400 in bad_days}
    checked = 0
    hourly: set[int] = set()
    for s in measured:
        day = s.start // 86400
        if (
            day not in bad_days
            and day in bias
            and s.sun_el >= STATION_HOUR_MIN_ELEVATION
            and s.ghi_fc >= STATION_MIN_GHI
        ):
            checked += 1
            ratio = s.ghi_meas / s.ghi_fc / bias[day]
            if not STATION_HOUR_RANGE[0] <= ratio <= STATION_HOUR_RANGE[1]:
                hourly.add(s.start)
    if checked and len(hourly) > STATION_MAX_BAD_HOUR_SHARE * checked:
        # Hodinová data čidla jsou příliš rozházená – použijí se jen denní součty.
        summary["hodinovy_filtr"] = False
    else:
        summary["hodinovy_filtr"] = True
        excluded |= hourly
    summary["hodin_vyrazeno"] = len(excluded)
    return excluded, summary


def usable(
    sample: Sample,
    soc_full: float | None,
    clip_wh: float | None,
    excluded: set[int] | None = None,
    require_soc: bool = False,
) -> bool:
    """Lze hodinu použít k učení?

    `require_soc`: je nastavený senzor SOC – hodina bez jeho údaje (typicky
    před začátkem jeho historie) se neučí, protože nelze vyloučit plnou baterii.
    """
    if sample.sun_el < MIN_ELEVATION or sample.raw_wh < MIN_RAW_WH:
        return False
    if sample.snow > SNOW_LEARN_MAX:
        return False  # sníh na panelech
    if excluded and sample.start in excluded:
        return False  # předpověď počasí nesouhlasila s meteostanicí
    if require_soc and sample.soc_max is None:
        return False  # neznámý stav baterie
    if soc_full is not None and sample.soc_max is not None and sample.soc_max >= soc_full:
        return False  # plná baterie -> výkon mohl být omezen
    if clip_wh and sample.raw_wh >= 0.95 * clip_wh:
        return False  # ořez střídačem
    return sample.actual_wh >= 0


def fit(
    samples: list[Sample],
    soc_full: float | None = None,
    clip_wh: float | None = None,
    require_soc: bool = False,
) -> ShadingModel:
    """Naučí kalibraci `k`, mapu stínění a ranní ztrátu ze vzorků."""
    excluded, station = station_mismatch(samples)
    candidates = [s for s in samples if usable(s, soc_full, clip_wh, excluded, require_soc)]
    model = ShadingModel(station=station)
    daylight = [s for s in samples if s.sun_el >= MIN_ELEVATION and s.raw_wh >= MIN_RAW_WH]
    model.snow = sum(1 for s in daylight if s.snow > SNOW_LEARN_MAX)
    if require_soc:
        model.no_soc = sum(
            1 for s in daylight if s.soc_max is None and s.snow <= SNOW_LEARN_MAX
        )

    # 1. krok: bez rizikových rán (námraza, rosa by se naučily jako stín)
    normal = [(s, s.actual_wh) for s in candidates if not s.risky_morning]
    if len(normal) < 10:
        model.samples = len(normal)
        return model
    _fit_k_shade(model, normal)

    # Hodiny, kdy výroba ukázala ležící sníh, i když model čekal čisté panely
    # (přimrzlý sníh, sníh na spodní řadě). Hodnotí se každá hodina zvlášť.
    lying = {s.start for s in candidates if _is_lying(model, s)}
    if lying:
        model.snow_lying = len(lying)
        candidates = [s for s in candidates if s.start not in lying]
        normal = [(s, a) for s, a in normal if s.start not in lying]
        if len(normal) < 10:
            model.samples = len(normal)
            return model
        _fit_k_shade(model, normal)
    _fit_morning(model, candidates)

    # 2. krok: riziková rána zpět, přepočtená o naučenou ranní ztrátu
    if model.morning:
        items = normal + [
            (s, s.actual_wh / model.morning[(s.risk, s.morning_hour)])
            for s in candidates
            if s.risky_morning and (s.risk, s.morning_hour) in model.morning
        ]
        _fit_k_shade(model, items)
        _fit_morning(model, candidates)
    return model


def _fit_k_shade(model: ShadingModel, items: list[tuple[Sample, float]]) -> None:
    """Kalibrace `k` a mapa stínění z dvojic (vzorek, skutečná výroba Wh)."""
    model.samples = len(items)
    model.shade.clear()
    model.counts.clear()
    clear = [(s, a) for s, a in items if s.f_beam >= CLEAR_BEAM]
    model.clear_samples = len(clear)

    # kalibrace k: horní kvantil poměrů po políčkách, pak „typické nestíněné“ políčko
    by_bin: dict[tuple[int, int], list[tuple[Sample, float]]] = defaultdict(list)
    for s, a in clear:
        by_bin[bin_of(s.sun_az, s.sun_el)].append((s, a))
    bin_ratios = [
        _quantile([a / s.raw_wh for s, a in group], QUANTILE)
        for group in by_bin.values()
        if len(group) >= 3
    ]
    if len(bin_ratios) >= 5:
        k = _quantile(bin_ratios, 0.75)
    else:
        k = _quantile([a / s.raw_wh for s, a in items], QUANTILE)
    model.k = max(K_LIMITS[0], min(K_LIMITS[1], k))

    # stínění přímého slunce v každém políčku
    for key, group in by_bin.items():
        if len(group) < MIN_BIN_SAMPLES:
            continue
        values = [(a / s.raw_wh / model.k - (1.0 - s.f_beam)) / s.f_beam for s, a in group]
        est = _quantile(values, QUANTILE)
        n = len(group)
        shrunk = (n * est + SHRINK * 1.0) / (n + SHRINK)
        model.shade[key] = round(max(S_LIMITS[0], min(S_LIMITS[1], shrunk)), 3)
        model.counts[key] = n


def _fit_morning(model: ShadingModel, samples: list[Sample]) -> None:
    """Ranní ztráta po rizikové noci, relativně k běžným ránům ve stejné hodině."""
    model.morning.clear()
    model.morning_counts.clear()

    def ratio(s: Sample) -> float:
        return s.actual_wh / (s.raw_wh * model.factor(s.sun_az, s.sun_el, s.f_beam))

    normal: dict[int, list[float]] = defaultdict(list)  # běžná rána podle hodiny
    risky: dict[tuple[int, int], list[float]] = defaultdict(list)
    for s in samples:
        if s.morning_hour is None:
            continue
        if s.risky_morning:
            risky[(s.risk, s.morning_hour)].append(ratio(s))
        else:
            normal[s.morning_hour].append(ratio(s))
    for (risk, hour), values in risky.items():
        n = len(values)
        if n < MORNING_MIN_SAMPLES:
            continue
        reference = _quantile(normal[hour], 0.5) if len(normal[hour]) >= 5 else 1.0
        if reference <= 0:
            continue
        est = _quantile(values, 0.5) / reference
        shrunk = (n * est + MORNING_SHRINK * 1.0) / (n + MORNING_SHRINK)
        model.morning[(risk, hour)] = round(
            max(MORNING_LIMITS[0], min(MORNING_LIMITS[1], shrunk)), 3
        )
        model.morning_counts[(risk, hour)] = n


def _sample_factor(model: ShadingModel, s: Sample) -> float:
    return model.factor(s.sun_az, s.sun_el, s.f_beam, s.risk, s.morning_hour)


def _is_lying(model: ShadingModel, s: Sample) -> bool:
    """Sníh podle výroby (jen hodiny, kde model sníh nečeká)."""
    if s.snow > SNOW_LEARN_MAX:
        return False
    expected = s.raw_wh * _sample_factor(model, s)
    return snow_lying(expected, s.actual_wh, s.f_beam, s.snow72)


def accuracy(
    samples: list[Sample],
    model: ShadingModel | None,
    since: int,
    soc_full: float | None,
    clip_wh: float | None,
    require_soc: bool = False,
) -> dict[str, Any] | None:
    """Poměr skutečnost / předpověď (surová i korigovaná) za období od `since`."""
    rows = [
        s
        for s in samples
        if s.start >= since
        and usable(s, soc_full, clip_wh, None, require_soc)
        and not (model and _is_lying(model, s))
    ]
    if not rows:
        return None
    actual = sum(s.actual_wh for s in rows)
    raw = sum(s.raw_wh for s in rows)
    corrected = sum(
        s.raw_wh * (_sample_factor(model, s) if model else 1.0)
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
                    - s.raw_wh * (_sample_factor(model, s) if model else 1.0)
                )
                for s in rows
            )
            / len(rows),
            1,
        ),
    }
