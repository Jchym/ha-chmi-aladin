# ČHMÚ Aladin – počasí a osvit pro Home Assistant
Czech weather and solar forecast from CHMI ALADIN model for Home Assistant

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
- **Sníh na panelech**: odhad ze sněžení a teploty, který snižuje předpověď výroby, a binární senzor `Sníh na panelech` s předpokládaným časem očištění.
- **Samoučení** (volitelně): integrace porovnává předpověď se skutečnou výrobou a naučí se kalibraci a **stínění** (stromy, komíny, sousední budovy).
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

## Samoučení

Zapnete ho v **Konfigurovat** výběrem senzoru skutečné výroby. Může to být výkon panelů (W/kW) nebo vyrobená energie (Wh/kWh), stačí senzor s dlouhodobými statistikami (`state_class`).

| Volba | Význam |
|---|---|
| Senzor skutečné výroby | zapne učení (celá FVE dohromady) |
| Senzor stavu baterie (SOC) | volitelné; hodiny s plnou baterií se neučí, střídač v nich mohl omezit výkon. Hodiny, pro které senzor nemá historii, se také neučí (nedá se vyloučit plná baterie) |
| Senzor slunečního záření (W/m²) | volitelné; meteostanice zpřesní učení, viz níže |
| Hranice plné baterie | výchozí 95 % |
| Používat naučenou korekci | vypnuté = jen se učí a měří přesnost, předpověď se nemění |

**Jak to funguje:**
- Hodinová výroba se bere ze statistik HA, takže se integrace **hned po zapnutí naučí z historie** (až 365 dní).
- Data modelu ALADIN za stejné hodiny se stahují z Open-Meteo Historical Forecast API.
- Ozáření panelu se rozloží na **přímé slunce** a **rozptýlené světlo**.
- Stín se učí v mapě oblohy **azimut × výška slunce** (políčka 10° × 5°), ne podle hodin. Strom tedy stíní při stejné poloze slunce v kterékoli roční době.
- **Kalibrace** zachytí celkový rozdíl mezi modelem a skutečností (ztráty, stáří panelů…).
- Statistika je robustní: hodiny s plnou baterií, nízkým sluncem, zataženo nebo se sněhem na panelech se neučí. Odlehlé hodnoty (výpadek) výsledek nezkreslí.
- Senzor FVE kalibrace ukazuje v atributech `hodin_bez_soc` a `hodin_se_snehem`, kolik hodin se z těchto důvodů vyřadilo.

**Ranní námraza a rosa:** po noci, kdy teplota klesla na 1 °C a níž (**námraza**) nebo kdy byl rozdíl teploty a rosného bodu nejvýš 2 K (**rosa**), bývají panely ráno namrzlé nebo orosené a vyrábějí méně.
- Integrace sleduje noční teplotu a rosný bod z ALADINu a pro první 4 hodiny po východu slunce se učí zvlášť pro rosu a pro námrazu, kolik výkonu se ztrácí proti běžnému ránu.
- Naučenou ztrátu použije v předpovědi, kdykoli ALADIN předpovídá rizikovou noc.
- Učení probíhá ve dvou krocích. Nejdřív se kalibrace a stínění naučí bez rizikových rán, aby se námraza nenaučila jako „stín“ na východě. Pak se riziková rána přepočtou o naučenou ztrátu a vrátí se do učení, takže pro stín na východě nechybějí data.
- Výsledek je v atributu `ranni_ztrata` senzoru FVE kalibrace (typ, hodina po východu, činitel, počet hodin). V hodinovém rozpisu výroby je pole `morning_risk` (1 = rosa, 2 = námraza).
- Učí se při startu a pak každou noc v 1:20.

**Meteostanice:** největší šum v učení je chyba předpovědi počasí. Když ALADIN slíbí jasno a přijde mrak, nedá se poznat, jestli výrobu snížil mrak, nebo stín. S naměřeným zářením integrace porovná předpověď se skutečností a vyřadí:
- dny, kdy se denní součet záření liší o víc než 20 %,
- jednotlivé hodiny s hrubým nesouladem (pod 60 % nebo nad 160 %).

