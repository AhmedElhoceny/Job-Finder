import re
from typing import Any, Optional

from config.settings import get_settings


def is_company_blacklisted(job: Any, blacklist: Optional[list[str]] = None) -> bool:
    """Returns True if the job belongs to a blacklisted company."""
    terms = [c.strip().lower() for c in blacklist if c.strip()] if blacklist is not None else get_settings().blacklisted_companies
    if not terms:
        return False

    if isinstance(job, dict):
        company = (job.get("company") or "").lower()
        title = (job.get("title") or "").lower()
        desc = (job.get("description_snippet") or "").lower()
    else:
        company = (getattr(job, "company", "") or "").lower()
        title = (getattr(job, "title", "") or "").lower()
        desc = (getattr(job, "description_snippet", "") or "").lower()

    text = f"{title} {desc}"
    for term in terms:
        if term in company:
            return True
        if re.search(rf"\b{re.escape(term)}\b", text):
            return True

    return False
