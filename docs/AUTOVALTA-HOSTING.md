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
| `PORT` | Hostingo suteiktas prievadas; numatyta `10000`. Programa klausosi `0.0.0.0`. |
| `CLOUDFLARE_ACCOUNT_ID` | Neprivaloma: „Cloudflare“ paskyros ID, jei atpažinimo prijungimą valdo hostingas. |
| `CLOUDFLARE_AUTH_TOKEN` | Neprivaloma: tik šiai paskyrai suteiktas „Workers AI Read / Edit“ raktas. Abu „Cloudflare“ kintamieji nustatomi kartu. |

Esamos vertinimo eilės ar darbuotojų paslaptys gali likti dabartinėje hostingo paslapčių saugykloje. Jos nėra būtina klientų svetainės formai veikti ir neturi būti skelbiamos klientų dalyje.

## Nuotrauka, vertinimas ir patvirtinimas

Savininko skiltyje „Vertinimas“ įkeliama iki 6 prekės nuotraukų. Fone veikiantis darbuotojas parengia lietuvišką pavadinimą, aprašymą ir palyginamų pasaulio rinkos pasiūlymų kainas. Juodraštis išsaugomas PostgreSQL, todėl jį galima atverti vėliau ar kitame telefone. Prekė į sandėlį įrašoma tik savininkui paspaudus „Patvirtinti ir įrašyti į sandėlį“; prieš tai galima pakeisti pavadinimą, aprašymą ir abi kainas.

Atpažinimui reikia atskiro savininko „Cloudflare Workers AI“ prijungimo. Jį galima įrašyti valdymo „Nustatymuose“, nesiunčiant rakto pokalbyje ir nededant jo į programos kodą. Prieš išsaugant atliekama tikra ryšio patikra. Duomenų bazėje raktas šifruojamas naudojant `AUTO_PARTS_SESSION_SECRET`; atsakymai naršyklei ir programos ZIP atsarginė kopija rakto negrąžina. Jei keičiamas šis session secret, reikia atpažinimą prijungti iš naujo. Pilnas `pg_dump` išsaugo šifruotą prijungimą tik kartu su tuo pačiu, saugiai perkeltu secret. Hostingo kintamieji, kai nustatyti, turi pirmenybę prieš valdymo nustatymus.

Naudojamas modelis `@cf/google/gemma-4-26b-a4b-it`. Siunčiamos tik riboto dydžio prekės nuotraukų peržiūros ir savininko nurodytas prekės pavadinimas, o ne klientų ar finansų registrai. Programa leidžia iki 60 kreipinių per UTC dieną, įskaitant prijungimo patikras. Tai papildoma programos riba, ne paslaugos nemokamos kvotos dydis. Savininkas turi pasirinkti „Workers Free“; programa mokamo plano neįjungia. Paslaugos limitai ar ryšio sutrikimai parodomi juodraštyje, nuotraukos lieka išsaugotos.

Kainų paieška tikrina originalius produktų puslapius visame pasaulyje. Kitų valiutų pasiūlymai perskaičiuojami į eurus pagal ne senesnį kaip 7 dienų ECB kursą; išsaugoma originalo kaina, valiuta, kurso data ir šaltinis. Du ar daugiau skirtingų tinkamų pasiūlymų leidžia skaičiuoti medianą. Vienas tikslus aktyvus tokio pat modelio ir būklės pasiūlymas gali pateikti aiškiai pažymėtą preliminarią kainą. Greito pardavimo pasiūlymas yra 80 % rinkos orientyro. Naujos, naudotos ir pažeistos prekės, taip pat skirtingos komplektacijos nemaišomos. Tai prašomos skelbimų kainos, ne patvirtintų sandorių vertės; pristatymas ir importo mokesčiai nepridedami. Neįskaitomas modelis, nepatikimas atpažinimas ar palyginamų pasiūlymų trūkumas palieka kainas tuščias su paaiškinimu. Tokį aprašymą galima išsaugoti ir papildyti tikromis savininko kainomis. Matomas ekranas nėra įrodymas, kad visos prekės funkcijos veikia.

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

Savininkas nustatymuose įrašo tikrą telefoną arba el. paštą, veiklos vykdytojo vardą / įmonės pavadinimą, paslaugų teritoriją ir realiai teikiamas paslaugas. Viešo režimo įjungimui reikalingi šie kontaktai, veiklos vykdytojas, bent viena įjungta paslauga ir pasiekiama duomenų bazė. Transportavimo neįjunkite, kol nėra paruošto tralo ir patvirtinto paslaugos teikimo. Svetainės užklausa nėra automatiškai patvirtintas automobilio pirkimo ar transportavimo susitarimas.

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
