import re
from typing import Any, Optional

# Mapping of country names to location/text keywords across multiple languages
COUNTRY_RULES: list[tuple[str, list[str]]] = [
    # MENA & Arab World
    (
        "Egypt",
        [
            "egypt", "cairo", "giza", "alexandria", "mansoura", "tanta", "assuit", "ismailia",
            "مصر", "القاهرة", "الجيزة", "الإسكندرية", "طنطا", "المنصورة", "أسيوط", "wuzzuf", "forasna",
        ],
    ),
    (
        "Saudi Arabia",
        [
            "saudi arabia", "saudi", "ksa", "k.s.a", "riyadh", "jeddah", "dammam", "khobar", "dhahran",
            "السعودية", "المملكة العربية السعودية", "الرياض", "جدة", "الدمام", "الخبر", "الظهران",
        ],
    ),
    (
        "United Arab Emirates",
        [
            "united arab emirates", "uae", "u.a.e", "dubai", "abu dhabi", "sharjah", "ajman", "ras al khaimah",
            "الإمارات", "دبي", "أبوظبي", "الشارقة", "عجمان", "gulftalent",
        ],
    ),
    ("Qatar", ["qatar", "doha", "قطر", "الدوحة"]),
    ("Kuwait", ["kuwait", "al kuwait", "الكويت"]),
    ("Jordan", ["jordan", "amman", "zarqa", "الأردن", "عمان", "الزرقاء", "akhtaboot"]),
    ("Morocco", ["morocco", "maroc", "casablanca", "rabat", "tanger", "marrakech", "fès", "المغرب", "الدار البيضاء", "الرباط", "rekrute"]),
    ("Algeria", ["algeria", "algérie", "alger", "blida", "oran", "constantine", "الجزائر", "وهران", "قسنطينة", "emploitic"]),
    ("Tunisia", ["tunisia", "tunisie", "tunis", "sfax", "تونس", "صفاقس"]),
    ("Lebanon", ["lebanon", "beirut", "لبنان", "بيروت"]),
    ("Oman", ["oman", "muscat", "عمان", "مسقط"]),
    ("Bahrain", ["bahrain", "manama", "البحرين", "المنامة"]),
    ("Iraq", ["iraq", "baghdad", "erbil", "العراق", "بغداد", "أربيل"]),

    # South Asia
    (
        "India",
        [
            "india", "bengaluru", "bangalore", "chennai", "mumbai", "delhi", "new delhi", "hyderabad",
            "pune", "gurgaon", "gurugram", "noida", "kolkata", "ahmedabad", "naukri", "internshala",
        ],
    ),
    ("Pakistan", ["pakistan", "lahore", "karachi", "islamabad", "rawalpindi", "peshawar", "rozee"]),
    ("Bangladesh", ["bangladesh", "dhaka", "chittagong", "chattogram", "sylhet", "bdjobs"]),

    # Southeast Asia
    ("Singapore", ["singapore", "mycareersfuture"]),
    ("Vietnam", ["vietnam", "việt nam", "hanoi", "hà nội", "ho chi minh", "hồ chí minh", "da nang", "đà nẵng", "vietnamworks"]),
    ("Malaysia", ["malaysia", "kuala lumpur", "penang", "johor"]),
    ("Philippines", ["philippines", "manila", "cebu", "makati", "quezon", "kalibrr"]),
    ("Thailand", ["thailand", "bangkok", "chiang mai", "jobthai"]),
    ("Indonesia", ["indonesia", "jakarta", "bandung", "surabaya", "bali"]),

    # East Asia
    ("South Korea", ["south korea", "korea", "seoul", "busan", "incheon", "saramin", "jobkorea"]),
    ("Japan", ["japan", "tokyo", "osaka", "kyoto", "nagoya", "yokohama", "doda", "mynavi"]),
    ("China", ["china", "beijing", "shanghai", "shenzhen", "guangzhou", "hangzhou", "zhaopin", "51job", "boss zhipin"]),
    ("Taiwan", ["taiwan", "taipei", "hsinchu", "104 job bank"]),

    # North America, Europe & Oceania
    ("United States", ["united states", "usa", "u.s.a", "u.s.", "california", "texas", "new york", "san francisco", "austin", "seattle", "chicago", "boston"]),
    ("Canada", ["canada", "toronto", "vancouver", "montreal", "ottawa", "ontario", "alberta", "british columbia"]),
    ("United Kingdom", ["united kingdom", "uk", "u.k.", "london", "manchester", "birmingham", "edinburgh", "glasgow", "england", "scotland"]),
    ("Germany", ["germany", "deutschland", "berlin", "munich", "frankfurt", "hamburg", "cologne", "stuttgart"]),
    ("Netherlands", ["netherlands", "amsterdam", "rotterdam", "utrecht", "the hague"]),
    ("France", ["france", "paris", "lyon", "marseille", "toulouse"]),
    ("Australia", ["australia", "sydney", "melbourne", "brisbane", "perth"]),

    # Remote fallback
    ("Remote / Global", ["remote", "worldwide", "anywhere", "global", "telecommute", "work from home"]),
]

