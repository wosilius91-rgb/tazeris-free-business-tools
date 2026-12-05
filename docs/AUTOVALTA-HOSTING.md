# AUTOVALTA paleidimas ir perkėlimas

Tai ta pati AUTOVALTA svetainė ir valdymo sistema. Dabartinis režimas yra privatus: savininkas gali tvarkyti sandėlį bei užklausas, o klientų svetainę apžiūri prisijungęs. Mokamas hostingas savaime neįjungia viešos prieigos.

## Reikalingas hostingas

- Python 3.12 arba Docker konteinerį palaikanti paslauga.
- PostgreSQL duomenų bazė su nuolatiniu saugojimu ir atsarginėmis kopijomis.
- HTTPS adresas, aplinkos kintamųjų / paslapčių saugykla ir programos paleidimo komanda.
- Išeinanti HTTPS prieiga, jeigu naudojama rinkos skelbimų paieška.

Vien statiniams failams arba tik PHP skirtas bendras hostingas šiai sistemai netinka. Prekių nuotraukos, sandėlis, privatūs vertinimai, nustatymai ir klientų užklausos saugomi PostgreSQL. Programos failų diske esantis laikinas katalogas nėra duomenų bazės pakaitalas.

## Konfigūracija

Reikšmes įrašykite hostingo paslapčių nustatymuose. Tikrų prisijungimų, slaptažodžių, duomenų bazės adresų su slaptažodžiu ar eksportų nedėkite į GitHub ir į Docker atvaizdą.

| Kintamasis | Reikšmė / paskirtis |
| --- | --- |
| `AUTO_PARTS_DATABASE_URL` | PostgreSQL jungtis. Perkeliant iš pradžių naudokite esamą autorizuotą bazę arba patikrintą jos kopiją. |
| `AUTO_PARTS_SESSION_SECRET` | Bent 32 simbolių atsitiktinė slapta reikšmė. Esamame hostinge jos be priežasties nekeiskite. |
| `AUTO_PARTS_PASSWORD_HASH` | Savininko pradinio prisijungimo PBKDF2-HMAC-SHA256 reikšmė formatu `salt_hex:iterations:digest_hex`. Leidžiama 600000–2000000 iteracijų. Slaptažodis nesaugomas tekstu. |
| `AUTO_PARTS_PUBLIC_ORIGIN` | Tikslus HTTPS svetainės adresas be kelio ir be galinio `/`, pavyzdžiui `https://jusu-domenas.lt`. Naudojamas užklausų kilmei ir telefono prisijungimo raktams tikrinti. |
| `AUTO_PARTS_WEBSITE_PUBLIC` | `0` – savininko privatus režimas. `1` – tik aiškiai patvirtinus viešą paleidimą ir paruošus tikrus kontaktus bei paslaugas. |
| `AUTO_PARTS_BACKUP_DIRECTORY` | Neprivaloma: operatoriaus paruoštas privatus nuolatinis kopijų katalogas. Valdymo paleidimo skiltyje rodoma paskutinio kopijavimo būsena; vien šio kelio įrašymas kopijų nepradeda. |
| `PORT` | Hostingo suteiktas prievadas; numatyta `10000`. Programa klausosi `0.0.0.0`. |
| `CLOUDFLARE_ACCOUNT_ID` | Neprivaloma: „Cloudflare“ paskyros ID, jei atpažinimo prijungimą valdo hostingas. |
| `CLOUDFLARE_AUTH_TOKEN` | Neprivaloma: tik šiai paskyrai suteiktas „Workers AI Read / Edit“ raktas. Abu „Cloudflare“ kintamieji nustatomi kartu. |

Esamos vertinimo eilės ar darbuotojų paslaptys gali likti dabartinėje hostingo paslapčių saugykloje. Jos nėra būtina klientų svetainės formai veikti ir neturi būti skelbiamos klientų dalyje.

## Nuotrauka, vertinimas ir patvirtinimas

