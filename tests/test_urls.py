from pathlib import Path

import pytest

from webcomply.urls import clean_url, find_site_domain, read_url_file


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
