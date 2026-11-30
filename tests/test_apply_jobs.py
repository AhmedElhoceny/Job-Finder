import json
import sys
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.graph import build_job_pipeline_graph
from pipeline.nodes.apply_jobs_node import apply_jobs_node
from scrapers import (
    ALL_SUPPORTED_BOARDS,
    ApplierDispatcher,
    BaseScraper,
    LinkedInJobsScraper,
    LinkedInPostsScraper,
    LinkedInScraper,
)

all_passed = True


def check(name: str, condition: bool, extra: str = ""):
    global all_passed
    if condition:
        print(f"[PASS] {name} {extra}")
    else:
        print(f"[FAIL] {name} {extra}")
        all_passed = False


# 1. Test BaseScraper and Scraper Skeleton Methods
dispatcher = ApplierDispatcher()

scrapers_to_test = [
    ("LinkedIn (Job)", LinkedInJobsScraper()),
    ("LinkedIn (Post)", LinkedInPostsScraper()),
    ("LinkedIn", LinkedInScraper()),
]

sample_job = {
    "id": "test_job_123",
    "title": "Senior Python Developer",
    "company": "Tech Solutions",
    "url": "https://example.com/jobs/123",
    "source": "General",
    "location": "Cairo, Egypt",
}

for name, scraper in scrapers_to_test:
    has_method = hasattr(scraper, "apply_job") and callable(getattr(scraper, "apply_job"))
    check(f"Scraper '{name}' has apply_job method", has_method)

    if has_method:
        res = scraper.apply_job(job=sample_job, applied_salary=68000.0)
        check(f"Scraper '{name}' returns valid application dict", isinstance(res, dict))
        check(f"Scraper '{name}' preserves applied_salary", res.get("applied_salary") == 68000.0)
        check(f"Scraper '{name}' has valid status", "status" in res)

# 2. Test ApplierDispatcher Source Routing
sources_to_test = [
    ("LinkedIn (Job)", "LinkedInJobsScraper"),
    ("LinkedIn (Post)", "LinkedInPostsScraper"),
    ("LinkedIn Jobs", "LinkedInJobsScraper"),
    ("LinkedIn Posts", "LinkedInPostsScraper"),
    ("LinkedIn", "LinkedInScraper"),
]

for src, expected_class in sources_to_test:
    resolved_scraper = dispatcher.get_scraper_for_source(src)
    actual_class = resolved_scraper.__class__.__name__
    check(
        f"Dispatcher maps source '{src}' to {expected_class}",
        actual_class == expected_class,
        f"(Got: {actual_class})",
    )

# 3. Test Node 5 (apply_jobs_node) Execution
mock_jobs = [
    {
        "id": "linkedin_post_1",
        "title": "Backend Engineer",
        "company": "Tech Employer",
        "url": "https://www.linkedin.com/posts/activity-111111",
        "source": "LinkedIn (Post)",
        "location": "Cairo, Egypt",
    },
    {
        "id": "linkedin_post_2",
        "title": "Full Stack Developer",
        "company": "Global Tech",
        "url": "https://www.linkedin.com/posts/activity-222222",
        "source": "LinkedIn (Post)",
        "location": "Dubai, UAE",
    },
]

mock_country_salaries = [
    {"country": "Egypt", "currency": "EGP", "applying_used_salary": 68000.0},
    {"country": "United Arab Emirates", "currency": "AED", "applying_used_salary": 16000.0},
]

test_json_out = "data/test_job_applications.json"
mock_state = {
    "discovered_jobs": mock_jobs,
    "country_salaries": mock_country_salaries,
    "job_applications_path": test_json_out,
    "candidate_name": "Adel Salah",
    "seniority_level": "Senior",
}

node_result = apply_jobs_node(mock_state)
check("Node 5 returns job_applications", "job_applications" in node_result)
check("Node 5 processed correct count", len(node_result.get("job_applications", [])) == len(mock_jobs))

# Verify output file
out_path = Path(test_json_out)
check("Applications JSON file written to disk", out_path.exists())

