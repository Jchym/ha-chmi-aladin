# ČHMÚ Aladin – počasí a osvit pro Home Assistant

Vlastní integrace pro Home Assistant. Stahuje předpověď z numerického modelu **ALADIN** Českého hydrometeorologického ústavu přes [Open-Meteo CHMI API](https://open-meteo.com/en/docs/chmi-api). Nepotřebuje API klíč.

## Co poskytuje

- **Entitu počasí** (`weather.*`) s aktuálním stavem, hodinovou a denní předpovědí na 3 dny (horizont modelu ALADIN).
- **Senzory osvitu**:
  - globální ozáření (GHI) nyní a za hodinu,
  - přímé (DNI) a difuzní ozáření (ve výchozím stavu vypnuté),
  - denní osvit v kWh/m² (dnes, zbývá dnes, zítra, pozítří),
  - sluneční svit v hodinách a oblačnost.
- **Odhad výroby FVE** (volitelně, libovolný počet ploch / stringů):
  - **celkem** za všechny plochy: výkon nyní a za hodinu, výroba dnes, zbývá dnes, zítra a pozítří, špička výkonu a její čas,
  - **pro každou plochu** zvlášť (vlastní zařízení): ozáření panelů, výkon a výroba.
- **Napojení na Energy dashboard** jako předpověď solární výroby (Nastavení → Panely → Energie → Solární panely → Předpověď výroby).

Senzory s denními součty mají atribut `hourly` s hodinovým rozpisem. Hodí se pro grafy (např. ApexCharts card) a automatizace.

## Instalace

### HACS (vlastní repozitář)
1. Otevřete HACS → ⋮ → Custom repositories, zadejte `https://github.com/Jchym/ha-chmi-aladin` a zvolte typ *Integration*.
2. Nainstalujte *ČHMÚ Aladin* a restartujte Home Assistant.

### Ručně
Zkopírujte `custom_components/chmi_aladin` do `<config>/custom_components/` a restartujte Home Assistant.

Potom zvolte **Nastavení → Zařízení a služby → Přidat integraci → ČHMÚ Aladin**.

## Nastavení FVE

Jedna integrace = jedna poloha. Fotovoltaika se skládá z **ploch**. Plocha je skupina panelů se stejným sklonem a orientací, typicky jeden string nebo jedna strana střechy.

- **První plochu** zadáte rovnou v průvodci.
- **Další plochu** přidáte tlačítkem **„Přidat FVE plochu“** u integrace (Nastavení → Zařízení a služby → ČHMÚ Aladin).
- Plochu upravíte nebo odeberete v menu ⋮ u dané plochy.
- **Střídač** a interval aktualizace najdete pod **Konfigurovat**.

| Parametr plochy | Význam |
|---|---|
| Sklon | 0° = vodorovně, 90° = svisle |
| Azimut | kompas: 0° = S, 90° = V, **180° = J**, 270° = Z |
| Instalovaný výkon | kWp panelů na této ploše |
| Systémové ztráty | kabeláž, střídač, znečištění… (výchozí 14 %) |
| Teplotní koeficient | typicky −0,3 až −0,45 %/°C |

| Společné nastavení | Význam |
|---|---|
| Max. výkon střídače | ořez **celkového** výkonu všech ploch (0 = bez ořezu) |

Dva stringy se stejnou orientací můžete zadat jako jednu plochu se sečteným kWp.

Máte víc střídačů s vlastními limity? Přidejte integraci pro každý střídač zvlášť (jinou polohu stačí lišit v posledních desetinných místech). Energy dashboard umí sečíst více předpovědí.

### Přechod z verze 0.1

Při aktualizaci se původní nastavení FVE samo převede na plochu „FVE“. Celkové senzory si ponechají své entity a historii. Senzor ozáření panelů se přesune k ploše.

Pokud jste měl integraci přidanou vícekrát kvůli více orientacím, můžete teď plochy přidat k jedné integraci a ostatní odebrat. Senzory ostatních ploch pak dostanou nové entity.

## Jak se počítá výroba

Open-Meteo dopočítá ozáření nakloněné plochy (GTI) z přímé a difuzní složky ALADINu. Hodnota je průměr za předchozí hodinu.

```
P = kWp · GTI · (1 + γ · (T_článku − 25)) · (1 − ztráty)
T_článku = T_vzduchu + GTI / 800 · (NOCT − 20),  NOCT = 45 °C
```

Výkony ploch se sečtou a součet se omezí výkonem střídače. Při ořezu se výkon každé plochy sníží poměrně, takže senzory ploch dají v součtu vždy celkovou hodnotu. Hodinový průměr výkonu ve W odpovídá výrobě ve Wh za danou hodinu.

Open-Meteo vrací ozáření jen pro jednu orientaci na dotaz. Každá plocha tedy znamená jeden malý dotaz navíc (při 30min intervalu a 3 plochách zhruba 190 dotazů za den).

Jde o jednoduchý model. Nezohledňuje stínění, sníh na panelech ani degradaci. Ztráty doporučuji po pár týdnech zkalibrovat podle skutečné výroby.

## Poznámky

- Data se aktualizují každých 30 minut (lze změnit v nastavení). Model se přepočítává každých 6 hodin. Hodnoty „nyní“ se přepočítají na začátku každé hodiny bez nového stahování.
- Open-Meteo je pro nekomerční použití zdarma (limit 10 000 dotazů za den).
- Data: ČHMÚ ALADIN přes Open-Meteo.com, licence CC BY 4.0.