Savininko skiltyje „Vertinimas“ įkeliama iki 6 prekės nuotraukų. Prijungus atpažinimo paslaugą fone bandoma parengti lietuvišką pavadinimą, aprašymą ir kainų pasiūlymą pagal tinkamus Lietuvos rinkai skirtų `.lt` svetainių skelbimus eurais. Jei pakankamų duomenų nėra, kainos neįrašomos spėjimo būdu. Juodraštis išsaugomas PostgreSQL, todėl jį galima atverti vėliau ar kitame telefone. Prekė į sandėlį įrašoma tik savininkui paspaudus „Patvirtinti ir įrašyti į sandėlį“; prieš tai galima pakeisti pavadinimą, aprašymą ir abi kainas.

Atpažinimui reikia atskiro savininko „Cloudflare Workers AI“ prijungimo. Jį galima įrašyti valdymo „Nustatymuose“, nesiunčiant rakto pokalbyje ir nededant jo į programos kodą. Prieš išsaugant atliekama tikra ryšio patikra. Duomenų bazėje raktas šifruojamas naudojant `AUTO_PARTS_SESSION_SECRET`; atsakymai naršyklei ir programos ZIP atsarginė kopija rakto negrąžina. Jei keičiamas šis session secret, reikia atpažinimą prijungti iš naujo. Pilnas `pg_dump` išsaugo šifruotą prijungimą tik kartu su tuo pačiu, saugiai perkeltu secret. Hostingo kintamieji, kai nustatyti, turi pirmenybę prieš valdymo nustatymus.

Naudojamas modelis `@cf/google/gemma-4-26b-a4b-it`. Siunčiamos tik riboto dydžio prekės nuotraukų peržiūros ir savininko nurodytas prekės pavadinimas, o ne klientų ar finansų registrai. Programa leidžia iki 60 kreipinių per UTC dieną, įskaitant prijungimo patikras. Tai papildoma programos riba, ne paslaugos nemokamos kvotos dydis. Savininkas turi pasirinkti „Workers Free“; programa mokamo plano neįjungia. Paslaugos limitai ar ryšio sutrikimai parodomi juodraštyje, nuotraukos lieka išsaugotos.

Kainų paieška tikrina originalius pasiūlymų puslapius Lietuvos rinkai skirtose `.lt` svetainėse ir priima tik eurais nurodytas kainas. Užsienio domenų ir kitų valiutų pasiūlymai į šį įvertinimą neįtraukiami; valiutų perskaičiavimas šioje paieškoje nenaudojamas. Domenas `.lt` savaime nepatvirtina pardavėjo fizinės vietos. Du ar daugiau skirtingų tinkamų pasiūlymų leidžia skaičiuoti medianą. Vienas tikslus aktyvus tokio pat modelio ir būklės pasiūlymas gali pateikti aiškiai pažymėtą preliminarią kainą. Greito pardavimo pasiūlymas yra 80 % rinkos orientyro. Naujos, naudotos ir pažeistos prekės, taip pat skirtingos komplektacijos nemaišomos; prieštaringi šaltinių duomenys ar pernelyg skirtingos kainos neleidžia automatiškai patvirtinti įvertinimo. Tai prašomos skelbimų kainos, ne patvirtintų sandorių vertės; pristatymas neįskaičiuotas. Neįskaitomas modelis, nepatikimas atpažinimas ar palyginamų pasiūlymų trūkumas palieka kainas tuščias su paaiškinimu. Tokį aprašymą galima išsaugoti ir papildyti tikromis savininko kainomis. Matomas ekranas nėra įrodymas, kad visos prekės funkcijos veikia.

Oficiali prijungimo dokumentacija: https://developers.cloudflare.com/workers-ai/get-started/rest-api/
Nemokama kvota ir planai: https://developers.cloudflare.com/workers-ai/platform/pricing/

## Paleidimas su Python

Diegimo komanda:

```bash
python -m pip install -r auto_parts_requirements.txt
```

Paleidimo komanda:

```bash
python auto_parts_server.py
```