# Source-specific default country when location is uninformative
SOURCE_COUNTRY_MAP: dict[str, str] = {
    "wuzzuf": "Egypt",
    "forasna": "Egypt",
    "rekrute": "Morocco",
    "emploitic": "Algeria",
    "bdjobs": "Bangladesh",
    "internshala": "India",
    "naukri": "India",
    "rozee": "Pakistan",
    "vietnamworks": "Vietnam",
    "mycareersfuture": "Singapore",
    "saramin": "South Korea",
    "jobkorea": "South Korea",
    "doda": "Japan",
    "mynavi": "Japan",
    "zhaopin": "China",
    "51job": "China",
    "boss zhipin": "China",
    "akhtaboot": "Jordan",
    "jobthai": "Thailand",
}

# Country market compensation benchmarks (Tech / Software Development)
# mid_base: typical monthly or annual base salary in local currency for a Mid-level Software Developer
# period: 'monthly' (standard in MENA, APAC, Continental Europe) or 'annual' (US, UK, India CTC, Korea, Japan)
COUNTRY_MARKET_BENCHMARKS: dict[str, dict[str, Any]] = {
    "Egypt": {
        "currency": "EGP",
        "period": "monthly",
        "mid_base": 85000,
        "usd_rate": 0.020,
    },
    "United Arab Emirates": {
        "currency": "AED",
        "period": "monthly",
        "mid_base": 20000,
        "usd_rate": 0.27,
    },
    "Saudi Arabia": {
        "currency": "SAR",
        "period": "monthly",
        "mid_base": 18000,
        "usd_rate": 0.27,
    },
    "Qatar": {
        "currency": "QAR",
        "period": "monthly",
        "mid_base": 19000,
        "usd_rate": 0.27,
    },
    "Kuwait": {
        "currency": "KWD",
        "period": "monthly",
        "mid_base": 1400,
        "usd_rate": 3.25,
    },
    "Jordan": {
        "currency": "JOD",
        "period": "monthly",
        "mid_base": 1500,
        "usd_rate": 1.41,
    },
    "Morocco": {
        "currency": "MAD",
        "period": "monthly",
        "mid_base": 20000,
        "usd_rate": 0.10,
    },
    "Algeria": {
        "currency": "DZD",
        "period": "monthly",
        "mid_base": 130000,
        "usd_rate": 0.0075,
    },
    "Tunisia": {
        "currency": "TND",
        "period": "monthly",
        "mid_base": 3500,
        "usd_rate": 0.32,
    },
    "Lebanon": {
        "currency": "USD",
        "period": "monthly",
        "mid_base": 2500,
        "usd_rate": 1.0,
    },
    "Oman": {
        "currency": "OMR",
        "period": "monthly",
        "mid_base": 1400,
        "usd_rate": 2.60,
    },
    "Bahrain": {
        "currency": "BHD",
        "period": "monthly",
        "mid_base": 1300,
        "usd_rate": 2.65,
    },
    "Iraq": {
        "currency": "USD",
        "period": "monthly",
        "mid_base": 2200,
        "usd_rate": 1.0,
    },
    "India": {
        "currency": "INR",
        "period": "annual",
        "mid_base": 1400000,
        "usd_rate": 0.012,
    },
    "Pakistan": {
        "currency": "PKR",
        "period": "monthly",
        "mid_base": 220000,
        "usd_rate": 0.0036,
    },
    "Bangladesh": {
        "currency": "BDT",
        "period": "monthly",
        "mid_base": 85000,
        "usd_rate": 0.0083,
    },
    "Singapore": {
        "currency": "SGD",
        "period": "monthly",
        "mid_base": 8500,
        "usd_rate": 0.75,
    },
    "Vietnam": {
        "currency": "VND",
        "period": "monthly",
        "mid_base": 42000000,
        "usd_rate": 0.000039,
    },
    "Malaysia": {
        "currency": "MYR",
        "period": "monthly",
        "mid_base": 7500,
        "usd_rate": 0.22,
    },
    "Philippines": {
        "currency": "PHP",
        "period": "monthly",
        "mid_base": 75000,
        "usd_rate": 0.017,
    },
    "Thailand": {
        "currency": "THB",
        "period": "monthly",
        "mid_base": 75000,
        "usd_rate": 0.029,
    },
    "Indonesia": {
        "currency": "IDR",
        "period": "monthly",
        "mid_base": 18000000,
        "usd_rate": 0.000063,
    },
    "South Korea": {
        "currency": "KRW",
        "period": "annual",
        "mid_base": 65000000,
        "usd_rate": 0.00072,
    },
    "Japan": {
        "currency": "JPY",
        "period": "annual",
        "mid_base": 7500000,
        "usd_rate": 0.0065,
    },
    "China": {
        "currency": "CNY",
        "period": "monthly",
        "mid_base": 24000,
        "usd_rate": 0.14,
    },
    "Taiwan": {
        "currency": "TWD",
        "period": "monthly",
        "mid_base": 85000,
        "usd_rate": 0.031,
    },
    "United States": {
        "currency": "USD",
        "period": "annual",
        "mid_base": 125000,
        "usd_rate": 1.0,
    },
    "Canada": {
        "currency": "CAD",
        "period": "annual",
        "mid_base": 105000,
        "usd_rate": 0.71,
    },
    "United Kingdom": {
        "currency": "GBP",
        "period": "annual",
        "mid_base": 60000,
        "usd_rate": 1.28,
    },
    "Germany": {
        "currency": "EUR",
        "period": "annual",
        "mid_base": 75000,
        "usd_rate": 1.06,
    },
    "Netherlands": {
        "currency": "EUR",
        "period": "annual",
        "mid_base": 78000,
        "usd_rate": 1.06,
    },
    "France": {
        "currency": "EUR",
        "period": "annual",
        "mid_base": 65000,
        "usd_rate": 1.06,
    },
    "Australia": {
        "currency": "AUD",
        "period": "annual",
        "mid_base": 120000,
        "usd_rate": 0.65,
    },
    "Remote / Global": {
        "currency": "USD",
        "period": "monthly",
        "mid_base": 5500,
        "usd_rate": 1.0,
    },
}

