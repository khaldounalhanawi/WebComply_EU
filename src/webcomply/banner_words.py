# The words of a consent banner (DE / EN / FR), shared by the banner search's scripts (`banner_detector.py`) and the
# vision check's tree check (`vision_llm.py`). A banner talks about cookies or consent and holds a button or link with
# a consent answer. Both are needed: a footer link "Cookie settings" alone is not a banner.
TOPIC_WORDS = r"cookie|consent|einwilligung|zustimmung|datenschutz|privacy|privatsphäre|confidentialité|traceurs"
ANSWER_WORDS = (
	r"\b(akzeptieren|annehmen|zustimmen|einverstanden|ablehnen|verstanden|ok|accept|agree|allow|reject|decline|deny"
	r"|refuse|got it|accepter|refuser)\b"
)

# What a banner's button or link does, read from its accessible name (EN / DE, lowercase, single spaces), for the
# navigator (node 8). The navigator checks them in this order and the first match wins, so "Nur notwendige
# akzeptieren" is a reject and "Auswahl erlauben" (Cookiebot: confirm the boxes ticked in the banner) is a save, not an
# accept.
REJECT_LABELS = (
	r"\b(reject|decline|deny|refuse|disagree|disallow|opt[ -]?out)",
	r"\b(do not|don't) (accept|agree|consent|allow)\b",
	r"\bno,? thanks?( you)?\b",
	r"\bblock\b",
	r"\bcontinue without\b",
	r"\bwithout (accepting|consent|cookies|tracking)\b",
	r"\bonly( (allow|accept|use))?( (strictly|technically))? (necessary|essential|required|needed|functional)\b",
	r"\b(strictly )?(necessary|essential|required|functional)( cookies)? only\b",
	r"\b(ablehnen|verweigern|verbieten|untersagen|zurückweisen|widersprechen)",
	r"\blehne\b.*\bab\b",
	r"\bnicht (einverstanden|zustimmen|akzeptieren|annehmen|einwilligen|erlauben|zulassen|gestatten)\b",
	r"\b(stimme nicht zu|willige nicht ein)\b",
	r"\bnein,? danke\b",
	r"\b(weiter|fortfahren) ohne\b",
	r"\bohne (einwilligung|zustimmung|cookies|tracking)\b",
	r"\bkeine (cookies|einwilligung|zustimmung)\b",
	r"\bnur( die)?( technisch)? (notwendige|erforderliche|essenzielle|essentielle|benötigte|nötige|funktionale)",
	r"\b(notwendige|erforderliche|essenzielle|essentielle)n?( cookies)? (akzeptieren|zulassen|erlauben|verwenden)\b",
)
SAVE_LABELS = (
	r"\b(save|speichern)\b",
	r"\bconfirm( my)? (choices?|selection|preferences)\b",
	r"\b(allow|accept) select(ed|ion)\b",
	r"\bauswahl (erlauben|zulassen|bestätigen|übernehmen|akzeptieren)\b",
)
SETTINGS_LABELS = (
	r"\b(settings|preferences|customi[sz]e|manage|options|configure|personali[sz]e|choose|purposes|vendors|details)\b",
	r"(einstellung|anpassen|verwalten|optionen|konfigur|auswahlmöglichkeit|individuell|präferenz|zwecke)",
	r"\bmehr auswahl\b",
)
ACCEPT_LABELS = (
	r"\b(accept|agree|allow|consent|ok|okay|got it|understood|i understand)\b",
	r"(akzeptier|annehmen|zustimm|einverstanden|zulassen|erlauben|einwillig|verstanden)",
	r"\bstimme\b.*\bzu\b",
	r"\balles klar\b",
)
PRIVACY_LABELS = (
	r"\b(privacy|data protection)\b",
	r"\bcookie[ -]?(policy|notice|statement)\b",
	r"(datenschutz|cookie[ -]?(richtlinie|erklärung|hinweise))",
)
