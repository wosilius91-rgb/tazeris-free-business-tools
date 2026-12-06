# AUTOVALTA: paruoštas privatus „Skelbimų radaras“

## Dabartinė būsena

Radaras paruoštas savininko nustatymams, grupių sąrašui ir privačiam skelbimų sąrašui. **Facebook neprijungtas, skelbimų stebėjimas nevyksta.** Nei grupės pažymėjimas, nei pranešimų pasirinkimas nepaleidžia paieškos ar siuntimo.

Šiame etape nėra Facebook prisijungimo, slaptažodžių ar prieigos žetonų saugojimo, puslapių nuskaitymo, grafiko, foninės radaro užduoties ar išorinių užklausų. Produkcijos sąrašas nėra užpildomas demonstraciniais skelbimais. Tuščias sąrašas yra normali neprijungtos sistemos būsena.

Valdymo skiltis ir visi `/api/radar/…` adresai skirti tik prisijungusiam savininkui. Jie neskelbiami klientų kataloge, paieškos sistemų metaduomenyse ar viešame svetainės API.

## Ką galima paruošti dabar

| Pasirinkimas | Elgesys |
| --- | --- |
| Ieškomos frazės | Pakanka bent vienos frazės pavadinime arba tekste. Tuščias sąrašas šio apribojimo netaiko. |
| Atmetamos frazės | Bet kuri sutampanti frazė atmeta skelbimą, net jei sutampa ir ieškoma frazė. |
| Vietovės | Pakanka vienos frazės pateiktame vietovės lauke. Vietovė nespėjama iš aprašymo. |
| Kainų intervalas | Abi ribos imtinai. Tik patvirtinta EUR kaina; jokio valiutų perskaičiavimo ar kainos spėjimo. |
| Nežinoma kaina / vietovė | Atskiras pasirinkimas „įtraukti“ arba „neįtraukti“. Pagal nutylėjimą įtraukiama. Pasirinkimas galioja ir tada, kai kainos ribos ar vietovių sąrašas tušti. |
| Grupės pasirinkimas | Būsimo stebėjimo pageidavimas. Nei prisijungimo, nei prieigos prie grupės nepatvirtina. |
| Pranešimų pageidavimas | Išsaugomas ateičiai. Faktinis radaro pranešimų siuntimas visada išjungtas. |

Paieška ir filtrai neskiria didžiųjų bei mažųjų raidžių ir diakritinių ženklų: `Klaipeda` sutampa su `Klaipėda`, `Siauliai` – su `Šiauliai`. Rodymui saugomas originalus tekstas. Tai pažodinė frazių paieška, be modelio, būklės, vietovės ar kainos spėjimo. `%` ir `_` yra paprasti simboliai, ne paieškos pakaitos ženklai.

Kiekviename frazių sąraše galima turėti iki **20 frazių po 80 simbolių**. Kainos ribos: **0–1 000 000 Eur**, daugiausia du skaitmenys po kablelio. Nulinė kaina reiškia pateiktą nulinę kainą; nežinoma kaina saugoma kaip `null`.

Galima paruošti iki **500 grupių**. Grupės pavadinimas: 1–120 simbolių. Priimamos originalios HTTPS Facebook grupių nuorodos `/groups/<numeris-ar-pavadinimas>/` iš `facebook.com`, `www.facebook.com`, `m.facebook.com` arba `mbasic.facebook.com`. Sekimo parametrai pašalinami. Trumpos `/share/…` nuorodos nepriimamos ir neatveriamos jų galutiniam adresui nustatyti.

Valdymo skiltyje grupės rodomos po **25**, o paieška pagal pavadinimą arba nuorodą apima visas išsaugotas grupes. API grąžina visą iki 500 aktyvių grupių sąrašą ir autoritetingą ribą `max_groups: 500`; grupių puslapiavimas ir paieška atliekami naršyklėje. Pasiekus ribą galima redaguoti esamas grupes ir saugiai kartoti anksčiau priimtą pridėjimą. Pašalinus grupę atsilaisvina vieta kitai. Grupės pasirinkimas vis tiek nepaleidžia Facebook stebėjimo.

## Privatus skelbimų sąrašas

Paruoštos keturios savininko žymos: `new`, `seen`, `contacted`, `dismissed`. Žyma „susisiekta“ yra tik savininko pastaba apie būseną. Ji nesiunčia pardavėjui žinutės ir nekeičia Facebook įrašo. Įrašai savaime netampa sandėlio prekėmis.

Sąrašas pateikiamas po **24 įrašus**, nuo naujausio pastebėto įrašo. Paieška apima visą išsaugotą sąrašą, ne tik atvertą puslapį. Tęsinio žymeklis pasirašomas, susiejamas su filtrais ir galioja iki **30 minučių**. Pasikeitus sąrašo turiniui ar būsenai, ankstesnis žymeklis grąžina `400` su prašymu atnaujinti sąrašą; tyliai nepraleidžiami ar nedubliuojami įrašai.

