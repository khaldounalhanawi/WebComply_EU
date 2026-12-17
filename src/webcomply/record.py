from datetime import datetime
from pathlib import Path

from pydantic import BaseModel


class ScanRecord(BaseModel):
	"""Everything known about one scan. Each pipeline node adds its own fields."""

	scan_id: str
	url: str
	site_domain: str
	scan_dir: Path
	started_at: datetime
