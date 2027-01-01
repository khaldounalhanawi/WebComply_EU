from urllib.parse import quote

from webcomply.consent_records import read_cookiebot, read_onetrust
from webcomply.records import CookieEntry


def make_cookie(name: str, value: str) -> CookieEntry:
	return CookieEntry(
		name=name,
		value=value,
		domain="shop.de",
		path="/",
		expires=-1,
		http_only=False,
		secure=False,
		same_site="Lax",
		third_party=False,
	)


def test_onetrust_groups_are_read_from_the_cookie() -> None:
	value = "isGpcEnabled=0&datestamp=Fri+Jan+01+2027&groups=C0001%3A1%2CC0002%3A0%2CC0004%3A1&hosts="
	record = read_onetrust([make_cookie("other", "1"), make_cookie("OptanonConsent", value)])
	assert record is not None
	assert (record.tool, record.purposes) == ("onetrust", {"C0001": True, "C0002": False, "C0004": True})
	assert record.raw == value


def test_cookiebot_categories_are_read_from_the_cookie() -> None:
	value = quote("{stamp:'abc',necessary:true,preferences:false,statistics:true,marketing:false,method:'explicit'}")
	record = read_cookiebot([make_cookie("CookieConsent", value)])
	assert record is not None
	expected = {"necessary": True, "preferences": False, "statistics": True, "marketing": False}
	assert (record.tool, record.purposes) == ("cookiebot", expected)


def test_no_cookie_means_no_record() -> None:
	cookies = [make_cookie("session", "1")]
	assert read_onetrust(cookies) is None
	assert read_cookiebot(cookies) is None