# Multiplier based on seniority level
SENIORITY_MULTIPLIERS: dict[str, float] = {
    "entry": 0.60,
    "junior": 0.70,
    "mid": 1.00,
    "senior": 1.55,
    "lead": 2.10,
    "principal": 2.60,
    "staff": 2.40,
    "architect": 2.50,
}

# Gulf / GCC Countries and their official local currencies
GULF_COUNTRIES: dict[str, str] = {
    "United Arab Emirates": "AED",
    "Saudi Arabia": "SAR",
    "Qatar": "QAR",
    "Kuwait": "KWD",
    "Oman": "OMR",
    "Bahrain": "BHD",
}


def is_job_remote(job: dict[str, Any]) -> bool:
    """Determines whether a job posting allows or specifies remote work."""
    loc = (job.get("location") or "").lower()
    title = (job.get("title") or "").lower()
    desc = (job.get("description_snippet") or "").lower()
    combined = f"{loc} {title} {desc}"

    if any(k in combined for k in [
        "remote", "work from home", "wfh", "telecommute", "worldwide",
        "anywhere", "virtual", "عن بعد", "العمل عن بعد"
    ]):
        return True
    if "linkedin feed" in loc:
        return True
    return False


def resolve_job_country(job: dict[str, Any]) -> str:
    """Determines the country of a job posting based on its location, source, title, and description."""
    loc = (job.get("location") or "").lower()
    title = (job.get("title") or "").lower()
    desc = (job.get("description_snippet") or "").lower()
    source = (job.get("source") or "").lower()

    # 1. Location text match (highest precision)
    for country, keywords in COUNTRY_RULES:
        if country == "Remote / Global":
            continue
        for kw in keywords:
            if kw in loc:
                return country

    # 2. Source-specific platform default
    for s_kw, country in SOURCE_COUNTRY_MAP.items():
        if s_kw in source:
            return country

    # 3. Check combined title + description text
    combined = f"{title} {desc}"
    for country, keywords in COUNTRY_RULES:
        if country == "Remote / Global":
            continue
        for kw in keywords:
            if kw in combined:
                return country

    # 4. Check for remote or global keywords
    if any(k in loc or k in combined for k in ["remote", "worldwide", "anywhere", "global", "linkedin feed"]):
        return "Remote / Global"

    return "Remote / Global"