Programa duomenų bazės lenteles paruošia papildomomis, esamų duomenų nešalinančiomis migracijomis. Prieš pirmą paleidimą PostgreSQL naudotojui turi būti suteiktos šios programos lentelių kūrimo ir įprasto skaitymo / rašymo teisės. Neatidarykite duomenų bazės visam internetui vien tam, kad perkeltumėte svetainę; naudokite hostingo palaikomą autorizuotą jungtį.

Hostingo HTTP būsenos patikrai naudokite kelią `/health`. Jis patikrina duomenų bazės ryšį ir grąžina `200`, kai sistema pasiekiama, arba `503`, kai duomenų bazė nepasiekiama. Atsakyme nėra prisijungimų ar verslo duomenų.

## Išorinė veikimo ir prieigos patikra

`auto_parts_monitor.py` yra savarankiškas, tik Python standartinės bibliotekos reikalaujantis įrankis. Jam nereikia savininko slaptažodžio, API rakto ar duomenų bazės jungties. Numatyta tikrinti `https://tazeris-auto-parts.onrender.com`; perkėlus svetainę nurodomas tikras naujas HTTPS adresas be kelio, prievado ar prisijungimo duomenų.

```bash
python auto_parts_monitor.py --origin https://tazeris-auto-parts.onrender.com --expect-site auto
```

Patikra anonimiškai siunčia tik `GET` užklausas: tikrina `/health`, neprisijungusio lankytojo `/api/session`, finansų, ataskaitų, nustatymų, klientų užklausų ir privačių vertinimų prieigos apsaugą bei svetainės režimą. Režimas `auto` priima tiek uždarą svetainę, tiek sąmoningai viešai paleistą svetainę; pastarosios `/api/website/config` ir `/svetaine` turi būti pasiekiami klientui. `--expect-site private` arba `--expect-site public` papildomai tikrina numatytą režimą. Privatiems savininko API abiem režimais būtinas anoniminis `401` atsakymas. `/valdymas` prisijungimo ekranas gali teisėtai grąžinti `200`, todėl jo būsenos kodas nenaudojamas kaip privačių duomenų apsaugos įrodymas.

Įrankis netikrina `/api/backup`, neeksportuoja duomenų ir neskaito privačių API atsakymų turinio net klaidingai gavęs `200`. Skaitomi tik riboto dydžio veikimo, sesijos ir viešo režimo JSON atsakymai; jų turinys į žurnalą nepatenka. Tikrinamas TLS sertifikatas ir adresas, neleidžiami peradresavimai, vietiniai arba privatūs DNS adresai; ryšys užmezgamas su prieš tai patikrintu IP. Aplinkos HTTP tarpinis serveris, naršyklės slapukai ir prisijungimo duomenys nenaudojami.

Vieno paleidimo trukmė ribojama maždaug 175 sekundėmis. Užmigusiai nemokamai paslaugai `/health` užklausai skiriama iki 60 sekundžių ir prireikus vienas pakartojimas. Likusios užklausos turi 10 sekundžių numatytą ribą, siunčiamos ne daugiau kaip trimis lygiagrečiais ryšiais ir nekartojamos. Tai periodinė gedimų patikra; ji nežada išlaikyti nemokamos paslaugos nuolat veikiančios.

Standartinėje išvestyje pateikiamas JSON su būsenomis, fiksuotais klaidų kodais ir UTC laiko žyma. Proceso baigimo kodai: `0` – visos patikros sėkmingos, `1` – nepavyko bent viena patikra, `2` – netinkama konfigūracija arba nepavyko paleisti įrankio. Klaidos pranešime nerodomi prisijungimai, klientų duomenys ar serverio atsakymų turinys.