if out_path.exists():
    with open(out_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    check("JSON contains metadata", "metadata" in data)
    check("JSON contains applications list", "applications" in data and len(data["applications"]) == len(mock_jobs))

    first_app = data["applications"][0]
    check(
        "First application matches Egypt 100% Senior salary floored to 500 (131,500 EGP)",
        first_app.get("applied_salary") == 131500.0 and first_app.get("currency") == "EGP",
        f"(Got: {first_app.get('applied_salary')} {first_app.get('currency')})"
    )

    # Clean up test artifact
    out_path.unlink()

# 4. Test StateGraph Compilation with Node 5
graph = build_job_pipeline_graph()
check("LangGraph contains 'apply_to_jobs' node", "apply_to_jobs" in graph.nodes)
check("LangGraph contains all 5 pipeline nodes", len(graph.nodes) >= 6)  # 5 user nodes + __start__

# 5. Test Company Blacklist Filtering
from config.settings import Settings
from core.utils.company_filter import is_company_blacklisted

test_settings = Settings(company_blacklist="Acme Corp, BadCo , Meta, ")
check(
    "Settings.blacklisted_companies parses comma-separated values",
    test_settings.blacklisted_companies == ["acme corp", "badco", "meta"],
    f"(Got: {test_settings.blacklisted_companies})",
)
check(
    "Blacklist matches company field case-insensitively",
    is_company_blacklisted({"company": "ACME Corp Egypt", "title": "Dev"}, test_settings.blacklisted_companies),
)
check(
    "Blacklist matches whole word in post description/title",
    is_company_blacklisted(
        {"company": "LinkedIn Recruiter", "title": "Python Dev", "description_snippet": "Join BadCo today"},
        test_settings.blacklisted_companies,
    ),
)
check(
    "Blacklist does not false-positive on partial word in description",
    not is_company_blacklisted(
        {"company": "GoodTech", "title": "Backend Dev", "description_snippet": "Working with metadata pipelines"},
        test_settings.blacklisted_companies,
    ),
)
check(
    "Empty blacklist never blocks jobs",
    not is_company_blacklisted({"company": "Acme Corp", "title": "Dev"}, []),
)

# 6. Test max_emails limit in apply_jobs_node
two_email_jobs = [
    {
        "id": "email_post_1",
        "title": "Python Dev 1",
        "company": "Company One",
        "description_snippet": "Send CV to hr@companyone.com",
        "url": "https://www.linkedin.com/posts/activity-333333",
        "source": "LinkedIn (Post)",
        "location": "Cairo, Egypt",
    },
    {
        "id": "email_post_2",
        "title": "Python Dev 2",
        "company": "Company Two",
        "description_snippet": "Send CV to jobs@companytwo.com",
        "url": "https://www.linkedin.com/posts/activity-444444",
        "source": "LinkedIn (Post)",
        "location": "Cairo, Egypt",
    },
]
max_email_res = apply_jobs_node({
    "discovered_jobs": two_email_jobs,
    "job_applications_path": test_json_out,
    "seniority_level": "Senior",
    "max_emails": 1,
})
check(
    "max_emails=1 stops after 1 email is drafted/sent",
    (max_email_res.get("drafted_email_count", 0) + max_email_res.get("applied_count", 0)) == 1
    and len(max_email_res.get("job_applications", [])) == 1,
    f"(Got drafted={max_email_res.get('drafted_email_count')}, total={len(max_email_res.get('job_applications', []))})",
)
if out_path.exists():
    out_path.unlink()

# 7. Test Email Subject Extraction & Fallback
from core.email_service import EmailService

svc = EmailService(dry_run=True)
explicit_email = svc.compose_application_email(
    job_title="[HR Post] Senior Backend Developer",
    company="TechCo",
    post_url="https://linkedin.com/posts/1",
    candidate_name="Ahmed",
    candidate_email="ahmed@example.com",
    candidate_phone="+201000000000",
    candidate_location="Cairo",
    seniority_level="Senior",
    core_skills=["Python"],
    post_text='Hiring! Send CV to hr@techco.com with Subject: "Backend Dev - Cairo"',
)
check(
    "Uses explicit subject from post when present",
    explicit_email["subject"] == "Backend Dev - Cairo",
    f"(Got: {explicit_email['subject']!r})",
)

fallback_email = svc.compose_application_email(
    job_title="[HR Post] 🚀 Senior Backend Developer",
    company="TechCo",
    post_url="https://linkedin.com/posts/2",
    candidate_name="Ahmed",
    candidate_email="ahmed@example.com",
    candidate_phone="+201000000000",
    candidate_location="Cairo",
    seniority_level="Senior",
    core_skills=["Python"],
    post_text="Hiring! Send CV to hr@techco.com",
)
check(
    "Falls back to exact job title with no extra words",
    fallback_email["subject"] == "Senior Backend Developer",
    f"(Got: {fallback_email['subject']!r})",
)

# 8. Test Salary Floor to Multiple of 500
from core.utils.country_detector import _round_salary

check("Floors 5100 to 5000", _round_salary(5100) == 5000.0, f"(Got: {_round_salary(5100)})")
check("Floors 3800 to 3500", _round_salary(3800) == 3500.0, f"(Got: {_round_salary(3800)})")
check("Keeps exact 4000 as 4000", _round_salary(4000) == 4000.0, f"(Got: {_round_salary(4000)})")

# 9. Test Already-APPLIED Jobs Are Skipped
out_path.write_text(json.dumps({
    "applications": [
        {"job_id": "already_sent_1", "url": "https://www.linkedin.com/posts/already-sent-1", "status": "APPLIED"}
    ]
}), encoding="utf-8")
dedup_res = apply_jobs_node({
    "discovered_jobs": [
        {
            "id": "already_sent_1",
            "title": "Already Sent Job",
            "company": "OldCo",
            "description_snippet": "Send CV to hr@oldco.com",
            "url": "https://www.linkedin.com/posts/already-sent-1",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
        {
            "id": "unsent_job_2",
            "title": "Unsent Job",
            "company": "NewCo",
            "description_snippet": "Send CV to hr@newco.com",
            "url": "https://www.linkedin.com/posts/unsent-2",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
    ],
    "job_applications_path": test_json_out,
    "seniority_level": "Senior",
})
processed_ids = [a.get("job_id") for a in dedup_res.get("job_applications", [])]
check(
    "Skips already-APPLIED job and processes only unsent job",
    processed_ids == ["unsent_job_2"],
    f"(Got: {processed_ids})",
)
if out_path.exists():
    out_path.unlink()

if all_passed:
    print("\nALL APPLYING LEVEL & SKELETON TESTS PASSED!")
    sys.exit(0)
else:
    print("\nSOME APPLYING LEVEL TESTS FAILED!")
    sys.exit(1)
