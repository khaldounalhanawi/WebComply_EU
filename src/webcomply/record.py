from datetime import datetime
from pathlib import Path

from pydantic import BaseModel


class FirstLook(BaseModel):
	"""What the first visit to the site showed, before any click. Node 1 fills it; the gate (node 2) reads it."""

	attempts: int
	error: str | None = None  # why the page could not be opened; None when it loaded
	status: int | None = None  # HTTP status of the main document
	final_url: str | None = None  # where the page ended up, after redirects
	redirect_chain: list[str] = []  # every address the main page passed through, typed URL first
	redirected_to_site: str | None = None  # set when the page ended on another site (report: IMPORTANT)
	t_load: datetime | None = None  # load event (UTC), or when waiting for it gave up
	load_event_fired: bool = False  # False: the load event did not come within the timeout
	network_idle: bool = False  # False: the network was still busy after `traffic_wait_s`


class ScanRecord(BaseModel):
	"""Everything known about one scan. Each pipeline node adds its own fields."""

	scan_id: str
	url: str
	site_domain: str
	scan_dir: Path
	started_at: datetime
	first_look: FirstLook | None = None
