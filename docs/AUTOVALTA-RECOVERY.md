# AUTOVALTA atsarginės kopijos ir atkūrimas

## Kas paruošta ir kas neįjungta

`auto_parts_recovery.py` paruošia pilną vienos PostgreSQL duomenų bazės kopiją, ją šifruoja ir leidžia atkurti į kitą tuščią bazę. Pateiktas kasdienio paleidimo šablonas. Šių failų įdiegimas savaime nepradeda kopijavimo: reikia operatoriaus parinktos nuolatinės saugyklos, atskiro šifravimo rakto, duomenų bazės prieigos ir įjungto tvarkaraščio.

Dabartinėje laikinoje aplinkoje gamybinė kopija nebuvo eksportuota, automatinis tvarkaraštis neįjungtas. Nemokamo žiniatinklio konteinerio laikinas diskas nėra atsarginių kopijų saugykla. Pasirinkto hostingo valdomos PostgreSQL kopijos ir atkūrimo galimybės turi būti patikrintos atskirai.

## Veikimas

- `pg_dump` sukuria nuoseklią vienos bazės `custom` formato kopiją, įskaitant lenteles, duomenis, nuotraukų baitus ir sekas. PostgreSQL naudotojai, viso klasterio nustatymai ir hostingo aplinkos paslaptys į ją neįtraukiami.
- Kopijos srautas iškart šifruojamas AES-256-GCM su nauju atsitiktiniu 12 baitų nonce. Nekuriamas atskiras nešifruotas kopijos failas.
- Galutinis failas turi `0600`, katalogas – `0700` teises. Visa šifruotos kopijos vientisumo žyma patikrinama prieš paskelbiant failą galutiniu. Nepavykęs bandymas neištrina ankstesnių gerų kopijų.
- Numatyta saugoti 14 paskutinių kopijų. Seno failo šalinimas vykdomas tik sukūrus ir patikrinus naują kopiją; liečiami tik šio įrankio kopijų failai.
- Šifravimo raktas saugomas atskirame privačiame faile. Jį reikia turėti ir atkuriant. Rakto praradimas reiškia, kad šių kopijų iššifruoti nepavyks.
- Atkūrimas vykdomas tik į aiškiai patvirtintą tuščią bazę. Įrankis nenaudoja `--clean`, nešalina bazės ir neperrašo joje esančių lentelių. Atkūrimo SQL vykdomas viena transakcija; klaidos atveju ji nepatvirtinama.
- Prieš atkūrimą kopija visiškai iššifruojama ir autentifikuojama privačiame laikiname faile. Šis laikinas failas pašalinamas užbaigus operaciją. Atkūrimo hostinge reikia pakankamai laisvos laikinos vietos; jautriai aplinkai parinkite šifruotą diską arba pakankamo dydžio privatų `tmpfs`.

Kasdienė kopija reiškia iki maždaug vienos paros duomenų atkūrimo intervalą, o ne atkūrimą iki bet kurios sekundės. Jei verslui reikia mažesnio praradimo lango, naudokite hostingo valdomą PostgreSQL nuolatinį kopijavimą ir atkūrimą laike. Kita kopija turi būti saugoma nuo pirminio serverio gedimo nepriklausančioje, operatoriaus patvirtintoje vietoje; kopija tame pačiame diske to neužtikrina. Šis įrankis duomenų niekur neišsiunčia.

## Priklausomybės ir nustatymai

Palaikomas Linux / POSIX hostas su Python ir `auto_parts_requirements.txt` priklausomybėmis. Reikia `pg_dump` bei `pg_restore` programų, suderinamų su šaltinio ir paskirties PostgreSQL versijomis. Rekomenduojami tos pačios pagrindinės versijos klientai kaip šaltinio bazė. Įprastas AUTOVALTA Docker atvaizdas šių administravimo programų neprideda; kopijavimą galima vykdyti atskirame operatoriaus valdomame procese.

