import logging
from typing import Any, Optional

from core.models.job import ScrapedJob
from scrapers.base_scraper import BaseScraper
from scrapers.linkedin_jobs_scraper import LinkedInJobsScraper
from scrapers.linkedin_posts_scraper import LinkedInPostsScraper
from scrapers.linkedin_scraper import LinkedInScraper

logger = logging.getLogger(__name__)


class ApplierDispatcher:
    """Dispatches job applications to LinkedIn appliers based on posting type."""

    def __init__(self, request_delay: float = 1.0):
        self.request_delay = request_delay
        self._default_scraper = BaseScraper()
        self._init_scrapers()

    def _init_scrapers(self):
        """Initializes LinkedIn scraper/applier instances."""
        self.jobs_applier = LinkedInJobsScraper(request_delay=self.request_delay)
        self.posts_applier = LinkedInPostsScraper(request_delay=self.request_delay)
        self.unified_applier = LinkedInScraper(request_delay=self.request_delay)

        self._scrapers: dict[str, BaseScraper] = {
            "linkedin (job)": self.jobs_applier,
            "linkedin jobs": self.jobs_applier,
            "linkedin job": self.jobs_applier,
            "linkedin (post)": self.posts_applier,
            "linkedin posts": self.posts_applier,
            "linkedin post": self.posts_applier,
            "linkedin": self.unified_applier,
        }

    def get_scraper_for_source(self, source: Optional[str]) -> BaseScraper:
        """Finds the appropriate scraper instance matching the job source string."""
        if not source:
            return self._default_scraper

        clean_src = source.strip().lower()

        if clean_src in self._scrapers:
            return self._scrapers[clean_src]

        if "post" in clean_src:
            return self.posts_applier
        if "job" in clean_src or "linkedin" in clean_src:
            return self.jobs_applier

        return self._default_scraper

    def apply_to_job(
        self,
        job: dict[str, Any] | ScrapedJob,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        auto_submit: bool = False,
        **kwargs,
    ) -> dict[str, Any]:
        """Routes a single job application to its platform-specific applier."""
        job_dict = job.model_dump() if hasattr(job, "model_dump") else dict(job)
        source = job_dict.get("source", "")
        scraper = self.get_scraper_for_source(source)

        try:
            return scraper.apply_job(
                job=job_dict,
                candidate_profile=candidate_profile,
                applied_salary=applied_salary,
                auto_submit=auto_submit,
                **kwargs,
            )
        except Exception as e:
            logger.error(f"Error applying to job '{job_dict.get('title')}' via {scraper.__class__.__name__}: {e}")
            return {
                "job_id": job_dict.get("id", ""),
                "title": job_dict.get("title", ""),
                "company": job_dict.get("company", ""),
                "url": job_dict.get("url", ""),
                "source": source or scraper.__class__.__name__,
                "applied_salary": applied_salary,
                "status": "ERROR",
                "can_auto_apply": False,
                "message": f"Exception in scraper {scraper.__class__.__name__}: {e}",
            }