def get_seniority_multiplier(seniority_level: Optional[str]) -> float:
    """Returns salary multiplier based on candidate seniority level."""
    if not seniority_level:
        return 1.00
    cleaned = seniority_level.strip().lower()
    for key, mult in SENIORITY_MULTIPLIERS.items():
        if key in cleaned:
            return mult
    return 1.00


def format_currency_amount(amount: float, currency: str, period: str) -> str:
    """Formats salary amount with thousands separators, currency symbol/code, and period."""
    period_label = "month" if period == "monthly" else "year"
    if amount >= 1000:
        return f"{amount:,.0f} {currency} / {period_label}"
    return f"{amount:,.2f} {currency} / {period_label}"


def _round_salary(amount: float) -> float:
    """Rounds salary amounts to clean, professional increments."""
    if amount > 50000:
        return float(round(amount, -3))
    elif amount > 5000:
        return float(round(amount, -2))
    elif amount > 500:
        return float(round(amount, -1))
    return float(round(amount, 2))


def calculate_job_target_salary(
    job: dict[str, Any],
    seniority_level: Optional[str] = "Senior",
    estimated_experience: Optional[float] = None,
) -> dict[str, Any]:
    """Calculates the target application salary and currency for a specific job posting.

    Core Business Rules:
    1. Egypt:
       - Currency: EGP (local currency)
       - Applying Rate: 100% of Average Expected Salary (no discount)
    2. Gulf / GCC (UAE, Saudi Arabia, Qatar, Kuwait, Oman, Bahrain):
       - If Remote: Currency: USD at 60%
       - If Onsite / Hybrid: Currency: Local Gulf Currency (AED, SAR, etc.) at 80%
    3. All Other Countries (or Remote / Global):
       - Currency: USD (Dollar)
       - If Remote: Applying Rate at 60%
       - If Onsite / Hybrid: Applying Rate at 80%
    """
    country = resolve_job_country(job)
    is_remote = is_job_remote(job) or country == "Remote / Global"
    multiplier = get_seniority_multiplier(seniority_level)

    if estimated_experience is not None and estimated_experience > 0:
        if estimated_experience < 2:
            multiplier = min(multiplier, 0.75)
        elif estimated_experience > 7:
            multiplier = max(multiplier, 1.6)

    # 1. Egypt Rule: 100% in EGP
    if country == "Egypt":
        bench = COUNTRY_MARKET_BENCHMARKS["Egypt"]
        currency = "EGP"
        period = "monthly"
        avg_expected = _round_salary(bench["mid_base"] * multiplier)
        ratio = 1.00  # Egypt send 100%
        applied_salary = _round_salary(avg_expected * ratio)

    # 2. Gulf Rule: Local currency at 80% if onsite, or USD at 60% if remote
    elif country in GULF_COUNTRIES:
        if is_remote:
            currency = "USD"
            period = "monthly"
            bench = COUNTRY_MARKET_BENCHMARKS["Remote / Global"]
            avg_expected = _round_salary(bench["mid_base"] * multiplier)
            ratio = 0.60  # Remote send 60%
            applied_salary = _round_salary(avg_expected * ratio)
        else:
            currency = GULF_COUNTRIES[country]
            period = "monthly"
            bench = COUNTRY_MARKET_BENCHMARKS[country]
            avg_expected = _round_salary(bench["mid_base"] * multiplier)
            ratio = 0.80  # Gulf local onsite send 80%
            applied_salary = _round_salary(avg_expected * ratio)

    # 3. All Other Countries (and Remote / Global): Send in Dollar (USD)
    else:
        currency = "USD"
        period = "monthly"
        remote_bench = COUNTRY_MARKET_BENCHMARKS["Remote / Global"]

        if is_remote or country == "Remote / Global":
            avg_expected = _round_salary(remote_bench["mid_base"] * multiplier)
            ratio = 0.60  # Remote send 60%
            applied_salary = _round_salary(avg_expected * ratio)
        else:
            bench = COUNTRY_MARKET_BENCHMARKS.get(country, remote_bench)
            monthly_base_usd = (bench["mid_base"] if bench["period"] == "monthly" else bench["mid_base"] / 12.0) * bench["usd_rate"]
            avg_expected = _round_salary(monthly_base_usd * multiplier)
            ratio = 0.80  # Non-remote send 80% in USD
            applied_salary = _round_salary(avg_expected * ratio)

    avg_formatted = format_currency_amount(avg_expected, currency, period)
    app_formatted = format_currency_amount(applied_salary, currency, period)

    return {
        "country": country,
        "currency": currency,
        "period": period,
        "is_remote": is_remote,
        "applying_ratio": ratio,
        "average_expected_salary": avg_expected,
        "applied_salary": applied_salary,
        "average_expected_salary_formatted": avg_formatted,
        "applied_salary_formatted": app_formatted,
    }


