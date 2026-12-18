> **Status: work in progress.** This project is currently ongoing.
For more information, check out the [project presentation (PDF)](presentation.pdf).

# WebComply EU

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync                              # install dependencies into .venv
uv run playwright install chromium   # one-time: download the browser
```

## Usage

```bash
uv run webcomply --help
uv run webcomply scan example.com                 # scan one site
uv run webcomply batch urls.txt                   # scan every site listed in a text file
```

| Command | Options |
|---|---|
| `scan URL` | `--out DIR` folder for scan output (default `scans/`), `--timeout S` page load timeout in seconds, `--headless` |
| `batch URL_FILE` | `--out DIR` folder for scan output (default `scans/`), `--headless` |
| any command | `-v` / `--verbose` before the command shows debug output, e.g. `webcomply -v scan example.com` |

**Browser.** Each run starts one Chromium window and opens every site in a fresh, separate session (no cookies carried over), with German language and Berlin time zone. The window is visible so you can watch, and so you can solve a captcha when asked (coming later). `--headless` runs it without a window. If a page can't be opened at all (no connection, DNS error, timeout), the scan tries once more after the pause (10 s) and then records the reason. If you close the window yourself, that site is skipped, not retried.

**Safety while scanning.**
- Downloads are cancelled, also ones a page starts by itself. You can allow them with `WEBCOMPLY_ALLOW_DOWNLOADS=true`; addresses you type that end in a file ending (`.exe`, `.zip`, …) are still refused.
- Every address the page moves on to (server redirects, script redirects) is checked with the same rules as the URL you typed. A public site is also not allowed to send the browser into your own network (`localhost`, `192.168.x.x`, `10.x.x.x`, `*.local`, …); the scan stops there and records why.
- The full redirect chain is recorded. If the site sends you to **another site**, the end of the run shows `IMPORTANT: site was redirected from … to …`.

**Batch file.** A plain text file with one site per line. Blank lines and lines starting with `#` are skipped:

```text
# online shops
example.com
https://shop.example.de/
```

Sites are scanned one at a time, with a pause between them (10 s by default). Invalid lines are skipped with a warning; the batch stops with an error only if no valid line is left.

**Output.** Each scan gets its own folder, named after the time (UTC) and the host, e.g. `scans/20261217T141138Z_example.com/`. It holds `scan.log`, a step-by-step log of that scan. If the same site is scanned twice within one second, the second folder gets a `-2` suffix.

## Accepted URLs

Every URL is checked and cleaned before anything else happens:

- `https://` is added when no scheme is given: `example.com` → `https://example.com/`.
- Scheme and host are lowercased, surrounding spaces and the `#…` part are removed. Path and query are kept as typed.

A URL is rejected, with a message saying why, when it:

| Rule | Rejected examples |
|---|---|
| is empty | `""`, `"   "` |
| contains spaces | `bam bam`, `example.com/my page` |
| uses a scheme other than http / https | `ftp://example.com`, `mailto:me@example.com` |
| has no host | `https://` |
| has a host that is not a valid domain name | `exa_mple.com`, `-example.com`, `example-.com`, `example..com` |
| has a host with no domain ending | `bambam` |
| has an invalid port | `example.com:99999`, `example.com:port` |
| contains a user name or password | `https://user:pass@example.com/` |
| ends in a file ending (programs, archives, documents, media) | `example.com/setup.exe`, `example.com/report.pdf`, `example.com/data.zip` |

Also accepted: `localhost`, IP addresses (`127.0.0.1`, `[::1]`) and international domain names (`münchen.de`).

## Configuration

Settings come from environment variables or a `.env` file in the project folder. See [.env.example](.env.example) for every setting:

| Variable | Default | Meaning |
|---|---|---|
| `WEBCOMPLY_SCANS_DIR` | `scans` | folder for scan output |
| `WEBCOMPLY_LOGS_DIR` | `logs` | folder for logs written outside a scan |
| `WEBCOMPLY_TIMEOUT_S` | `30` | page load timeout in seconds |
| `WEBCOMPLY_PAUSE_S` | `10` | pause between sites in batch mode, and before the one retry when a page can't be opened, in seconds |
| `WEBCOMPLY_HEADLESS` | `false` | `true`: browser without a window (no captcha help); same as `--headless` |
| `WEBCOMPLY_ALLOW_DOWNLOADS` | `false` | `true`: accept files that sites send instead of cancelling them (they will be listed in the evidence and report) |
| `WEBCOMPLY_TRAFFIC_WAIT_S` | `5` | after the page has loaded, wait at most this long for network traffic to stop, in seconds |

Command-line options override these values.