Systematickou odchylku čidla (měří trvale víc nebo míň) integrace zjistí sama a vyrovná ji. Počítá ji klouzavě z okolních ±15 dnů, protože u levných stanic, které záření přepočítávají z luxů, se odchylka mění s ročním obdobím (v zimě měří méně). Hodinově se filtruje jen při slunci nad 15°, kde jsou čidla spolehlivější.

Pojistky:
- Když nesouhlasí víc než 60 % dnů, stanice se nepoužije (`pouzito: false`).
- Když nesouhlasí víc než 30 % hodin, použijí se jen denní součty (`hodinovy_filtr: false`).

Výsledek je v atributu `meteostanice` senzoru FVE kalibrace. Čidlo by nemělo být samo ve stínu. Pokud je, ranní nebo večerní hodiny se vyřadí a stín v té oblasti se naučí pomaleji.

**Senzory:**
- **FVE přesnost předpovědi (30 dní):** poměr skutečnosti k předpovědi (100 % = přesně). V atributech je srovnání bez korekce a s korekcí za 7 a 30 dní.
- **FVE kalibrace** (diagnostika): naučená kalibrace. V atributu `mapa_stineni` jsou políčka oblohy s propustností (1 = bez stínu, 0 = úplný stín).
- Senzory výroby mají v hodinovém rozpisu i `pv_wh_raw` (předpověď bez korekce).

**Omezení:**
- Při jednom senzoru výroby se učí stín celé FVE dohromady.
- Listnatý strom stíní v létě víc než v zimě. Mapa se mění postupně, jak přibývají data.
- Při změně ploch nebo senzorů začne učení znovu (opět z historie).

## Sníh na panelech

Integrace si hodinu po hodině vede stav sněhu na každé ploše. Používá zjednodušený model Marion et al. (NREL):
- **Zakrytí:** napadne-li aspoň 1 cm sněhu (při teplotě do +2 °C), panely se zakryjí.
- **Sjíždění:** sníh sjíždí, když je teplo nebo když slunce panel ohřeje (teplota vzduchu > −GTI/80). Za hodinu sjede 19,7 % · sin(sklon) panelu. Panel se sklonem 35° se tak čistí asi 9 hodin vhodných podmínek, panel se sklonem 10° asi 30 hodin.
- Předpověď počítá i se sněhem, který napadl v posledních 72 hodinách.

**Oprava podle skutečné výroby** (jen se zapnutým samoučením). Každou hodinu (v hh:15) se výroba za poslední hodiny porovná s předpovědí bez sněhu:
- model hlásí sníh, ale panely vyrábějí aspoň 60 % → **panely jsou čisté**,
- model hlásí čisto, ale vyrábějí pod 15 % očekávaného → **sníh leží**. Musí přitom platit všechno z tohoto:
  - předpověď čeká aspoň ~350 W (za úsvitu a soumraku je 15 % jen šum),
  - je jasno podle ALADINu, ne podle meteostanice (ta může být ráno ve stínu),
  - v posledních 72 h napadl aspoň 1 cm sněhu.

Hodiny s plnou baterií se neposuzují. Oprava platí 72 hodin a simulace od ní pokračuje dál.

**Sníh a učení:**
- Hodiny, kdy podle modelu leží sníh, se do učení nepočítají. Když panely ometete, vysoká výroba učení nezkreslí, protože se tyto hodiny vyřadí.
- Opačný případ: model hlásí čisté panely, ale výroba podle stejného pravidla (15 %, ~350 W, jasno, sněžení za 72 h) ukazuje ležící sníh, třeba přimrzlý nebo na spodní řadě. Takové hodiny se vyřadí taky.
- Hodnotí se každá hodina zvlášť: když sníh v poledne sjede, odpolední hodiny se počítají.
- Hodiny s plnou baterií se nevyřazují ani neučí.
- Počet je v atributu `hodin_snih_podle_vyroby` senzoru FVE kalibrace. Máte-li baterii bez přetoků do sítě, nastavte senzor SOC: jinak by nízká výroba při plné baterii po sněžení mohla vypadat jako sníh.

