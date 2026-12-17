from functools import cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import tldextract


def clean_url(raw: str) -> str:
	"""Turn user input like ` Example.com/page#top ` into `https://example.com/page`.

	Adds `https://` when no scheme is given, lowercases scheme and host, drops the fragment.
	Raises ValueError for empty input, non-http(s) schemes, a missing host or credentials in the URL.
	"""
	text = raw.strip()
	if not text:
		raise ValueError("empty URL")
	if "://" not in text:
		text = "https://" + text
	parts = urlsplit(text)
	scheme = parts.scheme.lower()
	if scheme not in ("http", "https"):
		raise ValueError(f"only http and https are supported, got {scheme!r}: {raw!r}")
	if not parts.hostname:
		raise ValueError(f"no host in URL: {raw!r}")
	if parts.username is not None:  # also catches `mailto:me@example.com`, read as user `mailto`
		raise ValueError(f"user name or password in URL is not supported: {raw!r}")
	path = parts.path or "/"
	return urlunsplit((scheme, parts.netloc.lower(), path, parts.query, ""))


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
