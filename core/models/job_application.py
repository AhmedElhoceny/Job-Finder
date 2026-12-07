from typing import Any, Optional
from pydantic import BaseModel, Field


class JobApplicationRecord(BaseModel):
    """Normalized record of a job application attempt across platforms."""

    job_id: str = Field(description="Unique job identifier")
    title: str = Field(description="Job title")
    company: str = Field(description="Hiring company")
    url: str = Field(description="Direct URL to job posting")
    source: str = Field(description="Platform source name (e.g. Wuzzuf, Bayt.com, LinkedIn)")
    country: Optional[str] = Field(default=None, description="Job posting country")
    applied_salary: Optional[float] = Field(default=None, description="Target applying salary used")
    currency: Optional[str] = Field(default=None, description="Currency of applied salary")
    is_remote: bool = Field(default=False, description="Whether the job vacancy is remote")
    applying_ratio: Optional[float] = Field(default=None, description="Salary applying ratio (1.00 for Egypt, 0.60 for Remote, 0.80 for other local)")
    status: str = Field(
        default="NOT_IMPLEMENTED",
        description="Application status: APPLIED, ELIGIBLE_AUTO, REQUIRES_MANUAL, NOT_IMPLEMENTED, ERROR, SKIPPED",
    )
    can_auto_apply: bool = Field(default=False, description="Whether the job could be submitted automatically")
    recipient_email: Optional[str] = Field(default=None, description="Recipient email address for email applications")
    message: Optional[str] = Field(default=None, description="Status detail or error message")
    action_required: Optional[str] = Field(default=None, description="Instructions if manual application is required")
    applied_at: Optional[str] = Field(default=None, description="Timestamp of the application attempt")


class JobApplicationSummary(BaseModel):
    """Aggregate summary of batch job application execution."""

    metadata: dict[str, Any] = Field(description="Candidate, salary and execution metadata")
    total_processed: int = Field(default=0)
    applied_count: int = Field(default=0)
    requires_manual_count: int = Field(default=0)
    not_implemented_count: int = Field(default=0)
    skipped_count: int = Field(default=0)
    error_count: int = Field(default=0)
    applications: list[JobApplicationRecord] = Field(default_factory=list)