Saugyklos `.github/workflows/autovalta-live-monitor.yml` numato patikrą kas valandą, 23 minutę, ir patikrą pakeitus monitoriaus failus `main` šakoje. Šiuo paruošimo etapu workflow tikisi privataus svetainės režimo. Viešo paleidimo metu jo `--expect-site` pakeičiamas į `public`, o perkeliant – atnaujinamas tikrinamas adresas. Tvarkaraštis pradeda veikti tik workflow esant numatytojoje šakoje ir įjungus GitHub Actions; naujausią tikrą rezultatą reikia vertinti pagal Actions vykdymo istoriją. Suplanuotas GitHub vykdymas gali vėluoti arba būti praleistas, o viešoje saugykloje po 60 dienų be saugyklos veiklos tvarkaraštis automatiškai išjungiamas. Todėl tai nėra sekundžių tikslumo arba be priežiūros garantuojama stebėsena. Nepavykusi užduotis pažymima kaip nesėkminga; šis įrankis pats nesiunčia SMS, el. laiškų ar telefono pranešimų. GitHub pranešimų gavimas priklauso nuo paskyros ir pranešimų nustatymų; suplanuoto darbo gavėjas susietas su paskutiniu cron tvarkaraštį pakeitusiu naudotoju. Oficialios taisyklės: [GitHub suplanuoti darbai](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).

2026-12-05 monitorius įjungtas numatytojoje `main` šakoje, įrašu `1dfca2ea2f4c143232718a1d4277e7ac9d769faf`. Pirmasis tikras GitHub Actions darbas `145702433743` sėkmingai patikrino 11 izoliuotų testų ir visas 10 veikiančios svetainės patikrų. Patvirtintas privatus režimas; pirmasis `/health` atsakymas užtruko apie 17,4 sekundės, visa išorinė patikra – apie 18 sekundžių. Tai konkretaus vykdymo rezultatas, o ne būsimo pasiekiamumo garantija.

Sėkminga anoniminė patikra patvirtina tik tuo metu patikrintą programos, duomenų bazės ir prieigos atsakymą. Ji neįrodo atsarginės kopijos buvimo, atkūrimo sėkmės, atpažinimo paslaugos prijungimo ar pranešimo gavimo telefone. Dėl šios patikros nereikia atidaryti tiesioginės PostgreSQL prieigos iš interneto.

Izoliuoti monitoriaus testai naudoja vietinį TLS serverį ir sintetinius duomenis; produkcinio adreso jie neliečia. Sertifikatų bandymo duomenims sukurti reikalinga `openssl` programa:

```bash
python -m unittest test_auto_parts_monitor -v
```

## Atsarginės kopijos ir atkūrimas

Paruoštas `auto_parts_recovery.py` įrankis, skirtas nuolatiniam hostingui: šifruota PostgreSQL kopija, paskutinių 14 kopijų saugojimas, vientisumo patikra, klaidų būsena ir atkūrimas tik į aiškiai patvirtintą tuščią bazę. `ops/` kataloge yra pasirenkamas kasdienio paleidimo šablonas. Visa konfigūracija ir patikrinto atkūrimo seka pateikta [AUTOVALTA-RECOVERY.md](AUTOVALTA-RECOVERY.md).

**Gamybinės kopijos nepradedamos automatiškai diegiant svetainę.** Reikia patvirtintos nuolatinės saugyklos, atskirai laikomo rakto, kopijuojamos bazės jungties ir įjungto tvarkaraščio. Šiame paruošimo etape patikrintas atkūrimas su sintetiniais duomenimis atskiroje vietinėje bazėje, ne gyvos bazės eksportas. Veikiančioje sistemoje privalu sąžiningai rodyti „nesukonfigūruota“, kol kopijavimas iš tiesų neparuoštas. Nemokamo konteinerio laikinas diskas netinka ilgalaikei kopijai.

## Paleidimas su Docker

Atvaizdo paruošimas iš saugyklos šaknies:

```bash
docker build -f Dockerfile.autovalta -t autovalta .
```

Hostinge nurodykite šį atvaizdą, portą `10000` ir aukščiau išvardytus aplinkos kintamuosius. Konteineris veikia atskiru, ne administratoriaus naudotoju. Docker atvaizdas neįtraukia eksportų, vietinių nustatymų ar kitų šios saugyklos projektų.

Vietiniam patikrinimui naudokite tik atskirą testinę bazę. Pavyzdys su jau saugiai paruoštu, į Git neįtrauktu aplinkos failu:

```bash
docker run --rm --env-file /saugus-kelias/autovalta.env -p 10000:10000 autovalta
```

