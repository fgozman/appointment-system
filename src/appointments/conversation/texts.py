"""Fixed conversation replies (SPEC 12.1 `write_reply`: a template when the reply is fixed).

Replies are produced as `(key, values)` and rendered here in the session language; built-in
texts exist in English and Romanian. Values are already formatted strings.
"""

from collections.abc import Mapping

EN: dict[str, str] = {
    "greeting": "Hello! This is {company}. How can I help? Pick a service or tell me what "
    "you need.",
    "choose_service": "Which service would you like?",
    "choose_service_ambiguous": "Which of these do you mean?",
    "not_understood": "Sorry, I did not understand.",
    "ask_field": "Please tell me: {label}.",
    "choose_resource": "Who would you like? You can also pick anyone.",
    "slots": "Free times for {service} ({time_zone}){fee}. You can also write another day "
    '(e.g. "Friday afternoon"):',
    "nearest_slots_or_waitlist": "There is nothing free then. Pick one of the nearest free "
    "times for {service} ({time_zone}){fee}, or join the waitlist and we will message you "
    'when a time frees up. You can also write another day (e.g. "Friday afternoon"):',
    "nearest_slots": "We have no appointment times then. The nearest free times for "
    '{service} ({time_zone}){fee}. You can also write another day (e.g. "Friday afternoon"):',
    "no_slots": "There are no free times for {service} at the moment.",
    "offer_waitlist": "Would you like to join the waitlist? We will message you when a "
    "time frees up.",
    "summary": "Please confirm: {service} with {resource} on {start_local} ({time_zone})"
    "{location}{fee}. Contact: {contact}. You can cancel or reschedule up to {cutoff} "
    "minutes before.",
    "booked": "Booked! Your reference is {reference_code}: {service} on {start_local} "
    "({time_zone}).",
    "slot_lost": "Sorry, that time is no longer available. The nearest free times "
    "({time_zone}); you can also write another day:",
    "booking_failed": "Sorry, the booking could not be completed. {detail}",
    "waitlist_joined": "You are on the waitlist for {service} from {from_local} to "
    "{until_local} ({time_zone}). We will message you if a time frees up.",
    "waitlist_failed": "Sorry, you could not join the waitlist. {detail}",
    "waitlist_declined": "All right. Is there anything else I can help with?",
    "existing": "You already have {service} on {start_local} ({time_zone}), reference "
    "{reference_code}. Would you like to keep it, reschedule it or book another?",
    "existing_kept": "Fine, your appointment {reference_code} stays as it is.",
    "rescheduled": "Rescheduled! Your new reference is {reference_code}: {service} on "
    "{start_local} ({time_zone}).",
    "past_cutoff": "It is too late to change this appointment online; the company has been "
    "told and will contact you.",
    "label_keep": "Keep it",
    "label_reschedule": "Reschedule",
    "label_another": "Book another",
    "offer_gone": "Sorry, this offer is no longer available. You stay on the waitlist.",
    "offer_declined": "All right, you stay on the waitlist.",
    "handed_off": "Sorry, I could not help with this. A member of staff will contact you.",
    "faq_answer": "{answer}",
    "faq_unknown": "Sorry, I don't have an answer to that. The staff can help you.",
    "fee": ", fee {fee}",
    "location": ", at {location}",
    "label_confirm": "Confirm",
    "label_change": "Choose another time",
    "label_any": "Anyone",
    "label_waitlist_join": "Join the waitlist",
    "label_waitlist_no": "No, thanks",
    "label_next_day": "Next free day ({day})",
    "label_slot": "{start_local}",
    "label_name": "{name}",
    "client_limit": "You already have the most active appointments allowed for this service.",
    "client_restricted": "Online booking is not available for you. {detail}",
    "waitlist_limit": "You are already on the most waitlists allowed.",
    "outside_schedule": "There are no appointment times in that period.",
    "booking_window": "That time can no longer be booked.",
}