| Nustatymas | Paskirtis |
| --- | --- |
| `AUTO_PARTS_BACKUP_DATABASE_URL` | Aiškiai parinkta kopijuojamos bazės jungtis. Įrankis automatiškai nenaudoja svetainės `AUTO_PARTS_DATABASE_URL`. |
| `AUTO_PARTS_BACKUP_DIRECTORY` | Nuolatinis privatus kopijų katalogas. Privalo priklausyti procesą vykdančiam naudotojui ir turėti `0700` teises. |
| `AUTO_PARTS_BACKUP_KEY_FILE` | Atskiro `0600` rakto failo absoliutus kelias; už kopijų katalogo ribų. |
| `AUTO_PARTS_PG_BIN_DIR` | Neprivaloma: absoliutus `pg_dump` ir `pg_restore` programų katalogas, jeigu jų nėra `PATH`. |
| `AUTO_PARTS_RESTORE_DATABASE_URL` | Tik atkūrimui: atskirai parinkta tuščios paskirties bazės jungtis. |

Jungtis ir paslaptis įrašykite hostingo paslapčių saugykloje arba privačiame aplinkos faile. Nekopijuokite jų į terminalo komandas, žurnalus, GitHub ar pokalbį. Kopijavimo raktas turi būti atskirai išsaugotas saugioje operatoriaus slaptažodžių / paslapčių saugykloje. Svetainės `AUTO_PARTS_SESSION_SECRET` taip pat saugomas ir perkeliamas atskirai; pilnoje bazės kopijoje esantys šifruoti prijungimai be to paties rakto neveiks.

## Komandos

Žemiau pateiktos komandos vykdomos tik jau paruošus aukščiau nurodytus privačius nustatymus. Jos nekuria hostingo plano ir nekeičia svetainės viešumo.

Vieną kartą sugeneruoti raktą, jo reikšmės nerodant ekrane:

```bash
python auto_parts_recovery.py keygen
```

Esamas rakto failas niekada neperrašomas. Jo katalogą operatorius turi paruošti privačiomis teisėmis ir atitinkamam naudotojui.

Sukurti ir patikrinti kopiją:

```bash
python auto_parts_recovery.py backup --retain 14
```

Patikrinti jau esamą failą (pavyzdžio pavadinimą pakeiskite tikru iš komandos rezultato):

```bash
python auto_parts_recovery.py verify /var/backups/autovalta/tikras-kopijos-failas.pgdump.enc
```

Patikrinti kopijavimo būseną:

```bash
python auto_parts_recovery.py status
```

`status` nerodo prisijungimų, katalogų, failų vardų ar klientų duomenų. Būsena `recent` reiškia, kad paskutinis bandymas sėkmingas, jo failas yra ir kopija ne senesnė kaip 26 valandos. Tai paskutinio vietinio kopijavimo rezultatas; ne atskiros saugyklos ar sėkmingo atkūrimo įrodymas. Kitos būsenos: `not_configured`, `unverified`, `failed`, `stale`. Komanda grąžina nesėkmės kodą, jeigu būsena nėra `recent`, todėl ją galima prijungti prie hostingo stebėsenos.

Atkurti tik į iš anksto sukurtą **tuščią atskirą** bazę, nustačius `AUTO_PARTS_RESTORE_DATABASE_URL`:

```bash
python auto_parts_recovery.py restore /var/backups/autovalta/tikras-kopijos-failas.pgdump.enc --confirm-database autovalta_restore
```

`autovalta_restore` turi tiksliai sutapti su paskirties bazės pavadinimu. Po atkūrimo paleiskite svetainę privačiu režimu ir patikrinkite prekių, originalių nuotraukų, finansų, užklausų, nustatymų bei savininko prieigos veikimą. Galutinį domeno nukreipimą atlikite tik įsitikinę, kad atkūrimas tinkamas. Atkurkite tik savo patikimus archyvus, nes PostgreSQL atkūrimas vykdo juose esančias duomenų bazės komandas.

### Po kopijos padarymo ištrinti klientų duomenys

Senesnėje kopijoje gali būti užklausų, kontaktų ir nuotraukų, kurie vėliau jau buvo ištrinti veikiančioje sistemoje. Atkūrimas neturi tyliai grąžinti šių duomenų į aktyvų naudojimą. Prieš atverdamas atkurtą svetainę klientams, savininkas arba jo įgaliotas operatorius sutikrina po kopijos datos žinomus ištrynimo įrašus ir prašymus. Atkurtoje privačioje sistemoje per savininko peržiūrą pakartotinai pašalinami atitinkami kontaktai, užklausos ir joms priklausančios nuotraukos. Nuotraukoms, kurias dar teisėtai naudoja kiti įrašai, taikoma programos nuorodų patikra.