Naršyklės savininko prisijungimui būtinas teisingai sukonfigūruotas HTTPS adresas. Slapukų ir prisijungimo apsaugų neišjunkite dėl vietinio bandymo.

## Perkėlimo seka

1. Padarykite esamos PostgreSQL bazės atsarginę kopiją. Programos atsisiunčiamas eksportas tinka duomenų peržiūrai; pilnam perkėlimui su prisijungimo raktais naudokite PostgreSQL `pg_dump` / `pg_restore` arba hostingo valdomą kopiją.
2. Naują paslaugą paleiskite su `AUTO_PARTS_WEBSITE_PUBLIC=0`, teisingu `AUTO_PARTS_PUBLIC_ORIGIN` ir autorizuota duomenų bazės jungtimi.
3. Jei bazė perkeliama, per galutinį kopijavimą sustabdykite duomenų keitimą senoje sistemoje. Patikrinkite prekių, originalių nuotraukų, pardavimų, finansų, nustatymų ir užklausų kiekius naujoje bazėje.
4. Prisijunkite savininko paskyra naujame adrese. Telefono prisijungimo raktas susietas su domenu: naujame domene gali reikėti vieną kartą prisijungti pradiniu slaptažodžiu ir iš naujo susieti telefoną. Seno domeno raktų neištrinkite, kol nauja prieiga nepatikrinta.
5. Patikrinkite svetainę telefone: katalogą, nuotraukos didinimą, užklausos su iki 3 nuotraukų išsaugojimą, jos matomumą valdyme ir būsenos pakeitimą. Patikrinkite atpažinimo prijungimą bei naujos nuotraukos kelią iki juodraščio. Pasikartojantis tos pačios užklausos ar prekės patvirtinimas neturi sukurti antro įrašo.
6. Tik patikrinę nukreipkite domeną į naują paslaugą. Seną paslaugą stabdykite tada, kai naujas adresas ir duomenys patikrinti.

## Viešas paleidimas vėliau

Savininkas nustatymuose įrašo tikrą kontaktinį telefoną, veiklos vykdytojo vardą / įmonės pavadinimą, paslaugų teritoriją ir realiai teikiamas paslaugas. El. paštas yra papildomas kontaktas ir nepakeičia telefono reikalavimo. Viešo režimo įjungimui reikalingi telefonas, veiklos vykdytojas, teritorija, bent viena įjungta paslauga, galiojantis HTTPS adresas, prieigos apsauga ir pasiekiama duomenų bazė. Transportavimo neįjunkite, kol nėra paruošto tralo ir patvirtinto paslaugos teikimo; aktyviai paslaugai būtini tikri transportavimo duomenys.

Nustatymuose taip pat galima įrašyti konkrečią supirkimo, dalių atsiėmimo, pristatymo ir atsiskaitymo tvarką (`buy_details`, `pickup_details`, `delivery_details`, `payment_details`). Tušti laukai nesukuria išgalvotų adresų, terminų, kainų ar įsipareigojimų. Klientui rodoma bendra susitarimo eiga, o savininko patvirtintos sąlygos ją papildo. Svetainės užklausa nėra automatiškai patvirtintas automobilio pirkimo ar transportavimo susitarimas.

Viešą režimą įjunkite tik atskirai nusprendę paleisti svetainę klientams. Patikrinkite anoniminį lankytoją: jis gali matyti tik patvirtintas parduodamas prekes ir pateikti užklausą, tačiau negali pasiekti savikainų, finansų, privačių vertinimų, klientų sąrašo, valdymo ar originalių nepriskirtų nuotraukų.

Atskiras Facebook / Skelbiu.lt publikavimas ir automatinis detalės atpažinimas iš nuotraukos turi savo prieigas bei priklausomybes. Vien svetainės perkėlimas jų neaktyvuoja.

## Patikra prieš perkėlimą

```bash
python -m compileall -q auto_parts*.py test_auto_parts*.py
python -m unittest discover -p 'test_auto_parts*.py' -v
git diff --check
```

