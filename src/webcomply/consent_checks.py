import re

from webcomply.records import ConsentRecord, NetworkSnapshot, RuleResult, ScanRecord, SnapshotName
from webcomply.rule_book import RuleEntry

LOOKUP = "the cookie lookup (not built yet)"
GOOGLE_STORAGE = ("ad_storage", "analytics_storage")
MAX_SIGNALS = 5  # Google requests named as evidence per snapshot; a busy page sends dozens
NECESSARY_PURPOSES = {"tcf": set(), "onetrust": {"C0001", "1"}, "cookiebot": {"necessary"}}  # OneTrust: new, old IDs
# OneTrust's purpose groups (`C0002`, or `2` in its older numbering); other names (`USP`, `V2STACK42`) aren't purposes
ONETRUST_PURPOSE = re.compile(r"C\d{4}|\d+")


def find_snapshot(record: ScanRecord, name: SnapshotName) -> NetworkSnapshot | None:
	"""The reject path's snapshot with this name; None when it was
	not taken."""
	return next((snapshot for snapshot in record.snapshots if snapshot.name == name), None)


def find_granted(snapshot: NetworkSnapshot) -> list[str]:
	"""Where Google Consent Mode grants ad or analytics storage in
	this snapshot: the page's store (its update, else its default),
	or a Google request's `gcs`."""
	mode = snapshot.consent_mode
	if mode is None:
		return []
	granted = []
	for name in GOOGLE_STORAGE:
		entry = mode.types.get(name)
		if entry is None:
			continue
		state = entry.update if entry.update is not None else entry.default
		if state:
			granted.append(f"{snapshot.name}: {name} granted in the page's consent store")
	signals = [signal for signal in mode.signals if signal.ad_storage or signal.analytics_storage]
	for signal in signals[:MAX_SIGNALS]:
		granted.append(f"{snapshot.name}: gcs={signal.gcs} on {signal.url[:100]}")
	return granted


def check_c1(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C1: a banner on the screen, or nothing at all that could need
	consent."""
	search = record.banner
	look = record.first_look
	if search is None or look is None or search.error is not None:
		reason = search.error if search is not None else None
		return RuleResult(state="INCONCLUSIVE", reason=f"the banner search did not finish: {reason or 'not run'}")
	if search.hit is not None:
		evidence = [search.screenshot_file] if search.screenshot_file else []
		return RuleResult(state="PASS", reason=f"banner on the screen ({search.hit.found_by})", evidence=evidence)
	measured = {"cookies": len(look.cookies), "third_party_requests": look.third_party_requests}
	unsure = f" (no banner not confirmed: {search.banner_unsure})" if search.banner_unsure else ""
	if not look.cookies and not look.third_party_requests:
		reason = f"no banner, and no cookies or third-party requests at the first look: none needed{unsure}"
		return RuleResult(state="PASS", reason=reason, measured=measured)
	reason = (
		f"no banner{unsure}; whether the {len(look.cookies)} cookies and {look.third_party_requests} third-party "
		f"requests at the first look need consent waits for {LOOKUP}"
	)
	return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured)


def check_c4(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C4: no tracking before consent. For now only Google Consent
	Mode can fail it; cookies and requests wait for the lookup."""
	snapshot = find_snapshot(record, "before_click")
	if snapshot is None:
		reason = f"no snapshot before a click (no banner to click); the first look's traffic needs {LOOKUP}"
		return RuleResult(state="INCONCLUSIVE", reason=reason)
	granted = find_granted(snapshot)
	third_party = sum(1 for request in snapshot.requests if request.third_party)
	measured = {"cookies": len(snapshot.cookies), "third_party_requests": third_party}
	if granted:
		reason = "Google Consent Mode grants ad or analytics storage before any choice"
		return RuleResult(state="FAIL", reason=reason, measured=measured, evidence=granted)
	reason = (
		f"Google Consent Mode grants nothing before the click; the {len(snapshot.cookies)} cookies and "
		f"{third_party} third-party requests need {LOOKUP}"
	)
	return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured)


