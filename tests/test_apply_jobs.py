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
        "First application matches Egypt 90,000 EGP salary",
        first_app.get("applied_salary") == 90000.0 and first_app.get("currency") == "EGP",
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

# 10. Test Salary Omitted From Mail Body When Country Cannot Be Detected
posts_scraper = LinkedInPostsScraper()
no_country_res = posts_scraper.apply_job(
    {
        "id": "no_country_post",
        "title": "[HR Post] Backend Developer",
        "company": "UnknownCo",
        "description_snippet": "Send CV to hr@unknownco.com",
        "url": "https://www.linkedin.com/posts/no-country-1",
        "source": "LinkedIn (Post)",
        "location": "LinkedIn Feed / Remote",
    },
    dry_run=True,
)
check(
    "Omits Expected salary from email body when country cannot be detected",
    "Expected salary:" not in (no_country_res.get("body_preview") or ""),
    f"(Body: {no_country_res.get('body_preview')!r})",
)

with_country_res = posts_scraper.apply_job(
    {
        "id": "egypt_post",
        "title": "[HR Post] Backend Developer",
        "company": "CairoTech",
        "description_snippet": "Hiring in Cairo, Egypt. Send CV to hr@cairotech.com",
        "url": "https://www.linkedin.com/posts/egypt-1",
        "source": "LinkedIn (Post)",
        "location": "LinkedIn Feed / Remote",
    },
    dry_run=True,
)
check(
    "Includes Expected salary in email body when country is detected",
    "Expected salary: 90,000 EGP" in (with_country_res.get("body_preview") or ""),
    f"(Body: {with_country_res.get('body_preview')!r})",
)

# 11. Test Bilingual Query Builder (English + Arabic Equivalents + Egypt/Gulf MENA)
bilingual = LinkedInPostsScraper.build_bilingual_queries("Senior Software Developer")
ar_q = next((q for q, lang in bilingual if lang == "AR"), "")
en_eg_q = next((q for q, lang in bilingual if lang == "EN-EG"), "")
ar_eg_q = next((q for q, lang in bilingual if lang == "AR-EG"), "")
check(
    "Arabic query uses simple plain-text Arabic hiring terms without nested booleans",
    "مطلوب" in ar_q and "مطور برمجيات" in ar_q and " OR " not in ar_q,
    f"(Got AR query: {ar_q!r})",
)
check(
    "Includes Egypt & Gulf targeted queries for EN and AR",
    "Egypt" in en_eg_q and "مصر" in ar_eg_q,
    f"(Got EN-EG: {en_eg_q!r}, AR-EG: {ar_eg_q!r})",
)

# 12. Test Step 1: LinkedIn Easy Apply Scraping Params & Board Registration
jobs_scraper = LinkedInJobsScraper()
easy_params = jobs_scraper.build_search_params("Backend Developer", "Egypt", easy_apply_only=True)
all_params = jobs_scraper.build_search_params("Backend Developer", "Egypt", easy_apply_only=False)
check("Easy Apply search sets f_AL=true", easy_params.get("f_AL") == "true", f"(Got: {easy_params})")
check("Non-Easy Apply search omits f_AL", "f_AL" not in all_params)
check("ALL_SUPPORTED_BOARDS includes LinkedIn Jobs", "LinkedIn Jobs" in ALL_SUPPORTED_BOARDS)

