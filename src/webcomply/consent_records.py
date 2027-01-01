import re
from urllib.parse import parse_qs, unquote

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from webcomply.banner_scripts import TCF_DATA_JS
from webcomply.records import ConsentRecord, CookieEntry

TCF_WAIT_MS = 2000
ONETRUST_COOKIE = "OptanonConsent"
COOKIEBOT_COOKIE = "CookieConsent"
ONETRUST_GROUP = re.compile(r"^(\w+):([01])$")  # `C0002:1`: group C0002, consent given
COOKIEBOT_CATEGORY = re.compile(r"\b(necessary|preferences|statistics|marketing):(true|false)\b")


async def read_tcf(page: Page) -> ConsentRecord | None:
	"""The page's TCF interface's answer, already decoded; None when
	it has none or gives no answer within 2 s."""
	try:
		data = await page.evaluate(TCF_DATA_JS, TCF_WAIT_MS)
	except PlaywrightError:
		return None
	if not isinstance(data, dict):
		return None
	purposes = {str(number): bool(given) for number, given in data["purposes"].items()}
	interests = {str(number): bool(given) for number, given in data["legitimate_interests"].items()}
	return ConsentRecord(
		tool="tcf",
		purposes=purposes,
		legitimate_interests=interests,
		vendor_consents=data["vendor_consents"],
		vendor_legitimate_interests=data["vendor_legitimate_interests"],
		cmp_id=data["cmp_id"],
		raw=data["tc_string"],
	)


def find_cookie(cookies: list[CookieEntry], name: str) -> CookieEntry | None:
	"""The first cookie with this name, or None."""
	return next((cookie for cookie in cookies if cookie.name == name), None)


def read_onetrust(cookies: list[CookieEntry]) -> ConsentRecord | None:
	"""OneTrust's `OptanonConsent` cookie: its `groups` field
	(`C0001:1,C0002:0,…`) as consent per group; None without it."""
	cookie = find_cookie(cookies, ONETRUST_COOKIE)
	if cookie is None:
		return None
	fields = parse_qs(cookie.value)
	groups = fields.get("groups", [""])[0].split(",")
	purposes = {}
	for group in groups:
		found = ONETRUST_GROUP.match(group.strip())
		if found is not None:
			purposes[found.group(1)] = found.group(2) == "1"
	return ConsentRecord(tool="onetrust", purposes=purposes, raw=cookie.value)


def read_cookiebot(cookies: list[CookieEntry]) -> ConsentRecord | None:
	"""Cookiebot's `CookieConsent` cookie: consent per category
	(necessary, preferences, statistics, marketing); None without
	it."""
	cookie = find_cookie(cookies, COOKIEBOT_COOKIE)
	if cookie is None:
		return None
	value = unquote(cookie.value)
	purposes = {name: given == "true" for name, given in COOKIEBOT_CATEGORY.findall(value)}
	return ConsentRecord(tool="cookiebot", purposes=purposes, raw=cookie.value)


async def read_consent_records(page: Page, cookies: list[CookieEntry]) -> list[ConsentRecord]:
	"""What the consent tools report as stored (node 8d-3): the TCF
	interface, OneTrust's and Cookiebot's cookies, those found."""
	records = [await read_tcf(page), read_onetrust(cookies), read_cookiebot(cookies)]
	return [record for record in records if record is not None]
