import logging
import re
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from webcomply.banner_scripts import CONSENT_MODE_JS
from webcomply.records import ConsentMode, ConsentModeType, GoogleSignal, RequestEntry

log = logging.getLogger(__name__)

GCS_VALUE = re.compile(r"^G1([01])([01])$")  # `G1` + ad storage + analytics storage, 1 = granted


def read_google_signals(requests: list[RequestEntry]) -> list[GoogleSignal]:
	"""The requests whose address carries Google's consent state
	(`gcs` and / or `gcd`), with `gcs` decoded."""
	signals = []
	for entry in requests:
		query = parse_qs(urlsplit(entry.url).query)
		gcs = query.get("gcs", [None])[0]
		gcd = query.get("gcd", [None])[0]
		if gcs is None and gcd is None:
			continue
		signal = GoogleSignal(url=entry.url, gcs=gcs, gcd=gcd)
		found = GCS_VALUE.match(gcs or "")
		if found is not None:
			signal = signal.model_copy(update={"ad_storage": found[1] == "1", "analytics_storage": found[2] == "1"})
		signals.append(signal)
	return signals


async def read_consent_mode(page: Page, requests: list[RequestEntry]) -> ConsentMode:
	"""Google Consent Mode at a snapshot: the page's consent store now,
	and the state carried by the window's requests to Google."""
	signals = read_google_signals(requests)
	try:
		store = await page.evaluate(CONSENT_MODE_JS)
	except PlaywrightError as error:
		return ConsentMode(signals=signals, error=str(error).splitlines()[0])
	if not isinstance(store, dict):
		return ConsentMode(signals=signals)
	types = {name: ConsentModeType.model_validate(entry) for name, entry in store["types"].items()}
	return ConsentMode(
		store_found=True,
		types=types,
		used_default=store["used_default"],
		used_update=store["used_update"],
		set_late=store["set_late"],
		signals=signals,
	)


def describe_consent_mode(consent_mode: ConsentMode) -> str:
	"""A short summary for the log, e.g. `ad_storage denied (default),
	analytics_storage granted (update); 2 Google requests: G101`."""
	states = []
	for name, state in consent_mode.types.items():
		value = state.update if state.update is not None else state.default
		if value is None:
			continue
		word = "granted" if value else "denied"
		source = "update" if state.update is not None else "default"
		states.append(f"{name} {word} ({source})")
	summary = ", ".join(states) if consent_mode.store_found else "no consent store"
	if consent_mode.set_late:
		summary += ", default set late"
	codes = sorted({signal.gcs or "gcd only" for signal in consent_mode.signals})
	if codes:
		summary += f"; {len(consent_mode.signals)} Google requests: {', '.join(codes)}"
	return summary