Toks pats originalus grupės skelbimas deduplikuojamas pagal kanoninę grupės ir įrašo nuorodą. `/permalink/<numeris>/` normalizuojama į `/posts/<numeris>/`. Vienodas tekstas skirtinguose originaliuose įrašuose jų nesujungia. Be išorinio tikrinimo nesprendžiama, kad grupės tekstinis adresas ir skaitinis adresas reiškia tą pačią grupę.

Pakartotinai gautas to paties originalo turinys gali atnaujinti tekstą, kainą ar vietovę. Išlieka skelbimo identifikatorius ir savininko pasirinkta būsena. Keičiant turinį padidinama įrašo versija, todėl senas būsenos keitimas negali nepastebimai perrašyti naujesnio įrašo.

Pašalinus grupę, ji dingsta iš paruoštų grupių sąrašo ir nebepriima naujų stebėjimų. Anksčiau išsaugoti įrašai ir jų šaltinio nuorodos lieka savininko peržiūrai. Grupės techninis pašalinimo įrašas neleidžia pavėluotam senos formos kartojimui jos atkurti. Tą pačią nuorodą galima pridėti iš naujo su nauju formos identifikatoriumi. Automatinio seno turinio valymo ar masinio šalinimo šiame etape nėra.

## HTTP sutartis

Visiems veiksmams būtina galiojanti savininko sesija. Visiems keičiantiems veiksmams būtinas tiksliai su `AUTO_PARTS_PUBLIC_ORIGIN` sutampantis `Origin`. Atsakymai siunčiami su `Cache-Control: no-store`; klaidos neatskleidžia duomenų bazės parametrų.

| Metodas ir adresas | Turinys / rezultatas |
| --- | --- |
| `GET /api/radar/state` | Būsena, pilni nustatymai, konfigūracijos `revision`, `max_groups`, grupės ir keturių būsenų skaičiai. |
| `POST /api/radar/settings` | `{revision, settings}`; būtinas pilnas aštuonių nustatymų objektas. Grąžina visą būseną. |
| `POST /api/radar/groups` | `{revision, id, name, url, enabled}`; `id` yra kliento sugeneruotas UUID. Grąžina visą būseną. |
| `POST /api/radar/groups/<uuid>` | `{revision, name, url, enabled}`. Grąžina visą būseną. |
| `POST /api/radar/groups/<uuid>/delete` | `{revision}`. Grąžina visą būseną. |
| `GET /api/radar/items` | Neprivalomi `status`, `q` ir `cursor`. `status`: `all`, `new`, `seen`, `contacted`, `dismissed`. `q`: iki 200 simbolių. |
| `POST /api/radar/items/<uuid>` | `{revision, status}`; grąžina `{item}`. Būsenų skaičiams klientas atnaujina `/state`. |
| `POST /api/radar/monitoring` | `{enabled:true}` visada atmetamas `409`. `{enabled:false}` grąžina dabartinę išjungtą būseną. |

Nustatymai ir grupių veiksmai naudoja bendrą konfigūracijos `revision`. Kiekvienas skelbimas turi atskirą savo `revision`. Pasenęs keitimas grąžina `409`; neegzistuojantis įrašas – `404`; netinkamas turinys – `400`; neprisijungęs klientas – `401`; netinkama kilmė – `403`.

Grupės pridėjimą galima saugiai pakartoti su tuo pačiu UUID ir tuo pačiu normalizuotu pradiniu turiniu. Kartojimas grąžina naujausią būseną ir neperrašo vėlesnių pakeitimų. Pakeisti to paties pradinio veiksmo duomenys arba jau pašalintos grupės bandymas grąžina `409`.

Pradinės būsenos pavyzdys:

```json
{
  "connection": "disconnected",
  "monitoring": false,
  "can_enable": false,
  "notifications_active": false,
  "max_groups": 500,
  "revision": 1,
  "settings": {
    "include": [],
    "exclude": [],
    "locations": [],
    "min_price": null,
    "max_price": null,
    "unknown_price": "include",
    "unknown_location": "include",
    "notifications": false
  },
  "groups": [],
  "counts": {"all": 0, "new": 0, "seen": 0, "contacted": 0, "dismissed": 0},
  "last_checked_at": null
}
```

Sąrašo atsakymas: `{items, total, has_more, next_cursor}`. Paskutiniame puslapyje `next_cursor` yra `null`. Skelbimo objektas turi tik `id`, `revision`, `status`, `title`, `text`, `url`, `group: {id,name,url}`, `price`, `currency`, `location`, `published_at`, `first_seen_at`, `updated_at`. Klientas tekstą turi rodyti per `textContent`, ne interpretuoti kaip HTML.

## Saugojimas ir vidinis pagrindas

Naujos PostgreSQL lentelės:

- `auto_parts_radar_config`: nustatymai ir konfigūracijos bei sąrašo versijos.
- `auto_parts_radar_groups`: grupės, pradinio pridėjimo kontrolinė suma ir pašalinimo žyma.
- `auto_parts_radar_items`: tik tekstiniai skelbimai, originalios nuorodos ir savininko būsenos.

