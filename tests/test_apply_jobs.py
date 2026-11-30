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
        "First application matches Egypt 100% Senior salary (132,000 EGP)",
        first_app.get("applied_salary") == 132000.0 and first_app.get("currency") == "EGP",
        f"(Got: {first_app.get('applied_salary')} {first_app.get('currency')})"
    )

    # Clean up test artifact
    out_path.unlink()

# 4. Test StateGraph Compilation with Node 5
graph = build_job_pipeline_graph()
check("LangGraph contains 'apply_to_jobs' node", "apply_to_jobs" in graph.nodes)
check("LangGraph contains all 5 pipeline nodes", len(graph.nodes) >= 6)  # 5 user nodes + __start__

if all_passed:
    print("\nALL APPLYING LEVEL & SKELETON TESTS PASSED!")
    sys.exit(0)
else:
    print("\nSOME APPLYING LEVEL TESTS FAILED!")
    sys.exit(1)
