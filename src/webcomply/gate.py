import logging
import re
from typing import Literal, NamedTuple

from webcomply.gate_llm import GateAgent, ask_gate_llm
from webcomply.records import FirstLook, GateResult, LlmCallRecord

log = logging.getLogger(__name__)

# A challenge or error page has little text. A real page that happens to contain the same words is longer.
SHORT_PAGE_CHARS = 1000
NEAR_EMPTY_CHARS = 200  # V5u: text alone can't confirm such a page as real
REAL_PAGE_CHARS = 3000  # block pages with a long explanation reach 1,400 (adidas), and still load tag managers
LONG_PAGE_CHARS = 5000  # cost saver: V5 is skipped for a long page with normal traffic and no overlay
NORMAL_THIRD_PARTY_SITES = 3  # challenge and error pages rarely contact more than one or two other sites


class Signature(NamedTuple):
	"""A sign of a bot-protection page (V2), searched in the
	lowercased page code or request and frame addresses."""

	vendor: str | None  # None: a general sign that fits any site, not one vendor's
	status: Literal["captcha", "blocked"]
	place: Literal["html", "url"]
	pattern: str  # regular expression
	label: str  # for the reason, e.g. "Cloudflare challenge page"
	short_page_only: bool = False  # the widget also sits on normal pages (login forms), so only a short page counts


CAPTCHA_FORM = r"<form[^>]*\saction\s*=\s*[\"']?[^\"'\s>]*captcha"  # a form whose `action` address has "captcha"

# Only signs of a challenge or block page, never a vendor's script alone: protected sites load those on every page.
# The first match wins, so a vendor's block page comes before its captcha.
SIGNATURES = [
	Signature("Cloudflare", "blocked", "html", r"id=[\"']cf-error-details[\"']", "Cloudflare error page"),
	Signature("Cloudflare", "captcha", "html", r"_cf_chl_opt", "Cloudflare challenge page"),
	Signature("Cloudflare", "captcha", "url", r"/orchestrate/chl_page/", "Cloudflare challenge page"),
	Signature("Akamai", "blocked", "html", r"errors\.edgesuite\.net", "Akamai 'Access Denied' page"),
	Signature("Imperva", "blocked", "html", r"incapsula incident id", "Imperva block page"),
	Signature("DataDome", "blocked", "url", r"captcha-delivery\.com/captcha/.*[?&]t=bv", "DataDome block page"),
	Signature("DataDome", "captcha", "url", r"captcha-delivery\.com/(captcha|interstitial)/", "DataDome challenge"),
	Signature("HUMAN", "captcha", "html", r"id=[\"']px-captcha[\"']", "HUMAN (PerimeterX) challenge"),
	# Visible checkbox widgets only (`size=normal`, `frame=checkbox`); the invisible ones never ask the visitor.
	Signature("reCAPTCHA", "captcha", "url", r"/recaptcha/(api2|enterprise)/anchor\?.*size=normal", "reCAPTCHA", True),
	Signature("hCaptcha", "captcha", "url", r"hcaptcha\.com/captcha/.*frame=checkbox(?!-invisible)", "hCaptcha", True),
	# A site's own bot check: a short page whose form sends its answer to a captcha address (e.g. a "continue" button
	# posting to `/errors/validateCaptcha`). Last, so a known vendor's sign names the vendor first.
	Signature(None, "captcha", "html", CAPTCHA_FORM, "captcha form on a short page", True),
]

# V3, checked on short pages and on overlay text. Lowercase; curly apostrophes in the page text are made straight first.
CAPTCHA_PHRASES = [
	"verify you are human",
	"verify that you are human",
	"are you a robot",
	"unusual traffic",
	"press & hold",
	"bestätigen sie, dass sie ein mensch sind",
	"sind sie ein mensch",
	"bist du ein mensch",
	"ungewöhnlichen datenverkehr",
]
ERROR_PHRASES = [
	"access denied",
	"you have been blocked",
	"request blocked",
	"403 forbidden",
	"can't be reached",
	"cannot be reached",
	"page not found",
	"service unavailable",
	"temporarily unavailable",
	"internal server error",
	"bad gateway",
	"too many requests",
	"something went wrong",
	"zugriff verweigert",
	"sie wurden blockiert",
	"anfrage blockiert",
	"nicht erreichbar",
	"seite nicht gefunden",
	"vorübergehend nicht verfügbar",
	"zu viele anfragen",
	"etwas ist schiefgelaufen",
]


def find_signature(first_look: FirstLook, short_page: bool) -> Signature | None:
	"""V2: the first bot-protection sign in the page code, or in a
	request or frame address."""
	html = (first_look.html or "").lower()
	urls = [entry.url.lower() for entry in first_look.requests]
	urls += [frame.url.lower() for frame in first_look.frames]  # frame addresses keep their `#...` part
	for signature in SIGNATURES:
		if signature.short_page_only and not short_page:
			continue
		places = [html] if signature.place == "html" else urls
		for place in places:
			if re.search(signature.pattern, place):
				return signature
	return None


def find_phrase(text: str, phrases: list[str]) -> str | None:
	"""V3: the first of `phrases` in the visible text, or None."""
	plain = text.lower().replace("’", "'")
	for phrase in phrases:
		if phrase in plain:
			return phrase
	return None