PostgreSQL integraciniams testams reikalingas `AUTO_PARTS_TEST_DATABASE_URL`, nukreiptas tik į atskirą testinę bazę. Naršyklės patikrai reikalingas Chromium / Google Chrome ir Node. Nesant šių priklausomybių dalis testų gali būti praleista; praleistas testas nėra sėkmingos patikros įrodymas.

## Tiesioginės prekių nuorodos

Katalogo prekė turi adresą `/svetaine/dalys?preke=<uuid>`. Nuoroda atveria tos prekės nuotraukas, kainą, būseną ir susietą užklausos formą. Privačiame svetainės režime nuoroda neapeina prisijungimo. Viešame režime telefono dalinimosi langas atveriamas tik paspaudus „Dalintis“. Parduotoms prekėms nauja užklausa nesiūloma.

Viešame režime serveris į nuorodos HTML įrašo konkrečios prekės pavadinimą, pirmą viešą nuotrauką, aprašymą ir viešą pardavimo kainą. Taip pat pateikiami Open Graph, socialinių kortelių ir Product / Offer duomenys. Paslėptos, nežinomos ir seniau nei 30 dienų parduotos prekės neatskleidžiamos. Paieškos sistemų žemėlapyje yra aktyvūs puslapiai ir parduodamų prekių nuorodos. Privatus režimas išlieka uždaras; socialinė platforma negalės nuskaityti privataus puslapio kortelės. Platformos gali kurį laiką išsaugoti ankstesnę viešą peržiūrą savo talpykloje.

## Savininko pranešimai telefone

Valdymo nustatymuose yra skiltis „Pranešimai apie klientų užklausas“. Savininkas šiame telefone paspaudžia „Įjungti šiame įrenginyje“ ir suteikia naršyklės prašomą leidimą. Tuomet gali išsiųsti bandomąjį pranešimą ir įsitikinti, kad jis pasirodo telefono pranešimų juostoje. Leidimo už savininką programa nesuteikia. Kiekvienas įrenginys prijungiamas atskirai, iki 5 įrenginių viename svetainės adrese. Atskiras mokamas SMS ar el. pašto siuntimo planas nenaudojamas.

Palaikomos Google, Mozilla ir Apple Web Push paslaugos; pagrindinis telefono kelias — Chrome per HTTPS. Naršyklės, operacinės sistemos, interneto ryšio ir energijos taupymo nustatymai gali paveikti pranešimo gavimą. iPhone naršyklės gali reikalauti įdiegti svetainę į pradžios ekraną; tokia sąranka šiame etape telefonu nepatikrinta. Bandomasis pranešimas tikrinamas pačiame naudojamame įrenginyje, ne vien pagal serverio priimtą užklausą.

Tik nauja viešai pateikta kliento užklausa sukuria pranešimą savininkui. Privati bandymo užklausa pranešimo nesukuria. Pranešime yra bendras tekstas ir nuoroda į „Klientai“; kliento vardas, telefono numeris, žinutė ar nuotraukos nesiunčiami. Užklausa ir siuntimo eilės įrašas išsaugomi vienoje PostgreSQL transakcijoje, o pranešimas siunčiamas atskirai. Laikini ryšio sutrikimai kartojami ribotai, pasenęs įrenginio prijungimas išjungiamas. Gavėjo ekrane turi būti parodytas pats pranešimas — vien eilės ar teikėjo patvirtinimas neįrodo gavimo telefone.

VAPID privatus raktas ir įrenginių prenumeratos saugomi šifruoti naudojant esamą `AUTO_PARTS_SESSION_SECRET`. Jie negrąžinami naršyklei ir nepatenka į įprastą ZIP eksportą. Pilnai kopijuojant PostgreSQL reikia atskirai išsaugoti tą pačią session secret reikšmę. Pakeitus svetainės domeną, pranešimus naujame adrese reikia įjungti iš naujo. Paslaugos darbuotojas neprisideda prie privataus turinio talpyklos ir nesaugo valdymo puslapių neprisijungus.

Techninės nuorodos: https://developer.mozilla.org/en-US/docs/Web/API/PushManager/subscribe ir https://github.com/web-push-libs/pywebpush .
