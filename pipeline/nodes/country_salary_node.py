import json
import logging
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config.settings import get_settings
from core.models.country_salary import CountrySalaryItem, CountrySalaryReport
from core.utils.country_detector import (
    calculate_country_salary_data,
    resolve_job_country,
)
from pipeline.state import CVPipelineState

logger = logging.getLogger(__name__)


def country_salary_node(state: CVPipelineState) -> dict[str, Any]:
    """LangGraph Node 4: Extracts countries from discovered job vacancies and produces

    a country-by-country salary analysis JSON file detailing:
    1. Average Expected Salary (market benchmark for candidate's role & seniority)
    2. Applying Used Salary (strictly 80% of the Average Expected Salary)
    """
    logger.info("[Node 4: Country Salary Analysis] Evaluating country vacancies and computing 80% application salary rates...")

    default_path = get_settings().country_salaries_path or "data/country_salaries.json"

    # 1. Recover candidate parameters from state or fallback to data/cv_profile.json
    candidate_name = state.get("candidate_name")
    seniority_level = state.get("seniority_level")
    target_roles = state.get("target_roles", [])
    estimated_experience = state.get("estimated_years_of_experience")

    if not seniority_level or not target_roles:
        cached_profile_file = Path("data/cv_profile.json")
        if cached_profile_file.exists():
            try:
                cached = json.loads(cached_profile_file.read_text(encoding="utf-8"))
                candidate_name = candidate_name or cached.get("candidate_name")
                seniority_level = seniority_level or cached.get("seniority_level")
                target_roles = target_roles or cached.get("current_or_target_roles", [])
                estimated_experience = (
                    estimated_experience
                    if estimated_experience is not None
                    else cached.get("estimated_years_of_experience")
                )
            except Exception as e:
                logger.warning(f"Could not load cv_profile.json for salary node: {e}")

    primary_role = target_roles[0] if target_roles else "Software Engineer"
    seniority = seniority_level or "Mid"

    # 2. Collect jobs from state, with fallback to data/discovered_jobs.json
    jobs = state.get("discovered_jobs", [])
    if not jobs:
        discovered_path = Path("data/discovered_jobs.json")
        if discovered_path.exists():
            try:
                jobs = json.loads(discovered_path.read_text(encoding="utf-8"))
                logger.info(f"[Node 4] Loaded {len(jobs)} vacancies from {discovered_path} as fallback.")
            except Exception as e:
                logger.warning(f"Could not read discovered_jobs.json: {e}")

    # 3. Detect and tally countries from discovered jobs
    country_counts: Counter = Counter()
    for job in jobs:
        c = resolve_job_country(job)
        country_counts[c] += 1

    # If still no jobs or countries found, default to primary relevant markets
    if not country_counts:
        default_markets = ["Egypt", "Saudi Arabia", "United Arab Emirates", "Germany", "Remote / Global"]
        for m in default_markets:
            country_counts[m] = 0

    # 4. Compute Average Expected Salary and 80% Applying Used Salary for each country
    salary_items: list[CountrySalaryItem] = []
    by_country_map: dict[str, dict[str, Any]] = {}

    # Sort countries by job count descending, then alphabetically
    sorted_countries = sorted(country_counts.items(), key=lambda x: (-x[1], x[0]))

    for country, count in sorted_countries:
        sal_data = calculate_country_salary_data(
            country=country,
            job_count=count,
            seniority_level=seniority,
            target_role=primary_role,
            estimated_experience=estimated_experience,
        )
        item = CountrySalaryItem.model_validate(sal_data)
        salary_items.append(item)
        by_country_map[country] = sal_data

    # 5. Build structured report
    output_path = Path(state.get("country_salaries_path") or default_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    report_data = {
        "metadata": {
            "generated_at": datetime.now().isoformat(),
            "candidate_name": candidate_name or "Candidate",
            "target_role": primary_role,
            "all_target_roles": target_roles,
            "seniority_level": seniority,
            "estimated_years_of_experience": estimated_experience or 0.0,
            "applying_salary_rules": {
                "egypt": "100% in local currency (EGP)",
                "gulf": "80% in local currency (AED, SAR, etc.) for onsite, 60% in USD for remote",
                "other_countries_and_remote": "Send in USD (80% for onsite, 60% for remote)",
            },
            "total_vacancies_analyzed": len(jobs),
            "total_countries_detected": len(salary_items),
        },
        "countries": [item.model_dump() for item in salary_items],
        "by_country": by_country_map,
    }

    # 6. Save new JSON file
    output_path.write_text(json.dumps(report_data, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"[Node 4] Wrote country salary analysis to: {output_path.resolve()}")

    return {
        "country_salaries": [item.model_dump() for item in salary_items],
        "country_salaries_path": output_path.as_posix(),
        "current_stage": "country_salaries_analyzed",
        "status_messages": [
            f"Node 4: Generated Country Salary Analysis for {len(salary_items)} countries "
            f"across {len(jobs)} vacancies (Egypt: 100% EGP, Gulf: 80% local, Remote: 60% USD). "
            f"Saved to '{output_path.as_posix()}'."
        ],
    }