Visos trys lentelės įtrauktos į savininko atsisiunčiamo duomenų eksporto sąrašą. Pilnas PostgreSQL perkėlimas taip pat jas apima. Tai nereiškia, kad šiame etape buvo padaryta produkcinė atsarginė kopija ar įjungtas jos grafikas.

`initialize(conn)` sukuria lenteles vienoje transakcijoje, naudodamas schemos patariamąjį užraktą. Įprastas skaitymas nebekartoja DDL. Rašymai nuosekliai užrakina konfigūracijos eilutę prieš keisdami grupes ar skelbimus; būsenos ir puslapio skaitymai laiko bendrinamą užraktą iki transakcijos pabaigos.

Vidinė funkcija `ingest(group_id, data)` apdoroja **jau gautą** normalizuotą stebėjimą. Ji nieko neatsisiunčia. Ji reikalauja pasirinktos nepašalintos grupės, jai priklausančios originalios įrašo nuorodos, EUR valiutos ir tinkamo riboto teksto. Išsaugoti filtrai tikrai taikomi prieš įrašymą. Duomenų sutartis: privalomi `url`, `title`, `currency`; neprivalomi `text`, `price`, `location`, `published_at`. Nuotraukų, slaptažodžių, prieigos žetonų ar kitų papildomų laukų ji nepriima.

Ši funkcija **neprijungta prie HTTP, planuoklio ar darbuotojo**. Autentifikavimo ir monitoringui skirtų laukų įterpimas į nustatymus neaktyvuoja ryšio: papildomi laukai atmetami. Radaro modulis nekviečia esamo pranešimų modulio, nekuria jo raktų, neįrašo pranešimų į siuntimo eilę ir nežadina siuntimo darbuotojo.

## Ko reikės atskiram paleidimui

1. Pasirinkti ir patikrinti savininko autorizuotą šaltinį bei faktinę prieigą prie norimų grupių. Vien prisijungimas nesuteikia veikiančio skelbimų surinkimo.
2. Prijungti tikrą adapterį su ribotais užklausų laikais, klaidų ir prieigos praradimo apdorojimu. Patikrinti tikrus leistinai gautus šaltinio pavyzdžius: originalius adresus, kainą, valiutą, vietovę, turinio pasikeitimus ir dublikatus. Dabartiniai sintetiniai testai šio patikrinimo nepakeičia.
3. Jei savininkas pasirinks pranešimus, atskirai prijungti bendrinį privatų pranešimą ir tikrinamą nuorodą į prisijungimo reikalaujančią radaro skiltį. Skelbimo tekstas, pardavėjo duomenys ir kaina neturi būti perkeliami į telefono užrakto ekrano pranešimą.
4. Prijungus šaltinį ir savininkui pasirinkus paleisti stebėjimą, įjungti užduoties vykdymą bei rodyti tikrą veikimo būseną. Vien grupių ar filtrų išsaugojimas stebėjimo nepaleidžia.

## Patikra

`test_auto_parts_radar.py` tikrina URL ir teksto ribas, išjungtą aktyvavimą, tikrą HTTP maršrutizavimą ir apsaugas, nustatymų išsaugojimą, versijų konfliktus, pakartotinio pridėjimo saugumą, filtrų taikymą, tikslų dublikatų atpažinimą, lygiagrečius rašymus ir 500 sintetinių skelbimų puslapiavimą. Atskirai tikrinama 499 → 500 grupių riba, 501-os grupės atmetimas, esamų grupių redagavimas ir saugus pridėjimo kartojimas pasiekus ribą, vietos atlaisvinimas pašalinus grupę bei du lygiagretūs bandymai užimti paskutinę vietą. 499 pradinės grupės sukuriamos vienoje izoliuoto testo SQL transakcijoje; ribiniai veiksmai vykdomi tikrais HTTP ir PostgreSQL keliais.

`test_auto_parts_radar_ui.py` tikrina tikrą naršyklę su sintetiniais atsakymais: grupes, formas, konfliktus tarp langų, ryšio vėlavimą, sesijos pasibaigimą, skelbimų žymas, paiešką ir puslapiavimą. Tikrinami 320 ir 390 px ekranai; CI išsaugoma mobiliojo vaizdo ekrano nuotrauka. Bendras savininko skilties testas radarą taip pat tikrina 1440 px ekrane. Esamas izoliuotas HTTP ciklo testas patikrina radaro lentelių įtraukimą į duomenų eksportą.

Duomenų bazės testai vykdomi tik kai nurodytas `AUTO_PARTS_TEST_DATABASE_URL`; jie papildomai reikalauja vietinio `localhost` arba `127.0.0.1` adreso ir duomenų bazės `auto_parts_test`. Kiekvienas testas naudoja savo laikiną schemą. Be izoliuoto PostgreSQL šie testai aiškiai praleidžiami. Testai neieško tikrų Facebook skelbimų, nenaudoja produkcijos duomenų ir nesiunčia pranešimų.
