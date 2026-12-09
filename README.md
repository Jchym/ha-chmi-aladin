# ČHMÚ Aladin – počasí a osvit pro Home Assistant

Vlastní integrace pro Home Assistant. Stahuje předpověď z numerického modelu **ALADIN** Českého hydrometeorologického ústavu přes [Open-Meteo CHMI API](https://open-meteo.com/en/docs/chmi-api). Nepotřebuje API klíč.

## Co poskytuje

- **Entitu počasí** (`weather.*`) s aktuálním stavem, hodinovou a denní předpovědí na 3 dny (horizont modelu ALADIN).
- **Senzory osvitu**:
  - globální ozáření (GHI) nyní a za hodinu,
  - přímé (DNI) a difuzní ozáření (ve výchozím stavu vypnuté),
  - denní osvit v kWh/m² (dnes, zbývá dnes, zítra, pozítří),
  - sluneční svit v hodinách a oblačnost.
- **Odhad výroby FVE** (volitelně):
  - výkon nyní a za hodinu,
  - výroba dnes, zbývá dnes, zítra a pozítří,
  - špička výkonu a její čas.
- **Napojení na Energy dashboard** jako předpověď solární výroby (Nastavení → Panely → Energie → Solární panely → Předpověď výroby).

Senzory s denními součty mají atribut `hourly` s hodinovým rozpisem. Hodí se pro grafy (např. ApexCharts card) a automatizace.

## Instalace

### HACS (vlastní repozitář)
1. Nahrajte tento adresář do GitHub repozitáře.
2. Otevřete HACS → ⋮ → Custom repositories, zadejte URL repozitáře a zvolte typ *Integration*.
3. Nainstalujte *ČHMÚ Aladin* a restartujte Home Assistant.

### Ručně
Zkopírujte `custom_components/chmi_aladin` do `<config>/custom_components/` a restartujte Home Assistant.

Potom zvolte **Nastavení → Zařízení a služby → Přidat integraci → ČHMÚ Aladin**.

## Nastavení FVE

| Parametr | Význam |
|---|---|
| Sklon | 0° = vodorovně, 90° = svisle |
| Azimut | kompas: 0° = S, 90° = V, **180° = J**, 270° = Z |
| Instalovaný výkon | kWp panelů na této ploše |
| Systémové ztráty | kabeláž, střídač, znečištění… (výchozí 14 %) |
| Max. výkon střídače | ořez výkonu (0 = bez ořezu) |
| Teplotní koeficient | typicky −0,3 až −0,45 %/°C |

**Více střech nebo orientací:** přidejte integraci vícekrát se stejnou polohou a jinou orientací. Energy dashboard umí sečíst více předpovědí.

## Jak se počítá výroba

Open-Meteo dopočítá ozáření nakloněné plochy (GTI) z přímé a difuzní složky ALADINu. Hodnota je průměr za předchozí hodinu.

```
P = kWp · GTI · (1 + γ · (T_článku − 25)) · (1 − ztráty)
T_článku = T_vzduchu + GTI / 800 · (NOCT − 20),  NOCT = 45 °C
```

Výsledek se omezí výkonem střídače. Hodinový průměr výkonu ve W odpovídá výrobě ve Wh za danou hodinu.

Jde o jednoduchý model. Nezohledňuje stínění, sníh na panelech ani degradaci. Ztráty doporučuji po pár týdnech zkalibrovat podle skutečné výroby.

## Poznámky

- Data se aktualizují každých 30 minut (lze změnit v nastavení). Model se přepočítává každých 6 hodin. Hodnoty „nyní“ se přepočítají na začátku každé hodiny bez nového stahování.
- Open-Meteo je pro nekomerční použití zdarma (limit 10 000 dotazů za den).
- Data: ČHMÚ ALADIN přes Open-Meteo.com, licence CC BY 4.0.
