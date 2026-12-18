from pathlib import Path

import pytest

from webcomply.urls import check_page_address, clean_url, find_site_domain, is_local_host, read_url_file


@pytest.mark.parametrize(
	("raw", "expected"),
	[
		("example.com", "https://example.com/"),
		("  Example.COM/Page?q=1#top ", "https://example.com/Page?q=1"),
		("HTTP://example.com", "http://example.com/"),
		("http://localhost:8000/banner.html", "http://localhost:8000/banner.html"),
		("http://127.0.0.1:8080/", "http://127.0.0.1:8080/"),
		("http://[::1]/", "http://[::1]/"),
		("shop.my-site.co.uk", "https://shop.my-site.co.uk/"),
		("münchen.de", "https://münchen.de/"),
	],
)
def test_clean_url(raw: str, expected: str) -> None:
	assert clean_url(raw) == expected


@pytest.mark.parametrize(
	"raw",
	[
		"",
		"   ",
		"ftp://example.com",
		"mailto:me@example.com",
		"https://",
		"bam bam",
		"example.com/my page",
		"bambam",
		"exa_mple.com",
		"-example.com",
		"example-.com",
		"example..com",
		"https://example.com:99999/",
		"https://example.com:port/",
		"https://user:pass@example.com/",
	],
)
def test_clean_url_rejects(raw: str) -> None:
	with pytest.raises(ValueError):
		clean_url(raw)


@pytest.mark.parametrize(
	("url", "expected"),
	[
		("https://shop.example.co.uk/", "example.co.uk"),
		("https://www.example.de/a", "example.de"),
		("http://localhost:8000/", "localhost"),
		("http://127.0.0.1/", "127.0.0.1"),
	],
)
def test_find_site_domain(url: str, expected: str) -> None:
	assert find_site_domain(url) == expected


def test_read_url_file_skips_blanks_and_comments(tmp_path: Path) -> None:
	url_file = tmp_path / "urls.txt"
	url_file.write_text("# shops\nexample.com\n\n  https://example.de  \n", encoding="utf-8")
	assert read_url_file(url_file) == ["example.com", "https://example.de"]


@pytest.mark.parametrize(
	"raw",
	[
		"example.com/setup.exe",
		"example.com/files/Report.PDF",
		"example.com/archive.tar.gz",
		"https://example.com/data.zip?version=2",
	],
)
def test_clean_url_rejects_file_endings(raw: str) -> None:
	with pytest.raises(ValueError, match="points to a file"):
		clean_url(raw)


@pytest.mark.parametrize(
	"raw",
	[
		"example.com/index.html",
		"example.com/shop.php",
		"example.com/v1.2/",
		"example.com/page?file=a.pdf",
		"app.example.com",
	],
)
def test_clean_url_keeps_page_addresses(raw: str) -> None:
	clean_url(raw)


@pytest.mark.parametrize(
	("host", "local"),
	[
		("localhost", True),
		("app.localhost", True),
		("printer.local", True),
		("127.0.0.1", True),
		("192.168.1.1", True),
		("10.0.0.5", True),
		("172.16.0.1", True),
		("169.254.1.1", True),
		("0.0.0.0", True),
		("[::1]", True),
		("::1", True),
		("fe80::1", True),
		("example.com", False),
		("8.8.8.8", False),
		("2001:4860:4860::8888", False),
	],
)
def test_is_local_host(host: str, local: bool) -> None:
	assert is_local_host(host) is local


@pytest.mark.parametrize(
	("url", "allow_local", "refused"),
	[
		("https://www.example.com/", False, None),
		("http://192.168.1.1/admin", False, "local network"),
		("http://localhost:8080/", False, "local network"),
		("http://127.0.0.1:8000/ok.html", True, None),  # a scan that started locally may stay local
		("ftp://example.com/", False, "non-web address"),
		("https://user:pass@example.com/", False, "invalid address"),
		("https://example.com:99999/", False, "invalid address"),
		("https://bambam/", False, "invalid address"),
	],
)
def test_check_page_address(url: str, allow_local: bool, refused: str | None) -> None:
	reason = check_page_address(url, allow_local)
	if refused is None:
		assert reason is None
	else:
		assert reason is not None
		assert refused in reason
