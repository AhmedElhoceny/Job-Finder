import json
import sys
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.utils.country_detector import (
    calculate_country_salary_data,
    calculate_job_target_salary,
    resolve_job_country,
)
from pipeline.nodes.country_salary_node import country_salary_node
from pipeline.graph import build_job_pipeline_graph

all_passed = True


def check(name: str, condition: bool, extra: str = ""):
    global all_passed
    if condition:
        print(f"[PASS] {name} {extra}")
    else:
        print(f"[FAIL] {name} {extra}")
        all_passed = False


# 1. Test Country Detection
test_detection_cases = [
    ({"location": "Cairo, Egypt", "source": "Wuzzuf"}, "Egypt"),
    ({"location": "Giza", "source": "Forasna"}, "Egypt"),
    ({"location": "Dubai", "source": "GulfTalent"}, "United Arab Emirates"),
    ({"location": "Riyadh, Saudi Arabia", "source": "Bayt.com"}, "Saudi Arabia"),
    ({"location": "Doha, Qatar", "source": "Bayt.com"}, "Qatar"),
    ({"location": "Bengaluru, India", "source": "Naukri"}, "India"),
    ({"location": "Dhaka", "source": "Bdjobs"}, "Bangladesh"),
    ({"location": "Casablanca", "source": "ReKrute"}, "Morocco"),
    ({"location": "Algiers", "source": "Emploitic"}, "Algeria"),
    ({"location": "Berlin, Germany", "source": "LinkedIn (Job)"}, "Germany"),
    ({"location": "Toronto, ON", "source": "LinkedIn (Post)"}, "Canada"),
    ({"location": "Singapore", "source": "MyCareersFuture"}, "Singapore"),
    ({"location": "Seoul", "source": "Saramin"}, "South Korea"),
    ({"location": "Tokyo", "source": "Doda"}, "Japan"),
    ({"location": "LinkedIn Feed / Remote", "source": "LinkedIn (Post)"}, "Remote / Global"),
]

for job, expected in test_detection_cases:
    res = resolve_job_country(job)
    check(f"Country resolution: '{job.get('location')}' on '{job.get('source')}'", res == expected, f"(Got: '{res}', Expected: '{expected}')")

# 2. Test Salary Calculation Rules:
# - Egypt: 100% in EGP
# - Gulf: 80% in local currency (plus 60% in USD for remote)
# - Remote: 60% in USD
# - Other countries: in USD (80% onsite, 60% remote)

# Egypt: 90,000 EGP (onsite, hybrid, or remote)
eg_sal = calculate_country_salary_data("Egypt", job_count=10, seniority_level="Senior")
check("Egypt currency is EGP", eg_sal["currency"] == "EGP")
check("Egypt applied salary is 90,000 EGP", eg_sal["applying_used_salary"] == 90000.0)

# Gulf test (15k SAR/AED for KSA/UAE, 80% Senior local for other Gulf)
uae_sal = calculate_country_salary_data("United Arab Emirates", job_count=10, seniority_level="Senior")
check("UAE currency is AED", uae_sal["currency"] == "AED")
check("UAE applied salary is 15,000 AED", uae_sal["applying_used_salary"] == 15000.0)

ksa_sal = calculate_country_salary_data("Saudi Arabia", job_count=10, seniority_level="Senior")
check("Saudi Arabia currency is SAR", ksa_sal["currency"] == "SAR")
check("Saudi Arabia applied salary is 15,000 SAR", ksa_sal["applying_used_salary"] == 15000.0)

qatar_sal = calculate_country_salary_data("Qatar", job_count=10, seniority_level="Senior")
check("Qatar (other Gulf) currency is QAR", qatar_sal["currency"] == "QAR")
check("Qatar (other Gulf) ratio is 80% Senior", qatar_sal["applying_ratio"] == 0.80)

# Remote / Global test (2,000 USD)
rem_sal = calculate_country_salary_data("Remote / Global", job_count=10, seniority_level="Senior")
check("Remote currency is USD", rem_sal["currency"] == "USD")
check("Remote applied salary is 2,000 USD", rem_sal["applying_used_salary"] == 2000.0)

# Other countries (send in USD)
in_sal = calculate_country_salary_data("India", job_count=10, seniority_level="Senior")
check("India (non-Gulf non-Egypt) currency is USD", in_sal["currency"] == "USD")
check("India onsite ratio is 80% Senior", in_sal["applying_ratio"] == 0.80)

