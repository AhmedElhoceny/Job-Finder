from typing import Any, Optional
from pydantic import BaseModel, Field


class CountrySalaryItem(BaseModel):
    """Detailed salary analysis for a specific country based on discovered job vacancies."""

    country: str = Field(description="Standardized country name (e.g. Egypt, UAE, Saudi Arabia, Germany)")
    currency: str = Field(description="ISO 4217 Currency Code (e.g. EGP, AED, SAR, USD, EUR, INR)")
    period: str = Field(default="monthly", description="Compensation period: 'monthly' or 'annual'")
    job_count: int = Field(default=0, description="Total number of job vacancies discovered in this country")
    average_expected_salary: float = Field(
        description="Average market expected salary for the candidate's role and seniority in this country"
    )
    applying_used_salary: float = Field(
        description="Recommended application salary (100% for Egypt, 60% for Remote, 80% for local onsite)"
    )
    applying_ratio: float = Field(
        default=0.80,
        description="Application salary ratio: 1.00 for Egypt, 0.60 for Remote, 0.80 for local onsite",
    )
    average_expected_salary_formatted: str = Field(
        description="Human-readable formatted Average Expected Salary with currency and period"
    )
    applying_used_salary_formatted: str = Field(
        description="Human-readable formatted Applying Used Salary with currency and period"
    )
    remote_applying_used_salary: Optional[float] = Field(
        default=None,
        description="Applying salary for remote positions (strictly 60% in USD for non-Egypt)",
    )
    remote_applying_used_salary_formatted: Optional[str] = Field(
        default=None,
        description="Formatted remote applying salary",
    )
    usd_equivalent_monthly: Optional[float] = Field(
        default=None, description="Estimated monthly USD equivalent for cross-country comparison"
    )
    seniority_level: Optional[str] = Field(
        default=None, description="Seniority level evaluated (e.g. Entry, Junior, Mid, Senior, Lead)"
    )
    target_role: Optional[str] = Field(
        default=None, description="Primary job title or domain benchmarked"
    )


class CountrySalaryReport(BaseModel):
    """Container report persisted into JSON with metadata and country breakdown."""

    metadata: dict[str, Any] = Field(description="Execution and candidate metadata")
    countries: list[CountrySalaryItem] = Field(description="List of country salary items sorted by vacancy count")
    by_country: dict[str, dict[str, Any]] = Field(
        description="Dictionary mapping country name directly to its salary and application metrics"
    )
