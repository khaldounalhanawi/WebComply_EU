import ipaddress
import re
from functools import cache
from pathlib import Path
from urllib.parse import SplitResult, urlsplit, urlunsplit

import tldextract

# One part of a domain name between dots: letters, digits and hyphens, not starting or ending with a hyphen.
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


def clean_url(raw: str) -> str:
	"""Turn user input like ` Example.com/page#top ` into `https://example.com/page`.

	Adds `https://` when no scheme is given, lowercases scheme and host, drops the fragment.
	Raises ValueError for anything that is not a valid http(s) address of a site.
	"""
	text = raw.strip()
	if not text:
		raise ValueError("empty URL")
	if any(char.isspace() for char in text):
		raise ValueError(f"spaces are not allowed in a URL: {raw!r}")
	if "://" not in text:
		text = "https://" + text
	parts = urlsplit(text)
	scheme = parts.scheme.lower()
	if scheme not in ("http", "https"):
		raise ValueError(f"only http and https are supported, got {scheme!r}: {raw!r}")
	check_netloc(parts, raw)
	path = parts.path or "/"
	return urlunsplit((scheme, parts.netloc.lower(), path, parts.query, ""))


def check_netloc(parts: SplitResult, raw: str) -> None:
	"""Raise ValueError unless the URL has a valid host, an optional valid port, and no user name or password."""
	if not parts.hostname:
		raise ValueError(f"no host in URL: {raw!r}")
	if parts.username is not None:  # also catches `mailto:me@example.com`, read as user `mailto`
		raise ValueError(f"user name or password in URL is not supported: {raw!r}")
	try:
		parts.port  # noqa: B018 -- reading it raises ValueError for a non-numeric or out-of-range port
	except ValueError as error:
		raise ValueError(f"invalid port in URL: {raw!r}") from error
	check_host_name(parts.hostname, raw)


def check_host_name(host: str, raw: str) -> None:
	"""Raise ValueError unless `host` is localhost, an IP address, or a domain name like `example.com`."""
	if host == "localhost":
		return
	try:
		ipaddress.ip_address(host)
		return
	except ValueError:
		pass  # not an IP address, so it must be a domain name
	try:
		ascii_host = host.encode("idna").decode("ascii")  # münchen.de -> xn--mnchen-3ya.de
	except UnicodeError as error:
		raise ValueError(f"invalid host {host!r} in URL: {raw!r}") from error
	labels = ascii_host.split(".")
	if len(labels) < 2:
		raise ValueError(f"host needs a domain ending like .com or .de: {raw!r}")
	for label in labels:
		if not _HOST_LABEL.match(label):
			raise ValueError(f"invalid host {host!r} in URL: {raw!r}")


@cache
def _domain_extractor() -> tldextract.TLDExtract:
	# Built-in Public Suffix List snapshot: no network fetch and no cache files at runtime.
	return tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


def find_site_domain(url: str) -> str:
	"""Registrable domain of a URL (`shop.example.co.uk` -> `example.co.uk`); the host itself for IPs and localhost."""
	host = urlsplit(url).hostname or ""
	domain = _domain_extractor()(host).top_domain_under_public_suffix
	return domain or host


def read_url_file(path: Path) -> list[str]:
	"""Lines of a URL list file, skipping blank lines and `#` comments. The URLs are not cleaned yet."""
	urls = []
	for line in path.read_text(encoding="utf-8").splitlines():
		text = line.strip()
		if text and not text.startswith("#"):
			urls.append(text)
	return urls
