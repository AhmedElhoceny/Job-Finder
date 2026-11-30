import logging
from typing import Any, Optional

from core.models.job import ScrapedJob

logger = logging.getLogger(__name__)


class BaseScraper:
    """Base class for all job board scrapers and appliers in the Job-Finder platform.

    Provides a standard skeleton for the Applying Level (apply_job) to be implemented
    individually for each platform.
    """

    SOURCE_NAME: str = "Job Board"

    def apply_job(
        self,
        job: dict[str, Any] | ScrapedJob,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        auto_submit: bool = False,
        **kwargs,
    ) -> dict[str, Any]:
        """Skeleton method for applying to a job posting on this platform.

        TODO: Override this method to implement platform-specific application logic,
        form filling, question answering, credentials management, and submission.

        Args:
            job: ScrapedJob or dictionary containing job listing details.
            candidate_profile: Extracted candidate facts, CV text, contact information.
            applied_salary: The target application salary (e.g. 80% market expected salary).
            auto_submit: If True, automatically submit eligible applications.
            **kwargs: Extra parameters (e.g. cover_letter, resume_path).

        Returns:
            Dictionary containing application outcome, status, message, and submission details.
        """
        job_dict = job.model_dump() if hasattr(job, "model_dump") else dict(job)
        job_url = job_dict.get("url", "")
        job_id = job_dict.get("id", str(hash(job_url)))
        job_title = job_dict.get("title", "Unknown Role")
        company = job_dict.get("company", "Unknown Employer")
        source = job_dict.get("source") or getattr(self, "SOURCE_NAME", self.__class__.__name__)

        logger.info(
            f"[{self.__class__.__name__}] apply_job called for '{job_title}' at '{company}' (URL: {job_url}). "
            f"Target applied salary: {applied_salary}"
        )

        return {
            "job_id": job_id,
            "title": job_title,
            "company": company,
            "url": job_url,
            "source": source,
            "applied_salary": applied_salary,
            "status": "NOT_IMPLEMENTED",
            "can_auto_apply": False,
            "message": f"Application automation for {self.__class__.__name__} is not yet implemented.",
            "action_required": f"Please apply manually via: {job_url}",
        }
