import logging
from typing import Any, Optional

from core.models.job import ScrapedJob
from scrapers.base_scraper import BaseScraper
from scrapers.linkedin_jobs_scraper import LinkedInJobsScraper
from scrapers.linkedin_posts_scraper import LinkedInPostsScraper

logger = logging.getLogger(__name__)


class LinkedInScraper(BaseScraper):
    """Unified LinkedIn Scraper coordinating both formal Job Listings

    and Recruiter Hiring Posts without requiring an account.
    """

    SOURCE_NAME = "LinkedIn"

    def __init__(
        self,
        li_at_cookie: Optional[str] = None,
        request_delay: float = 1.2,
    ):
        self.jobs_scraper = LinkedInJobsScraper(request_delay=request_delay)
        self.posts_scraper = LinkedInPostsScraper(li_at_cookie=li_at_cookie, request_delay=request_delay)

    def scrape_jobs(
        self,
        keywords: list[str],
        locations: Optional[list[str]] = None,
        max_days: int = 30,
        max_jobs: Optional[int] = None,
        remote_only: bool = False,
        easy_apply_only: bool = True,
    ) -> list[ScrapedJob]:
        """Scrapes formal LinkedIn job listings strictly within max_days (<= 30 days)."""
        return self.jobs_scraper.scrape_keywords(
            keywords=keywords,
            locations=locations,
            max_days=max_days,
            max_jobs=max_jobs,
            remote_only=remote_only,
            easy_apply_only=easy_apply_only,
        )

    def scrape_posts(
        self,
        keywords: list[str],
        max_days: int = 30,
        max_posts: Optional[int] = None,
    ) -> list[ScrapedJob]:
        """Scrapes recruiter and hiring manager posts from LinkedIn within max_days (<= 30 days)."""
        return self.posts_scraper.scrape_keywords(
            keywords=keywords,
            max_days=max_days,
            max_posts=max_posts,
        )

    def scrape_all(
        self,
        keywords: list[str],
        locations: Optional[list[str]] = None,
        max_days: int = 30,
        max_jobs: Optional[int] = None,
        max_posts: Optional[int] = None,
        remote_only: bool = False,
    ) -> list[ScrapedJob]:
        """Runs both LinkedIn Jobs and LinkedIn Posts scrapers and returns all aggregated results

        strictly filtered by date (<= max_days, default 30 days) without arbitrary count caps.
        """
        all_results: list[ScrapedJob] = []

        # 1. Scrape Formal Jobs
        try:
            logger.info("--> Running LinkedIn Jobs Scraper (Date-limited <= %sd)...", max_days)
            jobs = self.scrape_jobs(
                keywords=keywords,
                locations=locations,
                max_days=max_days,
                max_jobs=max_jobs,
                remote_only=remote_only,
            )
            all_results.extend(jobs)
            logger.info(f"LinkedIn Jobs returned {len(jobs)} vacancies.")
        except Exception as e:
            logger.error(f"LinkedIn Jobs scraping failed: {e}")

        # 2. Scrape Hiring Posts
        try:
            logger.info("--> Running LinkedIn Posts Scraper (Date-limited <= %sd)...", max_days)
            posts = self.scrape_posts(
                keywords=keywords,
                max_days=max_days,
                max_posts=max_posts,
            )
            all_results.extend(posts)
            logger.info(f"LinkedIn Posts returned {len(posts)} hiring posts.")
        except Exception as e:
            logger.error(f"LinkedIn Posts scraping failed: {e}")

        return all_results

    def apply_job(
        self,
        job: dict[str, Any] | ScrapedJob,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        auto_submit: bool = False,
        **kwargs,
    ) -> dict[str, Any]:
        """Applies to a LinkedIn job listing or responds to a recruiter post.

        TODO: Implement LinkedIn Easy Apply & Recruiter DM/Comment application workflows:
        1. For formal jobs: Check Easy Apply vs external ATS redirect
        2. For recruiter posts: Formulate personalized intro pitch with candidate_profile
        """
        job_dict = job.model_dump() if hasattr(job, "model_dump") else dict(job)
        src = job_dict.get("source", "").lower()
        if "post" in src:
            return self.posts_scraper.apply_job(
                job=job,
                candidate_profile=candidate_profile,
                applied_salary=applied_salary,
                auto_submit=auto_submit,
                **kwargs,
            )
        return self.jobs_scraper.apply_job(
            job=job,
            candidate_profile=candidate_profile,
            applied_salary=applied_salary,
            auto_submit=auto_submit,
            **kwargs,
        )