# 13. Test Step 2: LinkedIn Easy Apply Field Resolution
check(
    "Easy Apply resolves Country dropdown even with leading empty option",
    jobs_scraper.resolve_field_answer("Country*", {"location": "Cairo, Egypt"}, options=["", "Indonesia", "Egypt", "Others"]) == "Egypt",
)
check(
    "Easy Apply resolves salary expectation",
    jobs_scraper.resolve_field_answer("Expected Monthly Salary", {}, applied_salary=90000.0) == "90000",
)
check(
    "Easy Apply resolves years of experience",
    jobs_scraper.resolve_field_answer("How many years of experience do you have with Python?", {"estimated_years_of_experience": 6.2}) == "6",
)
check(
    "Easy Apply resolves Yes/No radio option for work authorization",
    jobs_scraper.resolve_field_answer("Are you legally authorized to work?", {}, options=["Yes", "No"]) == "Yes",
)
check(
    "Easy Apply resolves notice period",
    jobs_scraper.resolve_field_answer("What is your notice period in days?", {}) == "30",
)
cv_mock_profile = {
    "candidate_name": "Ahmed Elhoceny",
    "contact_phone": "+20 1036746013",
    "contact_email": "ahmedelhoceny741@gmail.com",
    "location": "Cairo, Egypt",
    "nuextract_raw": {
        "phone": "+20 1036746013",
        "email": "ahmedelhoceny741@gmail.com",
        "website": "https://www.linkedin.com/in/ahmed-elhoceny-3181a117b",
    },
}
check(
    "Easy Apply resolves exact CV phone number",
    jobs_scraper.resolve_field_answer("Mobile phone number*", cv_mock_profile) == "+20 1036746013",
)
check(
    "Easy Apply resolves exact CV email",
    jobs_scraper.resolve_field_answer("Email address", cv_mock_profile) == "ahmedelhoceny741@gmail.com",
)
check(
    "Easy Apply resolves exact CV first and last name",
    jobs_scraper.resolve_field_answer("First name", cv_mock_profile) == "Ahmed"
    and jobs_scraper.resolve_field_answer("Last name", cv_mock_profile) == "Elhoceny",
)
check(
    "Easy Apply resolves LinkedIn/website URL from nuextract_raw",
    jobs_scraper.resolve_field_answer("LinkedIn Profile", cv_mock_profile) == "https://www.linkedin.com/in/ahmed-elhoceny-3181a117b",
)
check(
    "Easy Apply resolves dropdown experience range (e.g. '3-5 years')",
    jobs_scraper.resolve_field_answer(
        "How many years of experience do you have with C#?",
        {"estimated_years_of_experience": 5},
        options=["Select an option", "0-1 years", "1-3 years", "3-5 years", "5+ years"],
    ) == "5+ years",
)
check(
    "Easy Apply resolves degree dropdown",
    jobs_scraper.resolve_field_answer(
        "Highest level of education",
        {},
        options=["Select an option", "High School", "Bachelor's Degree", "Master's Degree"],
    ) == "Bachelor's Degree",
)
check(
    "Easy Apply resolves notice period dropdown",
    jobs_scraper.resolve_field_answer(
        "Notice period",
        {},
        options=["Select an option", "15 days", "1 month", "2 months"],
    ) == "1 month",
)
check(
    "Easy Apply falls back to first valid option for unknown required dropdown",
    jobs_scraper.resolve_field_answer(
        "Preferred shift",
        {},
        options=["Select an option", "Day", "Night"],
    ) == "Day",
)
check(
    "Easy Apply sets Nationality dropdown to Egyptian",
    jobs_scraper.resolve_field_answer(
        "What is your nationality?",
        {},
        options=["Select an option", "American", "Egyptian", "Saudi"],
    ) == "Egyptian",
)
check(
    "Easy Apply sets Nationality text input to Egyptian",
    jobs_scraper.resolve_field_answer("Nationality", {}) == "Egyptian",
)
scenario_ans = jobs_scraper.resolve_field_answer(
    "Describe a hard situation you faced and how you solved it",
    cv_mock_profile,
)
check(
    "Easy Apply answers scenario/hard situation questions instead of skipping",
    bool(scenario_ans and len(scenario_ans.strip()) > 30),
    f"(Got length: {len(scenario_ans or '')})",
)
check(
    "Validation repair: whole number larger than 0 -> 1+",
    jobs_scraper._resolve_validation_error_value("Enter a whole number larger than 0", "Years of experience", "0") == "1",
)
check(
    "Validation repair: between 10 and 20 -> clamped",
    jobs_scraper._resolve_validation_error_value("Enter a number between 10 and 20", "Experience", "5") == "10",
)
check(
    "Validation repair: whole number strips non-digits",
    jobs_scraper._resolve_validation_error_value("Please enter a whole number", "Expected salary", "90,000 EGP") == "90000",
)
check(
    "Validation repair: minimum characters expands text",
    len(jobs_scraper._resolve_validation_error_value("Must be at least 50 characters", "Describe challenge", "Short") or "") >= 51,
)
check(
    "Validation repair: URL adds https:// prefix",
    jobs_scraper._resolve_validation_error_value("Enter a valid URL", "Portfolio URL", "github.com/user") == "https://github.com/user",
)
check(
    "Multilingual Arabic: Nationality dropdown -> مصري",
    jobs_scraper.resolve_field_answer("الجنسية", {}, options=["حدد خيارًا", "سعودي", "مصري", "إماراتي"]) == "مصري",
)
check(
    "Multilingual Spanish: Yes/No -> Sí",
    jobs_scraper.resolve_field_answer("¿Tienes autorización para trabajar?", {}, options=["Sí", "No"]) == "Sí",
)
check(
    "CV companies extracted for experience pruning",
    jobs_scraper._get_cv_companies({"nuextract_raw": {"experience": [{"company": "FlairsTech"}, {"company": "LuminSoft"}]}}) == ["FlairsTech", "LuminSoft"],
)