# Test calculate_job_target_salary specifically
job_egypt = {"location": "Cairo, Egypt", "title": "Senior Python Dev", "source": "LinkedIn (Job)"}
t_eg = calculate_job_target_salary(job_egypt, seniority_level="Senior")
check("Job in Egypt: currency is EGP", t_eg["currency"] == "EGP")
check("Job in Egypt: 90,000 EGP", t_eg["applied_salary"] == 90000.0)

job_uae_onsite = {"location": "Dubai, UAE", "title": "Onsite Engineer", "source": "LinkedIn (Job)"}
t_uae = calculate_job_target_salary(job_uae_onsite, seniority_level="Senior")
check("Job in UAE: currency is AED", t_uae["currency"] == "AED")
check("Job in UAE: 15,000 AED", t_uae["applied_salary"] == 15000.0)

job_ksa_remote = {"location": "Riyadh, Saudi Arabia", "title": "Remote Python Engineer", "source": "LinkedIn (Job)"}
t_ksa = calculate_job_target_salary(job_ksa_remote, seniority_level="Senior")
check("Job in KSA: currency is SAR", t_ksa["currency"] == "SAR")
check("Job in KSA: 15,000 SAR", t_ksa["applied_salary"] == 15000.0)

job_global_remote = {"location": "LinkedIn Feed / Remote", "title": "[HR Post] Remote Dev", "source": "LinkedIn (Post)"}
t_glob = calculate_job_target_salary(job_global_remote, seniority_level="Senior")
check("Job in Remote/Global: currency is USD", t_glob["currency"] == "USD")
check("Job in Remote/Global: 2,000 USD", t_glob["applied_salary"] == 2000.0)

job_india_onsite_post = {
    "location": "LinkedIn Feed / Remote",
    "title": "[HR Post] WE'RE HIRING",
    "company": "SENIOR BACKEND ENGINEER Location: Whitefield, Bangalore Work Mode: Work from Office (On-site)",
    "source": "LinkedIn (Post)",
}
t_in_onsite = calculate_job_target_salary(job_india_onsite_post, seniority_level="Senior")
check("India Onsite LinkedIn Post is not treated as Remote", t_in_onsite["is_remote"] is False)
check("India Onsite LinkedIn Post uses 80% India USD rate (not 5000 Remote)", t_in_onsite["applying_ratio"] == 0.80 and t_in_onsite["applied_salary"] < 3000, f"(Got: {t_in_onsite['applied_salary']} {t_in_onsite['currency']})")

# 3. Test LangGraph Country Salary Node with Discovered Jobs
mock_jobs = [
    {"location": "Cairo, Egypt", "source": "LinkedIn (Job)", "title": "Full Stack Dev"},
    {"location": "Alexandria, Egypt", "source": "LinkedIn (Job)", "title": "Backend Dev"},
    {"location": "Dubai, UAE", "source": "LinkedIn (Job)", "title": "Python Dev"},
    {"location": "Riyadh, Saudi Arabia", "source": "LinkedIn (Job)", "title": "Senior Engineer"},
    {"location": "Remote", "source": "LinkedIn (Post)", "title": "Remote Python Engineer"},
]

test_json_out = "data/test_country_salaries.json"
mock_state = {
    "candidate_name": "Test Candidate",
    "seniority_level": "Mid",
    "target_roles": ["Full Stack Developer", "Backend Engineer"],
    "estimated_years_of_experience": 3.5,
    "discovered_jobs": mock_jobs,
    "country_salaries_path": test_json_out,
}

node_result = country_salary_node(mock_state)
check("Node execution returns country_salaries", "country_salaries" in node_result)
check(
    "Node execution returns country_salaries_path",
    Path(node_result.get("country_salaries_path", "")).resolve() == Path(test_json_out).resolve(),
    f"(Got: {node_result.get('country_salaries_path')}, Expected: {test_json_out})"
)

# Check JSON file content on disk
out_path = Path(test_json_out)
check("Output JSON file exists on disk", out_path.exists())

if out_path.exists():
    with open(out_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    check("JSON contains metadata", "metadata" in data)
    check("JSON contains countries list", "countries" in data and len(data["countries"]) > 0)
    check("JSON contains by_country lookup", "by_country" in data)
    check("JSON contains applying_salary_rules", "applying_salary_rules" in data.get("metadata", {}))

    # Clean up test file
    out_path.unlink()

# 4. Test LangGraph Graph Compilation
graph = build_job_pipeline_graph()
check("Pipeline StateGraph compiles with analyze_country_salaries node", "analyze_country_salaries" in graph.nodes)

if all_passed:
    print("\nALL COUNTRY SALARY & 80% APPLYING TESTS PASSED!")
    sys.exit(0)
else:
    print("\nSOME TESTS FAILED!")
    sys.exit(1)
