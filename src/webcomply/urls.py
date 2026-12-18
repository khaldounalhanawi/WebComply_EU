import ipaddress
import re
from functools import cache
from pathlib import Path
from urllib.parse import SplitResult, urlsplit, urlunsplit

import tldextract

# One part of a domain name between dots: letters, digits and hyphens, not starting or ending with a hyphen.
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")

# Endings that almost always mean a file, not a web page. Only a quick early message: the browser cancels every
# download anyway, and only the server's answer really says whether an address is a page or a file.
FILE_ENDINGS = {
	# programs and installers
	".exe", ".msi", ".bat", ".cmd", ".scr", ".dmg", ".pkg", ".app", ".apk", ".deb", ".rpm", ".jar",
	# archives and disk images
	".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".iso", ".img", ".bin",
	# documents
	".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".csv",
	# media
	".mp3", ".wav", ".mp4", ".mov", ".avi", ".mkv", ".webm",
}  # fmt: skip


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
	check_not_a_file(parts.path, raw)
	path = parts.path or "/"
	return urlunsplit((scheme, parts.netloc.lower(), path, parts.query, ""))


def check_not_a_file(path: str, raw: str) -> None:
	"""Raise ValueError if the path ends in a file ending like `.exe` or `.pdf` (case ignored; the query is ignored)."""
	last_part = path.rsplit("/", 1)[-1].lower()
	ending = Path(last_part).suffix
	if ending in FILE_ENDINGS:
		raise ValueError(f"points to a file ({ending}), not a web page: {raw!r}")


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


def is_local_host(host: str) -> bool:
	"""True for the user's own machine or network: localhost, `.local` names, private and link-local IPs."""
	name = host.lower().strip("[]")
	if name == "localhost" or name.endswith((".localhost", ".local")):
		return True
	try:
		address = ipaddress.ip_address(name)
	except ValueError:
		return False  # a domain name; where it really points is only known after DNS (see PROGRESS.md)
	return address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified


def check_page_address(url: str, allow_local: bool) -> str | None:
	"""Check an address the browser is about to open (a redirect step or a script navigation).

	Same rules as `clean_url`, and no jump into the user's own network unless the scan started there.
	Returns why the address is refused, or None if it is fine.
	"""
	parts = urlsplit(url)
	if parts.scheme not in ("http", "https"):
		return f"redirect to a non-web address was blocked ({url})"
	try:
		check_netloc(parts, url)
	except ValueError as error:
		return f"redirect to an invalid address was blocked ({error})"
	if not allow_local and is_local_host(parts.hostname or ""):
		return f"redirect into the local network was blocked ({url})"
	return None
