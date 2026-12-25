# The words of a consent banner (DE / EN / FR), shared by the banner search's scripts (`banner_detector.py`) and the
# vision check's tree check (`vision_llm.py`). A banner talks about cookies or consent and holds a button or link with
# a consent answer. Both are needed: a footer link "Cookie settings" alone is not a banner.
TOPIC_WORDS = r"cookie|consent|einwilligung|zustimmung|datenschutz|privacy|privatsphäre|confidentialité|traceurs"
ANSWER_WORDS = (
	r"\b(akzeptieren|annehmen|zustimmen|einverstanden|ablehnen|verstanden|ok|accept|agree|allow|reject|decline|deny"
	r"|refuse|got it|accepter|refuser)\b"
)