RO: dict[str, str] = {
    "greeting": "Bună ziua! Aici {company}. Cu ce vă putem ajuta? Alegeți un serviciu sau "
    "spuneți-ne ce doriți.",
    "choose_service": "Ce serviciu doriți?",
    "choose_service_ambiguous": "La care dintre acestea vă referiți?",
    "not_understood": "Ne pare rău, nu am înțeles.",
    "ask_field": "Vă rugăm să ne spuneți: {label}.",
    "choose_resource": "Pe cine preferați? Puteți alege și pe oricine.",
    "slots": "Ore libere pentru {service} ({time_zone}){fee}. Puteți scrie și altă zi "
    "(ex. „vineri după-amiază”):",
    "nearest_slots_or_waitlist": "Nu este nimic liber atunci. Alegeți una dintre cele mai "
    "apropiate ore libere pentru {service} ({time_zone}){fee} sau intrați pe lista de "
    "așteptare și vă scriem când se eliberează o oră. Puteți scrie și altă zi "
    "(ex. „vineri după-amiază”):",
    "nearest_slots": "Nu avem ore de programare atunci. Cele mai apropiate ore libere pentru "
    "{service} ({time_zone}){fee}. Puteți scrie și altă zi (ex. „vineri după-amiază”):",
    "no_slots": "Momentan nu sunt ore libere pentru {service}.",
    "offer_waitlist": "Doriți să intrați pe lista de așteptare? Vă scriem când se "
    "eliberează o oră.",
    "summary": "Vă rugăm să confirmați: {service} cu {resource} pe {start_local} "
    "({time_zone}){location}{fee}. Contact: {contact}. Puteți anula sau reprograma cu cel "
    "puțin {cutoff} minute înainte.",
    "booked": "Programare făcută! Referința dvs. este {reference_code}: {service} pe "
    "{start_local} ({time_zone}).",
    "slot_lost": "Ne pare rău, ora nu mai este disponibilă. Cele mai apropiate ore libere "
    "({time_zone}); puteți scrie și altă zi:",
    "booking_failed": "Ne pare rău, programarea nu a putut fi făcută. {detail}",
    "waitlist_joined": "Sunteți pe lista de așteptare pentru {service} între {from_local} și "
    "{until_local} ({time_zone}). Vă scriem dacă se eliberează o oră.",
    "waitlist_failed": "Ne pare rău, nu ați putut intra pe lista de așteptare. {detail}",
    "waitlist_declined": "Bine. Vă mai putem ajuta cu ceva?",
    "existing": "Aveți deja {service} pe {start_local} ({time_zone}), referința "
    "{reference_code}. Doriți să o păstrați, să o reprogramați sau să faceți alta?",
    "existing_kept": "Bine, programarea {reference_code} rămâne neschimbată.",
    "rescheduled": "Reprogramare făcută! Noua referință este {reference_code}: {service} pe "
    "{start_local} ({time_zone}).",
    "past_cutoff": "Este prea târziu pentru a modifica online această programare; firma a fost "
    "anunțată și vă va contacta.",
    "label_keep": "O păstrez",
    "label_reschedule": "Reprogramez",
    "label_another": "Fac alta",
    "offer_gone": "Ne pare rău, oferta nu mai este disponibilă. Rămâneți pe lista de așteptare.",
    "offer_declined": "Bine, rămâneți pe lista de așteptare.",
    "handed_off": "Ne pare rău, nu v-am putut ajuta. Un coleg vă va contacta.",
    "faq_answer": "{answer}",
    "faq_unknown": "Ne pare rău, nu avem un răspuns la această întrebare. Personalul vă "
    "poate ajuta.",
    "fee": ", tarif {fee}",
    "location": ", la {location}",
    "label_confirm": "Confirm",
    "label_change": "Altă oră",
    "label_any": "Oricine",
    "label_waitlist_join": "Intru pe lista de așteptare",
    "label_waitlist_no": "Nu, mulțumesc",
    "label_next_day": "Următoarea zi liberă ({day})",
    "label_slot": "{start_local}",
    "label_name": "{name}",
    "client_limit": "Aveți deja numărul maxim de programări active pentru acest serviciu.",
    "client_restricted": "Programarea online nu vă este disponibilă. {detail}",
    "waitlist_limit": "Sunteți deja pe numărul maxim de liste de așteptare.",
    "outside_schedule": "Nu avem ore de programare în acea perioadă.",
    "booking_window": "Ora aceasta nu mai poate fi programată.",
}

TEXTS: dict[str, dict[str, str]] = {"en": EN, "ro": RO}
DEFAULT_LANGUAGE = "en"


def has_texts(language: str) -> bool:
    return language in TEXTS


# Optional parts: rendered with their own text when they have a value, else left out.
OPTIONAL_PARTS = ("fee", "location")


def render(key: str, values: Mapping[str, str], language: str) -> str:
    """`code` (an error code) becomes `detail`, the text of that code if there is one."""
    texts = TEXTS.get(language, TEXTS[DEFAULT_LANGUAGE])
    shown = dict(values)
    for part in OPTIONAL_PARTS:
        if part in shown:
            shown[part] = texts[part].format(**{part: shown[part]}) if shown[part] else ""
    if "code" in shown:
        shown["detail"] = texts.get(shown.pop("code"), "")
    return texts[key].format_map(shown).strip()
