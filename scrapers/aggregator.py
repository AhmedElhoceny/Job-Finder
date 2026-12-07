import logging
from typing import Any, Optional

from core.database import JobDatabase
from core.models.job import ScrapedJob
from core.utils.company_filter import is_company_blacklisted
from scrapers.linkedin_scraper import LinkedInScraper

logger = logging.getLogger(__name__)

ALL_SUPPORTED_BOARDS = [
    "LinkedIn Jobs",
    "LinkedIn Posts",
]


class MultiBoardJobScraper:
    """Orchestrates scraping for LinkedIn Recruiter Posts

    with strict 1-month date range filtering (<= 30 days).
    (Formal LinkedIn Jobs are ignored for now and will be integrated later).
    """

    def __init__(self, request_delay: float = 1.0):
        self.linkedin = LinkedInScraper(request_delay=request_delay)
        self.db = JobDatabase()

    def scrape_all_boards(
        self,
        target_roles: list[str],
        search_keywords: list[str],
        negative_keywords: Optional[list[str]] = None,
        enabled_boards: Optional[list[str]] = None,
        max_days: int = 30,
    ) -> list[ScrapedJob]:
        """Runs LinkedIn scrapers, filtering strictly for postings <= max_days (1 month)."""
        boards = enabled_boards or ALL_SUPPORTED_BOARDS
        negative_kws = [n.lower() for n in (negative_keywords or [])]

        primary_terms: list[str] = []
        for r in target_roles:
            if r and r not in primary_terms:
                primary_terms.append(r)
        for kw in search_keywords:
            if kw and kw not in primary_terms:
                primary_terms.append(kw)

        top_terms = primary_terms[:6] if primary_terms else ["Python", "Backend Developer"]
        logger.info(f"Starting LinkedIn Scraping with terms: {top_terms} on boards: {boards}")

        all_scraped: list[ScrapedJob] = []

        if "LinkedIn Jobs" in boards or "LinkedIn" in boards:
            logger.info(f"--> Scraping LinkedIn Jobs Easy Apply (<= {max_days} days old)...")
            try:
                li_jobs = self.linkedin.scrape_jobs(
                    keywords=top_terms[:3],
                    max_days=max_days,
                    easy_apply_only=True,
                )
                all_scraped.extend(li_jobs)
                logger.info(f"LinkedIn Jobs returned {len(li_jobs)} vacancies within {max_days} days.")
            except Exception as e:
                logger.error(f"LinkedIn Jobs scraping failed: {e}")

        if "LinkedIn Posts" in boards or "LinkedIn" in boards:
            logger.info(f"--> Scraping LinkedIn Hiring Posts (Recruiter/Founder updates, <= {max_days} days old)...")
            try:
                li_posts = self.linkedin.scrape_posts(
                    keywords=top_terms,
                    max_days=max_days,
                )
                all_scraped.extend(li_posts)
                logger.info(f"LinkedIn Posts returned {len(li_posts)} hiring posts within {max_days} days.")
            except Exception as e:
                logger.error(f"LinkedIn Posts scraping failed: {e}")

        filtered_jobs: list[ScrapedJob] = []
        seen_urls: set[str] = set()

        for job in all_scraped:
            if job.url in seen_urls:
                continue
            seen_urls.add(job.url)

            text_to_check = f"{job.title} {job.description_snippet}".lower()
            if any(neg in text_to_check for neg in negative_kws):
                logger.debug(f"Filtered out '{job.title}' by negative keyword.")
                continue

            if is_company_blacklisted(job):
                logger.debug(f"Filtered out '{job.title}' at '{job.company}' by company blacklist.")
                continue

            filtered_jobs.append(job)

        new_count = self.db.save_jobs(filtered_jobs)
        logger.info(f"Saved {new_count} new vacancies into SQLite database ({len(filtered_jobs)} total in current batch).")

        return filtered_jobs
