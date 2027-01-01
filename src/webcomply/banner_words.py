# The words of a consent banner (DE / EN / FR), shared by the banner search's scripts (`banner_detector.py`) and the
# vision check's tree check (`vision_llm.py`). A banner talks about cookies or consent and holds a button or link with
# a consent answer. Both are needed: a footer link "Cookie settings" alone is not a banner.
TOPIC_WORDS = r"cookie|consent|einwilligung|zustimmung|datenschutz|privacy|privatsphäre|confidentialité|traceurs"
ANSWER_WORDS = (
	r"\b(akzeptieren|annehmen|zustimmen|einverstanden|ablehnen|verstanden|ok|accept|agree|allow|reject|decline|deny"
	r"|refuse|got it|accepter|refuser)\b"
)

# What a banner's button or link does (EN / DE), for the navigator (node 8a). Tight on purpose (user, 2026-12-31): a
# label counts only when the whole label fits, after lowercasing, joining spaces and trimming punctuation at its ends,
# so "AKTIVIEREN" named "… Datenschutz-Einstellungen akzeptieren" is no settings button. Anything else is `other`, and
# the button LLM is asked when the lists leave a doubt: a wrong meaning is acted on, an unknown one is asked about.
# Only the privacy list matches anywhere in a label: a privacy link is never clicked.
REJECT_LABELS = (
	r"^(alle |alles )?((nicht (unbedingt )?(notwendigen?|erforderlichen?)|optionalen?|zusätzlichen?) )?"
	r"(cookies )?ablehnen$",
	r"^nur (technisch |unbedingt )?(notwendige|erforderliche|essenzielle|essentielle|funktionale)"
	r"( cookies| technologien)?( (akzeptieren|zulassen|erlauben|verwenden))?$",
	r"^(reject|decline|deny|refuse|disallow|block)( all)?( (optional|additional|non-essential|non-necessary))?"
	r"( cookies)?$",
	r"^(accept |allow |use )?only (strictly )?(necessary|essential|required|functional)( cookies)?$",
	r"^(accept |allow |use )?(strictly )?(necessary|essential|required|functional)( cookies)? only$",
	r"^(continue|browse) without (accepting|consent|cookies)$",
	r"^(weiter|fortfahren) ohne (einwilligung|zustimmung|cookies)$",
	r"^ohne (einwilligung|zustimmung|cookies) (weiter|fortfahren)$",
	r"^(ich )?(lehne ab|bin nicht einverstanden|stimme nicht zu|willige nicht ein)$",
	r"^nicht (zustimmen|einverstanden|akzeptieren|annehmen|einwilligen|zulassen|erlauben|gestatten)$",
	r"^((alle |cookies )?(verbieten|untersagen|zurückweisen|widersprechen)|keine cookies)$",
	r"^(nein,? danke|no,? thanks?( you)?)$",
	r"^(do not|don't) (accept|agree|consent|allow)$",
)
SAVE_LABELS = (
	r"^((meine )?(auswahl|einstellungen|präferenzen) )?(speichern|bestätigen|übernehmen)$",
	r"^(auswahl|ausgewählte) (erlauben|zulassen|akzeptieren)$",  # Cookiebot, bmw.de: confirm what is ticked
	r"^speichern (&|und) (zurück|schließen)$",  # cinestar.de (Sourcepoint)
	r"^(save|confirm)( my)?( (settings|preferences|choices|selection))?$",
	r"^(allow|accept) (selection|selected)$",
)
SETTINGS_LABELS = (
	r"^((cookie|datenschutz|privatsphäre|einwilligungs)[- ]?)?(einstellungen|präferenzen|optionen)"
	r"( (anpassen|ändern|verwalten|festlegen))?$",
	r"^(auswahl|cookies|entscheidungen) (anpassen|ändern|verwalten)$",
	r"^anpassen$",
	r"^(mehr (optionen|auswahl|auswahlmöglichkeiten|einstellungen)|individuelle (datenschutz)?einstellungen)$",
	r"^((cookies?|privacy|consent) )?(settings|preferences|options)$",
	r"^(manage|change|customi[sz]e|adjust)( (cookies?|settings|preferences|options|choices|my preferences))?$",
	r"^more options$",
	r"^((cookie-?)?details( anzeigen)?|show details)$",
)
ACCEPT_LABELS = (
	r"^(alle |alles )?(cookies )?(akzeptieren|annehmen|zulassen|erlauben)( und (weiter|schließen|fortfahren))?$",
	r"^(accept|allow|agree)( all| to all)?( additional)?( cookies)?( and (continue|close))?$",
	r"^(ich stimme zu|(alle |allem )?zustimmen( und weiter)?|(ich bin )?einverstanden|einwilligen)$",
	r"^(ok|okay|got it|verstanden|alles klar|i agree|i accept|understood)$",
)
PRIVACY_LABELS = (
	r"\b(privacy|data protection|impressum|imprint|legal notice)\b",
	r"\bcookie[ -]?(policy|notice|statement)\b",
	r"(datenschutz|cookie[ -]?(richtlinie|erklärung|hinweise))",
)
LABEL_ENDS = " .,!:;>›»&*|"  # trimmed from a label's ends: "EINSTELLUNGEN ÄNDERN >", "& Cookie Policy"