Binární senzor **Sníh na panelech** má atributy:
- `pokryti`: odhad pokrytí v %,
- `predpokladane_ocisteni`: kdy budou panely podle předpovědi čisté,
- `zasnezeni_ocekavano`: kdy se čeká zasněžení,
- `oprava_podle_vyroby`: poslední oprava podle výroby.

V hodinovém rozpisu senzorů výroby je pole `snow` (pokrytí v %).

## Dashboard

Ve složce [`dashboard`](dashboard) je hotový dashboard ze standardních karet HA (nic se neinstaluje):
- **Přehled:** výkon FVE teď (předpověď i skutečnost), sníh na panelech, graf předpovědi proti skutečnosti za 48 h, výroba dnes až pozítří se špičkou, hodinový průběh dne, počasí a osvit a panely jednotlivé plochy.
- **Samoučení:** přesnost předpovědi (7 a 30 dní, s korekcí i bez ní), kalibrace, **mapa stínění** vykreslená na obloze, stav učení, sníh a meteostanice.

Postup:
1. Stáhněte [`dashboard/chmi_aladin.yaml`](dashboard/chmi_aladin.yaml) a v textovém editoru nahraďte tři značky:
   - `LOKALITA`: začátek ID entit hlavního zařízení (např. `domov` pro `sensor.domov_fve_vyroba_dnes`),
   - `PLOCHA`: začátek ID entit zařízení plochy (např. `domov_fve` pro `sensor.domov_fve_ozareni_panelu`),
   - `SKUTECNA_VYROBA`: senzor skutečné výroby bez `sensor.`.
2. Nastavení → Dashboardy → Přidat dashboard → Nový od začátku.
3. Otevřete ho, klikněte na tužku → ⋮ → Editor kódu, vložte obsah souboru a uložte.

Volitelně je k dispozici graf hodinové předpovědi (12 h zpět a 24 h dopředu) se skutečným výkonem: [`dashboard/plotly_card.yaml`](dashboard/plotly_card.yaml). Potřebuje kartu [Plotly Graph Card](https://github.com/dbuezas/lovelace-plotly-graph-card) z HACS.

## Jak se počítá výroba

Open-Meteo dopočítá ozáření nakloněné plochy (GTI) z přímé a difuzní složky ALADINu. Hodnota je průměr za předchozí hodinu.

```
P = kWp · GTI · (1 + γ · (T_článku − 25)) · (1 − ztráty)
T_článku = T_vzduchu + GTI / 800 · (NOCT − 20),  NOCT = 45 °C
```

Výkon se navíc sníží o **ztráty odrazem na skle** (model Martin & Ruiz). Při kolmém dopadu jsou nulové, při slunci 70° z boku projde asi 88 % přímého slunce a při 80° asi 66 %. Rozptýlené světlo ztratí asi 5 %. Projeví se to hlavně ráno a večer.

Výkony ploch se sečtou a součet se omezí výkonem střídače. Při ořezu se výkon každé plochy sníží poměrně, takže senzory ploch dají v součtu vždy celkovou hodnotu. Hodinový průměr výkonu ve W odpovídá výrobě ve Wh za danou hodinu.

Open-Meteo vrací ozáření jen pro jednu orientaci na dotaz. Každá plocha tedy znamená jeden malý dotaz navíc (při 30min intervalu a 3 plochách zhruba 190 dotazů za den).

Jde o jednoduchý model. Stínění se naučí samoučení a sníh na panelech se odhaduje (viz výše). Nezohledňuje degradaci. Ztráty doporučuji po pár týdnech zkalibrovat podle skutečné výroby.

## Poznámky

- Data se aktualizují každých 30 minut (lze změnit v nastavení). Model se přepočítává každých 6 hodin. Hodnoty „nyní“ se přepočítají na začátku každé hodiny bez nového stahování.
- Open-Meteo je pro nekomerční použití zdarma (limit 10 000 dotazů za den).
- Data: ČHMÚ ALADIN přes Open-Meteo.com, licence CC BY 4.0.
