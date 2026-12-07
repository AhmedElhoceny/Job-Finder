import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from config.settings import get_settings
from core.database import JobDatabase
from core.email_service import EmailService
from core.models.job_application import JobApplicationRecord, JobApplicationSummary
from core.utils.company_filter import is_company_blacklisted
from core.utils.country_detector import resolve_job_country
from pipeline.state import CVPipelineState
from scrapers.applier_dispatcher import ApplierDispatcher
from scrapers.linkedin_jobs_scraper import LinkedInJobsScraper

logger = logging.getLogger(__name__)


def apply_jobs_node(state: CVPipelineState) -> dict[str, Any]:
    """LangGraph Node 5: The Applying Level.

    Takes discovered jobs, extracts each job's source platform and country,
    looks up the targeted 80% application salary from Node 4, and routes the application
    to the corresponding platform scraper/applier.
    """
    logger.info("[Node 5: Job Application Dispatcher] Initializing the Applying Level...")

    settings = get_settings()
    output_path = Path(
        state.get("job_applications_path")
        or getattr(settings, "job_applications_path", "data/job_applications.json")
    )
    auto_submit = state.get("auto_submit", False)
    max_apply_jobs = state.get("max_apply_jobs", 50)
    max_emails = state.get("max_emails")

    # 1. Load candidate profile and target roles
    candidate_profile = state.get("cv_profile") or {}
    if not candidate_profile:
        cv_profile_path = Path("data/cv_profile.json")
        if cv_profile_path.exists():
            try:
                candidate_profile = json.loads(cv_profile_path.read_text(encoding="utf-8"))
            except Exception as e:
                logger.warning(f"Could not load cv_profile.json: {e}")

    seniority = state.get("seniority_level") or candidate_profile.get("seniority_level") or "Senior"
    estimated_experience = (
        state.get("estimated_years_of_experience")
        if state.get("estimated_years_of_experience") is not None
        else candidate_profile.get("estimated_years_of_experience")
    )

    # 2. Load country salary analysis data from Node 4
    country_salary_map: dict[str, dict[str, Any]] = {}
    country_salaries_list = state.get("country_salaries") or []

    if not country_salaries_list:
        salary_json_path = Path(state.get("country_salaries_path") or "data/country_salaries.json")
        if salary_json_path.exists():
            try:
                sal_data = json.loads(salary_json_path.read_text(encoding="utf-8"))
                country_salaries_list = sal_data.get("countries", [])
                country_salary_map = sal_data.get("by_country", {})
            except Exception as e:
                logger.warning(f"Could not load country_salaries.json: {e}")

    if not country_salary_map and country_salaries_list:
        for item in country_salaries_list:
            c_name = item.get("country")
            if c_name:
                country_salary_map[c_name] = item

    # 3. Collect jobs to process (focusing on LinkedIn Posts, ignoring formal job listings for now)
    jobs = state.get("discovered_jobs") or []
    if not jobs:
        discovered_path = Path("data/discovered_jobs.json")
        if discovered_path.exists():
            try:
                jobs = json.loads(discovered_path.read_text(encoding="utf-8"))
                logger.info(f"[Node 5] Loaded {len(jobs)} vacancies from {discovered_path} as fallback.")
            except Exception as e:
                logger.warning(f"Could not load discovered_jobs.json: {e}")

    # Filter jobs based on enabled_boards if specified (Posts, Jobs, or both)
    enabled_boards = state.get("enabled_boards")
    if enabled_boards:
        boards_lower = {b.lower() for b in enabled_boards}
        allow_posts = any("post" in b or b == "linkedin" for b in boards_lower)
        allow_jobs = any("job" in b or b == "linkedin" for b in boards_lower)
        candidate_jobs = [
            j for j in jobs
            if (allow_posts and "post" in (j.get("source") or "").lower())
            or (allow_jobs and "job" in (j.get("source") or "").lower())
        ]
        if not candidate_jobs:
            candidate_jobs = jobs
    else:
        candidate_jobs = list(jobs)

    if settings.blacklisted_companies:
        before_count = len(candidate_jobs)
        candidate_jobs = [j for j in candidate_jobs if not is_company_blacklisted(j)]
        skipped = before_count - len(candidate_jobs)
        if skipped:
            logger.info(f"[Node 5] Skipped {skipped} job(s) matching COMPANY_BLACKLIST.")

    dispatcher = ApplierDispatcher(request_delay=0.5)
    db = JobDatabase()

    # Skip jobs already marked APPLIED in SQLite or previous job_applications.json so they are never sent twice
    already_applied_urls: set[str] = set()
    already_applied_ids: set[str] = set()
    try:
        with db._get_connection() as conn:
            rows = conn.execute("SELECT id, url FROM jobs WHERE status = 'APPLIED'").fetchall()
            for r in rows:
                if r[0]:
                    already_applied_ids.add(str(r[0]))
                if r[1]:
                    already_applied_urls.add(str(r[1]))
    except Exception as e:
        logger.debug(f"Could not query applied jobs from DB: {e}")

    if output_path.exists():
        try:
            prev_data = json.loads(output_path.read_text(encoding="utf-8"))
            for prev_app in prev_data.get("applications", []):
                if prev_app.get("status") == "APPLIED":
                    if prev_app.get("job_id"):
                        already_applied_ids.add(str(prev_app["job_id"]))
                    if prev_app.get("url"):
                        already_applied_urls.add(str(prev_app["url"]))
        except Exception as e:
            logger.debug(f"Could not read previous {output_path}: {e}")

    if already_applied_ids or already_applied_urls:
        before_dedup = len(candidate_jobs)
        candidate_jobs = [
            j for j in candidate_jobs
            if str(j.get("id", "")) not in already_applied_ids
            and str(j.get("url", "")) not in already_applied_urls
        ]
        skipped_applied = before_dedup - len(candidate_jobs)
        if skipped_applied:
            logger.info(f"[Node 5] Skipped {skipped_applied} already-APPLIED job(s).")

    # Prioritize actionable items: posts with recruiter emails + formal LinkedIn Jobs first
    with_email = []
    formal_jobs = []
    without_email = []
    for j in candidate_jobs:
        src = (j.get("source") or "").lower()
        text = f"{j.get('title', '')} {j.get('company', '')} {j.get('description_snippet', '')}"
        if EmailService.extract_emails_from_text(text):
            with_email.append(j)
        elif "job" in src or "linkedin.com/jobs" in (j.get("url") or "").lower():
            formal_jobs.append(j)
        else:
            without_email.append(j)
    ordered_jobs = with_email + formal_jobs + without_email

    jobs_to_process = ordered_jobs[:max_apply_jobs] if max_apply_jobs else ordered_jobs
    logger.info(
        f"[Node 5] Queued {len(jobs_to_process)} unsent item(s) "
        f"({len(with_email)} email posts, {len(formal_jobs)} Easy Apply jobs)."
    )

    application_records: list[JobApplicationRecord] = []
    applied_count = 0
    drafted_count = 0
    eligible_auto_count = 0
    requires_manual_count = 0
    not_implemented_count = 0
    skipped_count = 0
    error_count = 0
    seen_emails_in_batch: set[str] = set()

    # Ensure dry_run is True by default unless live_send is explicitly True
    live_send = state.get("live_send", False)
    email_dry_run = not live_send if live_send else state.get("email_dry_run", True)
    headless = state.get("headless", True)
    email_svc = state.get("email_service") or EmailService(dry_run=email_dry_run)

    # Reuse a single Playwright browser/context if any formal LinkedIn Jobs are in the batch
    has_linkedin_jobs = any("linkedin.com/jobs" in (j.get("url") or "").lower() for j in jobs_to_process)
    auth_state_path = settings.base_dir / "data" / "linkedin_auth.json"
    profile_dir = settings.base_dir / "data" / "linkedin_browser_profile"

    pw_handle = None
    pw_browser = None
    pw_context = None

    if has_linkedin_jobs and (LinkedInJobsScraper._has_valid_auth_state(auth_state_path) or profile_dir.exists()):
        try:
            from playwright.sync_api import sync_playwright
            pw_handle = sync_playwright().start()
            if LinkedInJobsScraper._has_valid_auth_state(auth_state_path):
                pw_browser = pw_handle.chromium.launch(headless=headless)
                pw_context = pw_browser.new_context(
                    storage_state=str(auth_state_path),
                    viewport={"width": 1280, "height": 900},
                )
            else:
                pw_context = pw_handle.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    headless=headless,
                    viewport={"width": 1280, "height": 900},
                )
            logger.info(f"[Node 5] Shared Playwright session initialized (headless={headless}).")
        except Exception as e:
            logger.warning(f"[Node 5] Could not initialize shared Playwright session: {e}")

    logger.info(f"[Node 5] Processing applications for {len(jobs_to_process)} job postings (email_dry_run={email_dry_run})...")

    try:
        for job in jobs_to_process:
            job_dict = job if isinstance(job, dict) else job.model_dump()
            job_url = job_dict.get("url", "")
            source = job_dict.get("source", "Unknown")

            # Resolve country, currency, remote status, and targeted application salary
            from core.utils.country_detector import calculate_job_target_salary

            sal_calc = calculate_job_target_salary(
                job=job_dict,
                seniority_level=seniority,
                estimated_experience=estimated_experience,
            )
            country = sal_calc["country"]
            applied_salary = sal_calc["applied_salary"]
            currency = sal_calc["currency"]
            is_remote = sal_calc["is_remote"]
            applying_ratio = sal_calc["applying_ratio"]

            # Check if any extracted email in this post was already emailed in Gmail Sent Mail or in this batch
            post_text_for_email = f"{job_dict.get('title', '')} {job_dict.get('company', '')} {job_dict.get('description_snippet', '')}"
            detected_emails = EmailService.extract_emails_from_text(post_text_for_email)
            primary_detected = None
            if detected_emails:
                primary_detected = detected_emails[0]
                for em in detected_emails:
                    if any(k in em for k in ["career", "job", "hr@", "recruiting", "talent"]):
                        primary_detected = em
                        break

            if primary_detected and (
                primary_detected in seen_emails_in_batch
                or email_svc.has_previous_email_in_gmail(primary_detected)
            ):
                result = {
                    "job_id": str(job_dict.get("id", "")),
                    "title": job_dict.get("title", ""),
                    "company": job_dict.get("company", ""),
                    "url": job_url,
                    "source": source,
                    "country": country,
                    "currency": currency,
                    "applied_salary": applied_salary,
                    "is_remote": is_remote,
                    "applying_ratio": applying_ratio,
                    "status": "SKIPPED",
                    "can_auto_apply": False,
                    "recipient_email": primary_detected,
                    "message": f"Skipped: a previous email to {primary_detected} already exists in Gmail Sent Mail.",
                    "action_required": None,
                }
            else:
                # Dispatch application to platform-specific scraper
                result = dispatcher.apply_to_job(
                    job=job_dict,
                    candidate_profile=candidate_profile,
                    applied_salary=applied_salary,
                    auto_submit=auto_submit,
                    dry_run=email_dry_run,
                    live_send=live_send,
                    playwright_context=pw_context,
                    headless=headless,
                    email_service=email_svc,
                )

            recipient_email = result.get("recipient_email") or primary_detected
            status = result.get("status", "NOT_IMPLEMENTED")
            if status in ("APPLIED", "DRAFTED_EMAIL") and recipient_email:
                seen_emails_in_batch.add(recipient_email.strip().lower())
            if status == "APPLIED":
                applied_count += 1
            elif status == "DRAFTED_EMAIL":
                drafted_count += 1
            elif status == "ELIGIBLE_AUTO":
                eligible_auto_count += 1
            elif status == "REQUIRES_MANUAL":
                requires_manual_count += 1
            elif status == "NOT_IMPLEMENTED":
                not_implemented_count += 1
            elif status == "SKIPPED":
                skipped_count += 1
            elif status == "ERROR":
                error_count += 1

            rec = JobApplicationRecord(
                job_id=str(result.get("job_id", job_dict.get("id", ""))),
                title=result.get("title") or job_dict.get("title", ""),
                company=result.get("company") or job_dict.get("company", ""),
                url=job_url,
                source=source,
                country=result.get("country") or country,
                applied_salary=result.get("applied_salary") or applied_salary,
                currency=result.get("currency") or currency,
                is_remote=result.get("is_remote", is_remote),
                applying_ratio=result.get("applying_ratio", applying_ratio),
                status=status,
                can_auto_apply=result.get("can_auto_apply", False),
                recipient_email=recipient_email,
                message=result.get("message"),
                action_required=result.get("action_required"),
                applied_at=datetime.now().isoformat(),
            )
            application_records.append(rec)

            # Update SQLite database
            try:
                with db._get_connection() as conn:
                    conn.execute(
                        "UPDATE jobs SET status = ? WHERE url = ? OR id = ?",
                        (status, job_url, rec.job_id),
                    )
                    conn.commit()
            except Exception as e:
                logger.debug(f"Could not update status in DB for job {rec.job_id}: {e}")

            if max_emails is not None and (applied_count + drafted_count + eligible_auto_count) >= max_emails:
                logger.info(f"[Node 5] Reached max_emails/apply limit ({max_emails}). Stopping further dispatches.")
                break
    finally:
        if pw_context is not None:
            try:
                pw_context.close()
            except Exception:
                pass
        if pw_browser is not None:
            try:
                pw_browser.close()
            except Exception:
                pass
        if pw_handle is not None:
            try:
                pw_handle.stop()
            except Exception:
                pass

    # 4. Save results to data/job_applications.json
    output_path.parent.mkdir(parents=True, exist_ok=True)
    summary_data = {
        "metadata": {
            "generated_at": datetime.now().isoformat(),
            "candidate_name": candidate_profile.get("candidate_name", "Candidate"),
            "total_processed": len(application_records),
            "applied_count": applied_count,
            "drafted_email_count": drafted_count,
            "requires_manual_count": requires_manual_count,
            "not_implemented_count": not_implemented_count,
            "skipped_count": skipped_count,
            "error_count": error_count,
            "email_dry_run": email_dry_run,
            "auto_submit_enabled": auto_submit,
        },
        "applications": [rec.model_dump() for rec in application_records],
    }

    output_path.write_text(json.dumps(summary_data, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"[Node 5] Wrote {len(application_records)} application records to {output_path.resolve()}")

    return {
        "job_applications": [rec.model_dump() for rec in application_records],
        "job_applications_path": output_path.as_posix(),
        "applied_count": applied_count,
        "drafted_email_count": drafted_count,
        "requires_manual_count": requires_manual_count,
        "not_implemented_count": not_implemented_count,
        "skipped_count": skipped_count,
        "current_stage": "jobs_applied",
        "status_messages": [
            f"Node 5: Processed {len(application_records)} applications across scrapers "
            f"(Applied: {applied_count}, Drafted Emails: {drafted_count}, Skipped Duplicate: {skipped_count}, Manual: {requires_manual_count}, Pending Implementation: {not_implemented_count}). "
            f"Saved to '{output_path.as_posix()}'."
        ],
    }