# 14. Test Step 3: Node 5 routes LinkedIn Jobs when enabled_boards=['LinkedIn Jobs']
jobs_only_res = apply_jobs_node({
    "discovered_jobs": [
        {
            "id": "li_post_only",
            "title": "Post Role",
            "company": "PostCo",
            "url": "https://www.linkedin.com/posts/post-1",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
        {
            "id": "li_job_only",
            "title": "Formal Job Role",
            "company": "JobCo",
            "url": "https://example.com/non-linkedin-job",
            "source": "LinkedIn (Job)",
            "location": "Cairo, Egypt",
        },
    ],
    "enabled_boards": ["LinkedIn Jobs"],
    "job_applications_path": test_json_out,
})
routed_ids = [a.get("job_id") for a in jobs_only_res.get("job_applications", [])]
check(
    "Node 5 filters to LinkedIn (Job) items when enabled_boards=['LinkedIn Jobs']",
    routed_ids == ["li_job_only"],
    f"(Got: {routed_ids})",
)
if out_path.exists():
    out_path.unlink()

# 15. Test Duplicate Email Defense via Gmail Sent Mail (EmailService & Node 5)
from unittest.mock import MagicMock, patch
from config.settings import Settings as DupTestSettings

unconfigured_svc = EmailService(settings=DupTestSettings(smtp_user="", smtp_password=""), dry_run=True)
check(
    "Gmail check returns False safely when SMTP credentials are not configured",
    not unconfigured_svc.has_previous_email_in_gmail("hr@duptest.com"),
)

mock_imap_instance = MagicMock()
mock_imap_instance.list.return_value = ("OK", [b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"'])
mock_imap_instance.select.return_value = ("OK", [b"1"])
mock_imap_instance.search.side_effect = lambda _charset, _crit, addr: (
    ("OK", [b"42"]) if "hr@duptest.com" in addr.lower() else ("OK", [b""])
)

gmail_svc = EmailService(
    settings=DupTestSettings(smtp_user="me@gmail.com", smtp_password="app-password"),
    dry_run=True,
)
with patch("core.email_service.imaplib.IMAP4_SSL", return_value=mock_imap_instance):
    check(
        "Gmail IMAP detects previously sent email in Sent Mail",
        gmail_svc.has_previous_email_in_gmail("HR@DupTest.com"),
    )
    check(
        "Gmail IMAP returns False for unsent recipient",
        not gmail_svc.has_previous_email_in_gmail("talent@freshco.com"),
    )

dup_send_res = gmail_svc.send_application_email(
    to_email="hr@duptest.com",
    subject="Backend Dev",
    body_text="Applying again",
)
check(
    "EmailService blocks sending when previous email exists in Gmail Sent Mail",
    dup_send_res.get("status") == "SKIPPED" and dup_send_res.get("skipped") is True and not dup_send_res.get("success"),
    f"(Got: {dup_send_res.get('status')})",
)

dup_node_res = apply_jobs_node({
    "discovered_jobs": [
        {
            "id": "post_prev_emailed",
            "title": "Python Dev A",
            "company": "DupTest",
            "description_snippet": "Send CV to hr@duptest.com",
            "url": "https://www.linkedin.com/posts/dup-1",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
        {
            "id": "post_new_email_1",
            "title": "Python Dev B",
            "company": "FreshCo",
            "description_snippet": "Send CV to talent@freshco.com",
            "url": "https://www.linkedin.com/posts/dup-2",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
        {
            "id": "post_new_email_2_same_recipient",
            "title": "Python Dev C",
            "company": "FreshCo",
            "description_snippet": "Send CV to talent@freshco.com",
            "url": "https://www.linkedin.com/posts/dup-3",
            "source": "LinkedIn (Post)",
            "location": "Cairo, Egypt",
        },
    ],
    "enabled_boards": ["LinkedIn Posts"],
    "job_applications_path": test_json_out,
    "email_service": gmail_svc,
})
dup_statuses = {a.get("job_id"): a.get("status") for a in dup_node_res.get("job_applications", [])}
check(
    "Node 5 skips post whose email exists in Gmail Sent Mail",
    dup_statuses.get("post_prev_emailed") == "SKIPPED",
    f"(Got: {dup_statuses})",
)
check(
    "Node 5 drafts first post for new email and skips second post with same email in batch",
    dup_statuses.get("post_new_email_1") == "DRAFTED_EMAIL"
    and dup_statuses.get("post_new_email_2_same_recipient") == "SKIPPED",
    f"(Got: {dup_statuses})",
)
check(
    "Node 5 reports skipped_count == 2",
    dup_node_res.get("skipped_count") == 2,
    f"(Got: {dup_node_res.get('skipped_count')})",
)

if out_path.exists():
    out_path.unlink()

if all_passed:
    print("\nALL APPLYING LEVEL & SKELETON TESTS PASSED!")
    sys.exit(0)
else:
    print("\nSOME APPLYING LEVEL TESTS FAILED!")
    sys.exit(1)