def check_validity(first_look: FirstLook) -> GateResult:
	"""Node 2, plain checks V1–V4: did the first look see the real
	site? Captcha signs are checked before block signs, because a
	challenge page often comes with HTTP 403 or 503 and can still be
	solved."""
	if not first_look.loaded:
		return GateResult(status="blocked", reason=f"page not loaded: {first_look.error}")
	text = first_look.text or ""
	visible = text.strip()
	short_page = len(visible) < SHORT_PAGE_CHARS
	signature = find_signature(first_look, short_page)
	if signature is not None:
		return GateResult(status=signature.status, rule="V2", reason=f"V2: {signature.label}", vendor=signature.vendor)
	overlay = first_look.overlay_text or ""
	phrase_text = f"{visible}\n{overlay}" if short_page else overlay  # overlay text counts whatever the page length
	captcha_phrase = find_phrase(phrase_text, CAPTCHA_PHRASES)
	if captcha_phrase is not None:
		return GateResult(status="captcha", rule="V3", reason=f'V3: captcha phrase "{captcha_phrase}"')
	status = first_look.status
	if status is not None and status >= 400:
		return GateResult(status="blocked", rule="V1", reason=f"V1: HTTP {status}")
	error_phrase = find_phrase(phrase_text, ERROR_PHRASES)
	if error_phrase is not None:
		return GateResult(status="blocked", rule="V3", reason=f'V3: error phrase "{error_phrase}"')
	if not first_look.cookies and first_look.third_party_requests == 0:
		reason = "V4: no cookies and no third-party requests (a tracker-free site, or a near-empty page)"
		return GateResult(status="valid", rule="V4", reason=reason, gate_unsure=True)
	return GateResult(status="valid", reason="no sign of a block, captcha or error page")


def looks_real(first_look: FirstLook, min_chars: int) -> bool:
	"""True when the page has more than `min_chars` of text, normal
	third-party traffic and no large overlay."""
	text = first_look.text or ""
	long_text = len(text.strip()) > min_chars
	normal_traffic = len(first_look.third_party_domains) >= NORMAL_THIRD_PARTY_SITES
	return long_text and normal_traffic and first_look.overlay_text is None


def apply_llm_answer(gate: GateResult, llm_call: LlmCallRecord, first_look: FirstLook) -> GateResult:
	"""Turn V5's label into the gate's answer. `gate` is the valid
	result of V1–V4."""
	if llm_call.label is None:
		reason = f"{gate.reason}; V5 not available: {llm_call.error}"
		return gate.model_copy(update={"llm": llm_call, "gate_unsure": True, "reason": reason})
	answer = f"{llm_call.label} ({llm_call.short_reason})"
	if llm_call.label in ("captcha", "blocked", "error"):
		if looks_real(first_look, REAL_PAGE_CHARS):  # a label alone can't knock out a real-looking page
			reason = f"{gate.reason}; V5 disagreed: said {answer}, but the page looks real"
			return gate.model_copy(update={"llm": llm_call, "gate_unsure": True, "rule": "V5u", "reason": reason})
		status = "captcha" if llm_call.label == "captcha" else "blocked"
		return GateResult(status=status, rule="V5", reason=f"V5: {answer}", llm=llm_call)
	text = first_look.text or ""
	near_empty = len(text.strip()) < NEAR_EMPTY_CHARS
	if llm_call.label == "unclear" or near_empty:
		reason = f"{gate.reason}; V5u: {answer}" + (", near-empty page" if near_empty else "")
		return gate.model_copy(update={"llm": llm_call, "gate_unsure": True, "rule": "V5u", "reason": reason})
	return gate.model_copy(update={"llm": llm_call, "reason": f"{gate.reason}; V5: {answer}"})


async def run_gate(first_look: FirstLook, agent: GateAgent | None) -> GateResult:
	"""Node 2: plain checks V1–V4, then the text LLM (V5) on pages
	they left valid. `agent` None: AI is off."""
	gate = check_validity(first_look)
	if gate.status == "valid":
		gate = await check_with_llm(gate, first_look, agent)
	log_gate(gate)
	return gate


async def check_with_llm(gate: GateResult, first_look: FirstLook, agent: GateAgent | None) -> GateResult:
	"""V5 on a page V1–V4 left valid: off, skipped on a page that
	looks real, or the LLM's answer applied."""
	if agent is None:
		reason = f"{gate.reason}; V5 off: the LLM check did not run"
		return gate.model_copy(update={"gate_unsure": True, "reason": reason})
	if looks_real(first_look, LONG_PAGE_CHARS):
		return gate.model_copy(update={"reason": f"{gate.reason}; V5 skipped: long page, normal traffic, no overlay"})
	llm_call = await ask_gate_llm(agent, first_look)
	return apply_llm_answer(gate, llm_call, first_look)


def log_gate(gate: GateResult) -> None:
	"""One line in the terminal with the gate's answer and why."""
	if gate.status != "valid":
		log.warning("gate: %s (%s)", gate.status, gate.reason)
	elif gate.gate_unsure:
		log.info("gate: valid, unsure (%s)", gate.reason)
	else:
		log.info("gate: valid (%s)", gate.reason)