def describe_refusals(record: ScanRecord, snapshots: list[NetworkSnapshot]) -> str:
	"""What the site refused after the reject, as a note for C5's
	reason: the reload, or its own requests; empty when nothing."""
	notes = []
	log = record.action_log
	reload = log.reload if log is not None else None
	gate = reload.gate if reload is not None else None
	if gate is not None and gate.status != "valid":
		notes.append(f"the site refused the reload ({gate.reason}), so only the time before it counts")
	refused = sum(snapshot.refused_requests for snapshot in snapshots)
	if refused:
		notes.append(f"{refused} of the site's own requests were refused, so traffic may be incomplete")
	return "".join(f"; {note}" for note in notes)


def check_c5(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C5: reject respected. For now only Google Consent Mode can fail
	it; cookies and requests wait for the lookup."""
	snapshots = []
	for name in ("after_reject", "after_reload"):
		snapshot = find_snapshot(record, name)
		if snapshot is not None:
			snapshots.append(snapshot)
	granted = []
	for snapshot in snapshots:
		granted.extend(find_granted(snapshot))
	refusals = describe_refusals(record, snapshots)
	if granted:
		reason = f"Google Consent Mode still grants ad or analytics storage after the reject{refusals}"
		return RuleResult(state="FAIL", reason=reason, evidence=granted)
	reason = f"Google Consent Mode grants nothing after the reject{refusals}; cookies and requests need {LOOKUP}"
	return RuleResult(state="INCONCLUSIVE", reason=reason)


def list_optional_purposes(consent: ConsentRecord) -> list[str]:
	"""The record's purposes that are not necessary, consent given or
	not. For OneTrust only its purpose groups count."""
	necessary = NECESSARY_PURPOSES[consent.tool]
	optional = []
	for name in consent.purposes:
		other_group = consent.tool == "onetrust" and ONETRUST_PURPOSE.fullmatch(name) is None
		if name not in necessary and not other_group:
			optional.append(name)
	return optional


def check_c6(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C6: saving the settings layer without changes gives no consent
	to a purpose that is not necessary."""
	layer = record.settings_layer
	if layer is None:
		raise ValueError("no settings layer: the rule's needs should have stopped the check")
	consents = []
	for consent in layer.consent_records:
		given = [name for name in list_optional_purposes(consent) if consent.purposes[name]]
		if given:
			consents.append(f"{consent.tool}: {', '.join(given)}")
	evidence = [layer.screenshot_file] if layer.screenshot_file else []
	if layer.after_save is not None and layer.after_save.screenshot_file:
		evidence.append(layer.after_save.screenshot_file)
	if consents:
		reason = "after saving the settings without changes, the consent record gives consent to purposes not necessary"
		return RuleResult(state="FAIL", reason=reason, evidence=consents + evidence)
	tools = ", ".join(consent.tool for consent in layer.consent_records)
	record_note = f"the consent record ({tools}) gives no consent" if tools else "no known consent record"
	reason = f"after saving without changes {record_note}; the traffic after saving needs {LOOKUP}"
	return RuleResult(state="INCONCLUSIVE", reason=reason, evidence=evidence)


def check_after_lookup(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C7a, C7b: judged only once the lookup and the cookie judge
	(node 14) exist."""
	return RuleResult(state="INCONCLUSIVE", reason=f"needs {LOOKUP} and the cookie judge (node 14)")


def check_c8(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""C8: a separate choice per purpose. Needs the purposes the site
	uses, from the lookup; the consent record's structure is kept."""
	min_purposes = rule.threshold["min_purposes"]
	layer = record.settings_layer
	consents = layer.consent_records if layer is not None else []
	apart = [consent.tool for consent in consents if len(list_optional_purposes(consent)) >= min_purposes]
	keeps_apart = bool(apart) if consents else None  # None: no record to tell
	measured = {"settings_layer": layer is not None, "record_keeps_purposes_apart": keeps_apart}
	reason = f"needs the purposes the site uses, from {LOOKUP}"
	return RuleResult(state="INCONCLUSIVE", reason=reason, measured=measured, evidence=apart)


def check_v5u(record: ScanRecord, rule: RuleEntry) -> RuleResult:
	"""V5u: the gate confirmed the page is the real site."""
	gate = record.gate
	if gate is None:
		raise ValueError("no gate result: only a valid page is judged")
	if gate.gate_unsure:
		return RuleResult(state="WARN", reason=f"validity not confirmed, a human checks the screenshot: {gate.reason}")
	return RuleResult(state="PASS", reason=f"validity confirmed: {gate.reason}")