def calculate_country_salary_data(
    country: str,
    job_count: int,
    seniority_level: Optional[str] = None,
    target_role: Optional[str] = None,
    estimated_experience: Optional[float] = None,
) -> dict[str, Any]:
    """Calculates country benchmark salary:

    - Egypt: 100% in EGP
    - Gulf: 80% in local currency (plus 60% remote USD rate)
    - All others & Remote: in USD (80% onsite, 60% remote)
    """
    bench = COUNTRY_MARKET_BENCHMARKS.get(country, COUNTRY_MARKET_BENCHMARKS["Remote / Global"])
    multiplier = get_seniority_multiplier(seniority_level)

    if estimated_experience is not None and estimated_experience > 0:
        if estimated_experience < 2:
            multiplier = min(multiplier, 0.75)
        elif estimated_experience > 7:
            multiplier = max(multiplier, 1.6)

    # 1. Egypt
    if country == "Egypt":
        currency = "EGP"
        period = "monthly"
        avg_expected = _round_salary(bench["mid_base"] * multiplier)
        ratio = 1.00  # Egypt send 100%
        applied_salary = _round_salary(avg_expected * ratio)
        remote_applied = applied_salary
        remote_applied_fmt = format_currency_amount(remote_applied, currency, period)

    # 2. Gulf Countries
    elif country in GULF_COUNTRIES:
        currency = GULF_COUNTRIES[country]
        period = "monthly"
        avg_expected = _round_salary(bench["mid_base"] * multiplier)
        ratio = 0.80  # Local onsite 80%
        applied_salary = _round_salary(avg_expected * ratio)

        remote_avg_usd = _round_salary(COUNTRY_MARKET_BENCHMARKS["Remote / Global"]["mid_base"] * multiplier)
        remote_applied = _round_salary(remote_avg_usd * 0.60)
        remote_applied_fmt = f"{remote_applied:,.0f} USD / month (60% Remote)"

    # 3. Remote / Global
    elif country == "Remote / Global":
        currency = "USD"
        period = "monthly"
        avg_expected = _round_salary(bench["mid_base"] * multiplier)
        ratio = 0.60  # Remote send 60%
        applied_salary = _round_salary(avg_expected * ratio)
        remote_applied = applied_salary
        remote_applied_fmt = format_currency_amount(remote_applied, currency, period)

    # 4. All Other Countries (Outside Egypt & Gulf): Send in Dollar (USD)
    else:
        currency = "USD"
        period = "monthly"
        monthly_base_usd = (bench["mid_base"] if bench["period"] == "monthly" else bench["mid_base"] / 12.0) * bench["usd_rate"]
        avg_expected = _round_salary(monthly_base_usd * multiplier)
        ratio = 0.80  # Non-remote send 80% in USD
        applied_salary = _round_salary(avg_expected * ratio)

        remote_avg_usd = _round_salary(COUNTRY_MARKET_BENCHMARKS["Remote / Global"]["mid_base"] * multiplier)
        remote_applied = _round_salary(remote_avg_usd * 0.60)
        remote_applied_fmt = f"{remote_applied:,.0f} USD / month (60% Remote)"

    avg_formatted = format_currency_amount(avg_expected, currency, period)
    app_formatted = format_currency_amount(applied_salary, currency, period)

    monthly_amount = avg_expected if currency == "USD" else (
        (avg_expected * bench["usd_rate"]) if period == "monthly" else (avg_expected / 12.0 * bench["usd_rate"])
    )
    usd_equivalent_monthly = round(monthly_amount, 2)

    return {
        "country": country,
        "currency": currency,
        "period": period,
        "job_count": job_count,
        "average_expected_salary": avg_expected,
        "applying_used_salary": applied_salary,
        "applying_ratio": ratio,
        "average_expected_salary_formatted": avg_formatted,
        "applying_used_salary_formatted": app_formatted,
        "remote_applying_used_salary": remote_applied,
        "remote_applying_used_salary_formatted": remote_applied_fmt,
        "usd_equivalent_monthly": usd_equivalent_monthly,
        "seniority_level": seniority_level or "Mid",
        "target_role": target_role or "Software Engineer",
    }