Jei naujesni ištrynimo įrašai ar prašymai nepasiekiami, negalima teigti, kad ankstesni ištrynimai išsaugoti. Kol sutikrinimas nebaigtas, atkurta sistema lieka privačiame režime, o atkurtų kontaktų negalima naudoti susisiekimui su klientais. Pats atkūrimo įrankis vėlesnių prašymų iš kitų sistemų nesurenka ir jų automatiškai nepritaiko.

Ištrynimas veikiančioje duomenų bazėje savaime nepakeičia anksčiau sukurtų šifruotų kopijų. Kasdienės kopijos ir paskutinių 14 kopijų saugojimas taikomi tik iš tikrųjų sukonfigūravus bei įjungus nurodytą tvarkaraštį. Tai 14 kopijų limitas, o ne besąlyginė 14 kalendorinių dienų garantija; nutrūkus kopijavimui ankstesni failai automatiškai pagal amžių neištrinami. Kopijų prieigą, galiojantį saugojimo terminą ir ištrynimo prašymų sutikrinimą po atkūrimo prižiūri operatorius.

## Automatinis kasdienis paleidimas

`ops/autovalta-backup.service`, `ops/autovalta-backup.timer` ir `ops/autovalta-backup.env.example` yra Linux `systemd` šablonai. Tvarkaraštis: kasdien nuo 04:15 iki 04:30 Lietuvos laiku (`Europe/Vilnius`), išsaugoma 14 paskutinių kopijų. Laikmatis pats taiko vasaros ir žiemos laiką; kopijų būsenos failuose laiko žymos saugomos UTC. Šablonų keliai `/opt/autovalta`, `/etc/autovalta` ir `/var/backups/autovalta` pritaikomi tikram hostingui.

Operatorius paruošia `autovalta` naudotoją, privatų ilgalaikį katalogą ir rakto katalogą; įrašo tikrą jungtį į privatų `/etc/autovalta/backup.env`, sukuria raktą ir paleidžia pirmą kopiją bei atkūrimo bandymą. Tik tada galima įdiegti šablonus į `systemd` ir įjungti laikmatį:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now autovalta-backup.timer
sudo systemctl status autovalta-backup.timer
sudo systemctl start autovalta-backup.service
sudo systemctl status autovalta-backup.service
```

Šios komandos nėra automatiškai įvykdytos. Platformoje be `systemd` naudojamas jos operatoriaus patvirtintas užduočių planuoklis ir ta pati `backup` komanda. Nekurkite mokamos `cron` paslaugos ar naujos išorinės duomenų saugyklos be savininko pasirinkimo.

## Patikrintas atkūrimas su sintetiniais duomenimis

`test_auto_parts_recovery.py` tikrina šifravimą, vientisumo žymą, netinkamą raktą, failų teises, paslapčių nerodymą ir būsenų logiką. Integracinis testas priima tik `localhost` / `127.0.0.1` bazę `auto_parts_test`: joje sukuria dvi atskiras laikinas bazes, išsaugo sintetinį JSON bei nuotraukos baitus, sukuria kopiją, atkuria ir palygina duomenis bei sekų tęstinumą. Patikrina, kad netuščia paskirties bazė nepakeičiama, sena kopija išsaugoma nesėkmės metu ir taikomas kopijų skaičiaus limitas. Tik testui sukurtos bazės po bandymo pašalinamos.

```bash
python -m unittest test_auto_parts_recovery -v
```

Integracinei daliai reikalingi tikrai atskiras `AUTO_PARTS_TEST_DATABASE_URL` ir PostgreSQL klientai. Praleistas testas nėra sėkmingo atkūrimo įrodymas. Gamybinio duomenų atkūrimo šis testas neatlieka.

Oficialios techninės nuorodos: [pg_dump](https://www.postgresql.org/docs/current/app-pgdump.html), [pg_restore](https://www.postgresql.org/docs/current/app-pgrestore.html), [PostgreSQL kopijavimo būdai](https://www.postgresql.org/docs/current/backup.html), [GCM autentifikuotas šifravimas](https://cryptography.io/en/latest/hazmat/primitives/symmetric-encryption/).
