"""Private, read-only organic advertising calendar.

The plan rolls over every 24 hours (UTC), including after a sleeping host wakes.
It never creates a publication job, sends a request to a social network, or
spends money. Only the authenticated administrator can read it.
"""
from datetime import datetime, timedelta, timezone

# Original AUTOVALTA logo is rendered by the existing image delivery route.
# Each slot is a text and typographic visual concept, not an actual published ad.
BUY = (
    ("Parduodate automobilį?", "Įvairios būklės automobiliai", "Svarstome nebrangius įvairios būklės automobilius. Kiekvieną pasiūlymą vertiname individualiai."),
    ("Automobilis nebevažiuoja?", "Sugedę ir nevažiuojantys", "Jeigu automobilis sugedęs ar ilgiau stovi nenaudojamas, pateikite jo duomenis individualiam įvertinimui."),
    ("Daužtas automobilis", "Pasiūlykite po eismo įvykio", "Svarstome automobilius su kėbulo ir kitais defektais. Aprašykite pažeidimus ir pridėkite nuotraukų."),
    ("Nebenaudojamas automobilis", "Senas automobilis? Aptarkime", "Turite seną ar nebereikalingą automobilį? Pateikite pasiūlymą, įvertinsime jo būklę ir galimybes."),
    ("Automobilis su defektais", "Variklis, kėbulas, kiti gedimai", "Domina automobiliai su įvairiais techniniais ir kosmetiniais trūkumais. Įvertinimas priklauso nuo faktinės būklės."),
    ("Norite parduoti automobilį?", "Važiuojantys ir nevažiuojantys", "Svarstome tiek važiuojančius, tiek nevažiuojančius nebrangius automobilius. Pirkimas sutariamas individualiai."),
    ("Pateikite savo pasiūlymą", "Automobilio supirkimo užklausa", "Planuojate parduoti automobilį? Atsiųskite informaciją apie jį ir pageidaujamą kainą. Įvertinsime pasiūlymą.")
)
TRANSPORT = (
    ("Automobilio transportavimas", "Maršrutas derinamas individualiai", "Reikia pervežti automobilį? Pateikite informaciją apie maršrutą ir transporto priemonę."),
    ("Nevažiuojantis automobilis", "Pervežimo galimybės pagal būklę", "Jeigu automobilis nevažiuoja, nurodykite jo būklę, paėmimo sąlygas ir kelionės tikslą."),
    ("Automobilis iš kitos vietos", "Transportavimo užklausa", "Planuojate atsigabenti automobilį? Suderinkime maršrutą, datą ir transportavimo galimybes."),
    ("Sugedusio automobilio pervežimas", "Aptarkime paėmimo sąlygas", "Pateikite automobilio matmenis, būklę ir paėmimo vietą, kad būtų galima įvertinti transportavimo sąlygas."),
    ("Planuojate automobilio pervežimą?", "Iš taško A į tašką B", "Pateikite kelionės pradžią ir tikslą. Transportavimo laikas ir kaina derinami individualiai."),
    ("Automobilio pristatymas", "Pervežimas pagal užklausą", "Reikia pristatyti automobilį į kitą vietą? Aptarkime transporto priemonę, maršrutą ir pageidaujamą datą."),
    ("Transportavimo pasiūlymas", "Individualus maršruto įvertinimas", "Atsiųskite informaciją apie planuojamą pervežimą. Galimybes ir sąlygas įvertinsime pagal konkrečią užklausą.")
)
CTA = {"buy": "Nurodykite markę, modelį, metus, vietą, būklę ir pageidaujamą kainą. Pridėkite nuotraukų.",
       "transport": "Nurodykite paėmimo ir pristatymo vietą, transporto priemonės tipą, būklę ir pageidaujamą laiką."}


def plan(config, now=None):
    """No mutation or outbound integration; derive the next seven private slots."""
    from auto_parts_website import _contacts
    now = datetime.now(timezone.utc) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Timezone-aware plan date required")
    start = now.astimezone(timezone.utc).date()
    phone, _ = _contacts(config)
    territory = config.get("territory", "")
    territory = territory.strip() if isinstance(territory,str) else ""
    brand = config.get("name", "AUTOVALTA")
    brand = brand.strip() if isinstance(brand,str) and brand.strip() else "AUTOVALTA"
    services = config.get("services", {})
    flags = config.get("advertising_plan", {"buy":True,"transport":False})
    services = services if isinstance(services,dict) else {}
    flags = flags if isinstance(flags,dict) else {}
    tral = config.get("transport_details", "")
    tral_ready = isinstance(tral,str) and bool(tral.strip())
    groups = {}
    for service, templates in (("buy", BUY), ("transport", TRANSPORT)):
        enabled = flags.get(service) is True and services.get(service) is True
        if not enabled:
            notice = "Privatus šios veiklos planavimas išjungtas nustatymuose."
        elif service=="transport" and not (phone and territory and tral_ready):
            enabled = False
            notice = "Transportavimo planas išjungtas: reikia telefono, paslaugų teritorijos ir tralo duomenų."
        else:
            notice = ("Privatus planas. Kontaktas nurodytas tik administratoriaus peržiūrai; skelbti neleidžiama."
                      if phone and territory else
                      "Privatus planas. Trūksta telefono arba teritorijos; juodraščiai nepaskelbti.")
        drafts = []
        if enabled:
            for offset in range(7):
                day = start + timedelta(days=offset)
                slot = day.toordinal() % len(templates)
                headline, visual, copy = templates[slot]
                lines = [brand + " | " + headline, copy, CTA[service]]
                if territory:
                    lines.append("Teritorija: " + territory)
                if phone:
                    lines.append("Kontaktas: " + phone)
                drafts.append(dict(date=day.isoformat(), headline=headline, visual_caption=visual,
                                   tone=slot%3, text="\n\n".join(lines)))
        groups[service] = dict(enabled=enabled, notice=notice, drafts=drafts)
    return dict(mode="private_draft", publication_enabled=False, paid_advertising=False,
                date=start.isoformat(), services=groups)
