import json
import logging
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional
from bs4 import BeautifulSoup
from curl_cffi import requests
import httpx

from config.settings import get_settings
from core.models.job import ScrapedJob
from core.utils.date_parser import is_posted_within_last_month
from scrapers.base_scraper import BaseScraper

logger = logging.getLogger(__name__)


class LinkedInJobsScraper(BaseScraper):
    """Scrapes live formal job postings from LinkedIn without requiring login.

    Uses public web search endpoints with Chrome TLS impersonation and strict
    freshness filtering (<= 30 days) across paginated results.
    """

    BASE_URL = "https://www.linkedin.com/jobs/search"
    SOURCE_NAME = "LinkedIn (Job)"

    DEFAULT_LOCATIONS = [
        "Worldwide",
        "Egypt",
        "United Arab Emirates",
        "Saudi Arabia",
    ]

    def __init__(self, request_delay: float = 1.5):
        self.request_delay = request_delay
        self.seen_job_ids: set[str] = set()

    @staticmethod
    def _has_valid_auth_state(auth_state_path: Path) -> bool:
        """Returns True only if linkedin_auth.json exists and contains valid non-empty JSON."""
        if not auth_state_path.exists() or auth_state_path.stat().st_size <= 10:
            return False
        try:
            data = json.loads(auth_state_path.read_text(encoding="utf-8"))
            return isinstance(data, dict) and bool(data.get("cookies") or data.get("origins"))
        except Exception:
            return False

    def build_search_params(
        self,
        keyword: str,
        location: str,
        time_filter: str = "r2592000",
        page: int = 0,
        remote_only: bool = False,
        easy_apply_only: bool = True,
    ) -> dict[str, str]:
        """Builds LinkedIn Jobs search query parameters."""
        params = {
            "keywords": keyword.strip(),
            "location": location.strip(),
            "f_TPR": time_filter,
            "position": "1",
            "pageNum": str(page),
            "start": str(page * 25),
        }
        if remote_only or "remote" in keyword.lower():
            params["f_WT"] = "2"  # 2 = Remote on LinkedIn
        if easy_apply_only:
            params["f_AL"] = "true"  # Easy Apply filter on LinkedIn
        return params

    def scrape_keywords(
        self,
        keywords: list[str],
        locations: Optional[list[str]] = None,
        max_days: int = 30,
        max_jobs: Optional[int] = None,
        max_pages_per_query: int = 10,
        remote_only: bool = False,
        easy_apply_only: bool = True,
    ) -> list[ScrapedJob]:
        """Queries LinkedIn job search for given keywords across specified locations.

        Paginates through search results collecting ALL jobs within max_days
        (default 30 days). Stops when jobs exceed the date window or results end.
        """
        jobs: list[ScrapedJob] = []
        target_locations = locations or self.DEFAULT_LOCATIONS

        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.google.com/",
            "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "cross-site",
            "Upgrade-Insecure-Requests": "1",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        }

        # LinkedIn time filter mapping in seconds:
        # 1 day = 86400, 7 days = 604800, 30 days = 2592000
        time_filter = "r2592000"
        if max_days <= 1:
            time_filter = "r86400"
        elif max_days <= 7:
            time_filter = "r604800"

        # Use authenticated Playwright browser search when session exists (avoids 429 rate limits)
        settings = get_settings()
        auth_state_path = settings.base_dir / "data" / "linkedin_auth.json"
        profile_dir = settings.base_dir / "data" / "linkedin_browser_profile"
        if self._has_valid_auth_state(auth_state_path) or profile_dir.exists():
            logger.info("LinkedIn Playwright session detected. Scraping Easy Apply Jobs directly via browser...")
            try:
                pw_jobs = self._scrape_jobs_playwright(
                    keywords=keywords,
                    locations=target_locations,
                    time_filter=time_filter,
                    max_jobs=max_jobs,
                    remote_only=remote_only,
                    easy_apply_only=easy_apply_only,
                )
                if pw_jobs:
                    return pw_jobs
            except Exception as e:
                logger.warning(f"Playwright LinkedIn Jobs search failed ({e}). Falling back to HTTP search.")

        for kw in keywords:
            if max_jobs is not None and len(jobs) >= max_jobs:
                break

            for loc in target_locations:
                if max_jobs is not None and len(jobs) >= max_jobs:
                    break

                logger.info(f"Scraping LinkedIn Jobs for '{kw}' in '{loc}' (posted within <= {max_days} days)...")

                for page in range(max_pages_per_query):
                    if max_jobs is not None and len(jobs) >= max_jobs:
                        break

                    params = self.build_search_params(
                        keyword=kw,
                        location=loc,
                        time_filter=time_filter,
                        page=page,
                        remote_only=remote_only,
                        easy_apply_only=easy_apply_only,
                    )

                    query_string = urllib.parse.urlencode(params)
                    search_url = f"{self.BASE_URL}?{query_string}"
                    logger.debug(f"Fetching LinkedIn Jobs URL (page {page}): {search_url}")

                    try:
                        try:
                            resp = requests.get(search_url, impersonate="chrome", headers=headers, timeout=15)
                        except Exception as curl_err:
                            err_str = str(curl_err)
                            if "curl: (6)" in err_str or "curl: (28)" in err_str or "Could not resolve host" in err_str:
                                logger.warning(f"curl_cffi DNS/timeout error ({curl_err}); falling back to httpx...")
                                time.sleep(1.5)
                                resp = httpx.get(search_url, headers=headers, timeout=15, follow_redirects=True)
                            else:
                                raise
                        if resp.status_code in (429, 999):
                            logger.warning(f"LinkedIn Jobs returned status {resp.status_code}. Backing off 4s and retrying...")
                            time.sleep(4.0)
                            resp = requests.get(search_url, impersonate="chrome", headers=headers, timeout=15)

                        if resp.status_code != 200:
                            logger.warning(f"LinkedIn Jobs returned status {resp.status_code} for {search_url}")
                            break

                        soup = BeautifulSoup(resp.text, "html.parser")
                        cards = soup.find_all("div", class_=lambda cl: cl and "base-card" in cl) or soup.find_all("li")

                        if not cards:
                            logger.debug(f"No cards returned on page {page} for '{kw}' in '{loc}'. Stopping pagination.")
                            break

                        new_fresh_jobs_in_page = 0
                        stale_jobs_in_page = 0

                        for c in cards:
                            link_el = (
                                c.find("a", class_=lambda cl: cl and "base-card__full-link" in cl)
                                or c.find("a", href=lambda h: h and "/jobs/view/" in h)
                            )
                            if not link_el or not link_el.get("href"):
                                continue

                            raw_href = link_el["href"]
                            clean_url = raw_href.split("?")[0]

                            # Extract unique LinkedIn job ID and canonicalize URL
                            id_match = re.search(r"-(\d+)(?:/|$)", clean_url) or re.search(r"/view/(\d+)", clean_url)
                            raw_id = id_match.group(1) if id_match else str(hash(clean_url))
                            if id_match:
                                clean_url = f"https://www.linkedin.com/jobs/view/{raw_id}/"
                            full_id = f"linkedin_job_{raw_id}"

                            if full_id in self.seen_job_ids:
                                continue
                            self.seen_job_ids.add(full_id)

                            title_el = (
                                c.find("h3", class_=lambda cl: cl and "base-search-card__title" in cl)
                                or c.find("h3")
                            )
                            title = title_el.get_text(strip=True) if title_el else ""
                            if not title or len(title) < 3:
                                continue

                            comp_el = (
                                c.find("h4", class_=lambda cl: cl and "base-search-card__subtitle" in cl)
                                or c.find("h4")
                                or c.find("a", class_=lambda cl: cl and "hidden-nested-link" in cl)
                            )
                            company = comp_el.get_text(strip=True) if comp_el else "LinkedIn Employer"

                            loc_el = (
                                c.find("span", class_=lambda cl: cl and "job-search-card__location" in cl)
                                or c.find("span", class_=lambda cl: cl and "location" in cl)
                            )
                            job_location = loc_el.get_text(strip=True) if loc_el else loc

                            date_el = c.find("time")
                            date_str = date_el.get_text(strip=True) if date_el else "Recent"

                            # Strict Date Limitation check: must be <= max_days
                            if not is_posted_within_last_month(date_str, max_days=max_days):
                                stale_jobs_in_page += 1
                                logger.debug(f"Filtered out LinkedIn job '{title}' - older than {max_days} days ({date_str})")
                                continue

                            card_text = c.get_text(separator=" | ", strip=True)

                            job = ScrapedJob(
                                id=full_id,
                                title=title,
                                company=company,
                                location=job_location,
                                date_posted=date_str,
                                description_snippet=card_text[:350],
                                url=clean_url,
                                source="LinkedIn (Job)",
                                matched_keyword=kw,
                            )
                            jobs.append(job)
                            new_fresh_jobs_in_page += 1

                            if max_jobs is not None and len(jobs) >= max_jobs:
                                break

                        logger.info(
                            f"  Page {page}: +{new_fresh_jobs_in_page} fresh jobs <= {max_days}d "
                            f"(total collected: {len(jobs)})"
                        )

                        # Termination condition by DATE or exhaustion:
                        # If no fresh jobs were found on this page, or all were stale / duplicates, stop pagination
                        if new_fresh_jobs_in_page == 0:
                            logger.debug("No new fresh jobs found on this page. Stopping pagination for this query.")
                            break

                        time.sleep(self.request_delay)

                    except Exception as e:
                        logger.error(f"Error scraping LinkedIn Jobs ({search_url}): {e}")
                        break

        return jobs

    def _scrape_jobs_playwright(
        self,
        keywords: list[str],
        locations: list[str],
        time_filter: str = "r2592000",
        max_jobs: Optional[int] = None,
        remote_only: bool = False,
        easy_apply_only: bool = True,
        scroll_pages: int = 4,
    ) -> list[ScrapedJob]:
        """Scrapes LinkedIn Jobs using the authenticated Playwright session to avoid 429 rate limits."""
        from playwright.sync_api import sync_playwright

        settings = get_settings()
        auth_state_path = settings.base_dir / "data" / "linkedin_auth.json"
        profile_dir = settings.base_dir / "data" / "linkedin_browser_profile"
        jobs: list[ScrapedJob] = []

        with sync_playwright() as p:
            browser = None
            if self._has_valid_auth_state(auth_state_path):
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    storage_state=str(auth_state_path),
                    viewport={"width": 1280, "height": 900},
                )
            else:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    headless=True,
                    viewport={"width": 1280, "height": 900},
                )

            try:
                page = context.pages[0] if context.pages else context.new_page()

                for kw in keywords:
                    if max_jobs is not None and len(jobs) >= max_jobs:
                        break

                    for loc in locations:
                        if max_jobs is not None and len(jobs) >= max_jobs:
                            break

                        params = self.build_search_params(
                            keyword=kw,
                            location=loc,
                            time_filter=time_filter,
                            page=0,
                            remote_only=remote_only,
                            easy_apply_only=easy_apply_only,
                        )
                        search_url = f"{self.BASE_URL}/?{urllib.parse.urlencode(params)}"
                        logger.info(f"Playwright scraping LinkedIn Easy Apply Jobs for '{kw}' in '{loc}'...")
                        page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
                        time.sleep(2.5)

                        if "/login" in page.url.lower() or "/checkpoint" in page.url.lower():
                            logger.warning("LinkedIn Playwright session expired. Re-run: python login_linkedin.py")
                            return jobs

                        # Scroll the jobs list pane and window to load more cards
                        for _ in range(scroll_pages):
                            page.evaluate("""() => {
                                const listPane = document.querySelector('.jobs-search-results-list, .scaffold-layout__list');
                                if (listPane) listPane.scrollTop = listPane.scrollHeight;
                                window.scrollTo(0, document.body.scrollHeight);
                            }""")
                            time.sleep(1.3)

                        extracted = page.evaluate("""() => {
                            const results = [];
                            const seen = new Set();
                            const cards = document.querySelectorAll(
                                'li[data-occludable-job-id], div.job-card-container, div[data-job-id], '
                                + '[role="listitem"], [data-chameleon-result-urn], [data-entity-urn*="jobPosting"]'
                            );
                            cards.forEach(card => {
                                const jobId = card.getAttribute('data-occludable-job-id')
                                    || card.getAttribute('data-job-id')
                                    || card.getAttribute('data-chameleon-result-urn')
                                    || card.getAttribute('data-entity-urn')
                                    || '';
                                const linkEl = card.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="]');
                                const href = linkEl ? linkEl.getAttribute('href') : '';
                                const idMatch = (jobId || href).match(/(\\d{6,})/);
                                const rawId = idMatch ? idMatch[1] : '';
                                if (!rawId || seen.has(rawId)) return;

                                const titleEl = card.querySelector('a.job-card-container__link, a[href*="/jobs/view/"] strong, a[href*="/jobs/view/"], strong');
                                const title = titleEl ? titleEl.innerText.split('\\n')[0].trim() : '';
                                if (!title) return;
                                seen.add(rawId);

                                const compEl = card.querySelector('.artdeco-entity-lockup__subtitle, .job-card-container__primary-description, .job-card-container__company-name');
                                const company = compEl ? compEl.innerText.split('\\n')[0].trim() : 'LinkedIn Employer';

                                const locEl = card.querySelector('.artdeco-entity-lockup__caption, .job-card-container__metadata-wrapper li');
                                const jobLoc = locEl ? locEl.innerText.split('\\n')[0].trim() : '';

                                results.push({
                                    rawId,
                                    title,
                                    company,
                                    location: jobLoc,
                                    snippet: (card.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 350)
                                });
                            });
                            return results;
                        }""")

                        for item in extracted:
                            if max_jobs is not None and len(jobs) >= max_jobs:
                                break
                            raw_id = item["rawId"]
                            full_id = f"linkedin_job_{raw_id}"
                            if full_id in self.seen_job_ids:
                                continue
                            self.seen_job_ids.add(full_id)

                            jobs.append(
                                ScrapedJob(
                                    id=full_id,
                                    title=item["title"],
                                    company=item["company"],
                                    location=item["location"] or loc,
                                    date_posted="Recent",
                                    description_snippet=item["snippet"],
                                    url=f"https://www.linkedin.com/jobs/view/{raw_id}/",
                                    source="LinkedIn (Job)",
                                    matched_keyword=kw,
                                )
                            )

                        time.sleep(self.request_delay)
            finally:
                context.close()
                if browser:
                    browser.close()

        return jobs

    @staticmethod
    def resolve_field_answer(
        label: str,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        options: Optional[list[str]] = None,
    ) -> Optional[str]:
        """Determines the best answer for a LinkedIn Easy Apply form field label using CV profile data."""
        lbl = (label or "").strip().lower()
        profile = candidate_profile or {}
        nuextract = profile.get("nuextract_raw") or {}
        exp_years = profile.get("estimated_years_of_experience")
        exp_str = str(max(1, int(round(float(exp_years))))) if exp_years else "5"

        cv_name = (profile.get("candidate_name") or nuextract.get("name") or "").strip()
        cv_phone = (profile.get("contact_phone") or nuextract.get("phone") or "").strip()
        cv_email = (profile.get("contact_email") or nuextract.get("email") or get_settings().smtp_from_email or "").strip()
        cv_location = (profile.get("location") or "Cairo, Egypt").strip()
        cv_website = (profile.get("website") or nuextract.get("website") or "").strip()

        if options:
            placeholder_tokens = (
                "select an option", "please select", "-- select", "choose an option",
                "حدد خيار", "اختر", "seleccione", "selecciona", "sélectionner", "choisir", "bitte wählen",
            )
            valid_opts = [
                o for o in options
                if o.strip()
                and not any(ph in o.strip().lower() for ph in placeholder_tokens)
                and o.strip().lower() not in ("select", "choose")
            ]
            opt_lower = {o.strip().lower(): o for o in valid_opts}

            if any(k in lbl for k in ["nationality", "citizenship", "citizen", "الجنسية", "جنسية", "nacionalidad", "ciudadanía", "nationalité", "staatsangehörigkeit"]):
                for cand in ["egyptian", "egypt", "مصري", "مصرية", "مصر", "egipcio", "egipcia", "égyptien", "ägyptisch"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig

            if any(k in lbl for k in ["country", "الدولة", "البلد", "país", "pais", "pays", "land", "paese"]):
                loc_str = cv_location.lower()
                for opt in valid_opts:
                    if "egypt" in loc_str and any(c in opt.lower() for c in ("egypt", "مصر", "egipto", "égypte", "ägypten", "egitto")):
                        return opt
                for opt in valid_opts:
                    if opt.strip().lower() in loc_str:
                        return opt
                for fallback in ["Egypt", "مصر", "Egipto", "Égypte", "Others", "Other"]:
                    for opt in valid_opts:
                        if opt.strip().lower() == fallback.lower():
                            return opt

            if any(k in lbl for k in ["proficiency", "level", "english", "لغة", "إنجليز", "idioma", "nivel", "langue", "niveau", "sprache"]):
                for cand in ["professional", "native", "bilingual", "fluent", "advanced", "proficient", "طلاقة", "متقدم", "مهني", "nativo", "fluido", "avanzado", "courant"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig

            if any(k in lbl for k in ["sponsorship", "visa", "تأشيرة", "كفالة", "visado", "patrocinio"]):
                for cand in ["yes", "نعم", "sí", "si", "oui", "ja", "no", "لا", "non", "nein"]:
                    if cand in opt_lower:
                        return opt_lower[cand]

            # Multilingual Yes / No detection
            yes_aliases = ("yes", "نعم", "أجل", "sí", "si", "oui", "ja", "sì")
            no_aliases = ("no", "لا", "non", "nein")
            matched_yes = next((opt_lower[a] for a in yes_aliases if a in opt_lower), None)
            matched_no = next((opt_lower[a] for a in no_aliases if a in opt_lower), None)
            if matched_yes and matched_no:
                if any(neg in lbl for neg in ["criminal", "felony", "convicted", "terminated", "fired", "جنائي", "أدين", "antecedentes", "penal"]):
                    return matched_no
                return matched_yes

            if any(k in lbl for k in ["degree", "education", "qualification", "مؤهل", "تعليم", "درجة", "educación", "título", "grado", "diplôme"]):
                for cand in ["bachelor", "b.sc", "bsc", "undergraduate", "master", "بكالوريوس", "ماجستير", "licenciatura", "grado", "ingeniería", "licence"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig

            if any(k in lbl for k in ["notice period", "days to join", "availability", "when can you start", "فترة الإشعار", "متى يمكنك", "preaviso", "disponibilidad", "préavis"]):
                for cand in ["immediately", "1 month", "30 days", "2 weeks", "15 days", "within 30", "فوراً", "شهر", "inmediata", "1 mes", "immédiat"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig

            if any(k in lbl for k in ["hear about", "referral", "source", "سمعت عن", "cómo nos conociste", "comment avez-vous"]):
                for k, orig in opt_lower.items():
                    if "linkedin" in k or "لينكد" in k:
                        return orig

            if any(k in lbl for k in ["gender", "race", "ethnicity", "veteran", "disability", "الجنس", "إعاقة", "género", "discapacidad"]):
                for cand in ["prefer not", "decline", "don't wish", "not to say", "أفضل عدم", "prefiero no", "no quiero", "no"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig

            if any(k in lbl for k in ["years of experience", "how many years", "experience in", "experience with", "سنوات الخبرة", "كم سنة", "años de experiencia", "experiencia con", "années d'expérience"]):
                target_yrs = int(exp_str)
                for k, orig in opt_lower.items():
                    if k == exp_str or f"{exp_str}+" in k or f"{exp_str} year" in k:
                        return orig
                # Match range like "3-5" or "4 - 6"
                for orig in valid_opts:
                    m = re.search(r"(\d+)\s*[-–to]+\s*(\d+)", orig)
                    if m and int(m.group(1)) <= target_yrs <= int(m.group(2)):
                        return orig
                # Match "+" threshold like "5+" or "3+"
                for orig in reversed(valid_opts):
                    m = re.search(r"(\d+)\s*\+", orig)
                    if m and target_yrs >= int(m.group(1)):
                        return orig

            # Fuzzy match any option containing "yes" / "نعم" / "sí"
            for k, orig in opt_lower.items():
                if k.startswith(("yes", "نعم", "sí", "oui", "ja")):
                    return orig

            # Ask LLM to pick the best option when label/options are in another language or unrecognized
            if valid_opts and (any(ord(c) > 127 for c in label) or len(valid_opts) > 1):
                llm_choice = LinkedInJobsScraper._pick_option_with_llm(label, valid_opts, profile)
                if llm_choice:
                    return llm_choice

            # Last resort for required dropdowns so the form doesn't get stuck
            if valid_opts:
                return valid_opts[0]

        if any(k in lbl for k in ["nationality", "citizenship", "citizen", "الجنسية", "جنسية", "nacionalidad", "ciudadanía", "nationalité", "staatsangehörigkeit"]):
            return "Egyptian"
        if any(k in lbl for k in ["phone", "mobile", "contact number", "رقم الهاتف", "الجوال", "الموبايل", "teléfono", "telefono", "móvil", "téléphone", "telefon"]):
            return cv_phone or None
        if any(k in lbl for k in ["email", "البريد الإلكتروني", "الإيميل", "correo", "courriel", "e-mail"]):
            return cv_email or None
        if any(k in lbl for k in ["first name", "الاسم الأول", "nombre", "prénom", "vorname"]):
            parts = cv_name.split()
            return parts[0] if parts else None
        if any(k in lbl for k in ["last name", "surname", "اسم العائلة", "اللقب", "apellido", "nom de famille", "nachname"]):
            parts = cv_name.split()
            return parts[-1] if len(parts) > 1 else None
        if any(k in lbl for k in ["full name", "your name", "الاسم الكامل", "nombre completo"]) and "company" not in lbl:
            return cv_name or None
        if any(k in lbl for k in ["linkedin", "website", "portfolio", "profile url", "الموقع", "sitio web"]) and "company" not in lbl:
            return cv_website or None
        if any(k in lbl for k in ["city", "location", "address", "المدينة", "الموقع", "العنوان", "ciudad", "ubicación", "ville", "stadt"]) and not options:
            return cv_location or None
        if any(k in lbl for k in ["salary", "compensation", "ctc", "pay", "rate", "expectation", "الراتب", "salario", "sueldo", "salaire", "gehalt"]):
            if applied_salary:
                return str(int(applied_salary))
            return None
        if any(k in lbl for k in ["notice period", "days to join", "availability", "فترة الإشعار", "preaviso", "préavis", "kündigungsfrist"]):
            return "30"
        if any(k in lbl for k in ["years of experience", "how many years", "experience in", "experience with", "سنوات الخبرة", "كم سنة", "años de experiencia", "années d'expérience"]):
            return exp_str

        scenario_keywords = (
            "situation", "challenge", "difficult", "hard", "problem", "conflict",
            "scenario", "describe a time", "tell us about", "explain", "how would you",
            "how did you", "handle", "approach", "achievement", "project", "why",
            "cover letter", "summary", "additional", "about yourself",
            "موقف", "تحدي", "صعب", "مشكلة", "اشرح", "تحدث عن", "لماذا",
            "situación", "desafío", "difícil", "problema", "explica", "por qué",
        )
        if any(k in lbl for k in scenario_keywords) or any(ord(c) > 127 for c in label):
            return LinkedInJobsScraper._answer_scenario_question(label, profile)

        return None

    @staticmethod
    def _answer_scenario_question(
        question: str,
        candidate_profile: Optional[dict[str, Any]] = None,
    ) -> str:
        """Generates a concise STAR-style scenario answer grounded in the candidate's CV."""
        profile = candidate_profile or {}
        skills = ", ".join((profile.get("core_skills") or ["ASP.NET Core", "Spring Boot", "Microservices", "SQL"])[:5])
        summary = (profile.get("professional_summary") or "").strip()

        try:
            from core.gemini_client import GeminiClient

            client = GeminiClient()
            prompt = (
                f"Question on a job application form: {question}\n\n"
                f"Candidate background:\n"
                f"- Seniority: {profile.get('seniority_level', 'Senior')}\n"
                f"- Core skills: {skills}\n"
                f"- Summary: {summary}\n\n"
                "Write a concise, realistic, first-person answer (3-4 sentences, plain text, no bullet points or markdown). "
                "If it asks about a difficult situation or scenario, use a clear Situation-Action-Result example."
            )
            sys_inst = "You are helping a senior software engineer answer a job application question concisely and professionally."
            if client.is_groq_configured:
                ans = client._call_groq(
                    prompt=prompt,
                    system_instruction=sys_inst,
                    temperature=0.3,
                    json_mode=False,
                )
                cleaned = (ans or "").strip()
                if cleaned:
                    return cleaned[:1000]
            elif client.is_configured:
                ans = client.generate_text(
                    prompt=prompt,
                    system_instruction=sys_inst,
                    temperature=0.3,
                )
                cleaned = (ans or "").strip()
                if cleaned:
                    return cleaned[:1000]
        except Exception as e:
            logger.debug(f"LLM scenario answer fallback triggered ({e})")

        return (
            f"In a high-throughput production system built with {skills}, we faced a critical latency bottleneck "
            "during peak traffic caused by unindexed queries and synchronous service calls. I profiled the hot paths, "
            "introduced targeted database indexing, query optimization, and asynchronous processing with proper retries, "
            "reducing p95 response times by over 50% and stabilizing the release without downtime."
        )

    @staticmethod
    def _pick_option_with_llm(
        question: str,
        options: list[str],
        candidate_profile: Optional[dict[str, Any]] = None,
    ) -> Optional[str]:
        """Uses Groq/Gemini to pick the exact best option from a dropdown/radio in any language."""
        try:
            from core.gemini_client import GeminiClient

            client = GeminiClient()
            if not (client.is_groq_configured or client.is_configured):
                return None
            profile = candidate_profile or {}
            prompt = (
                f"Question: {question}\n"
                f"Options: {json.dumps(options, ensure_ascii=False)}\n"
                f"Candidate: Egyptian, {profile.get('seniority_level', 'Senior')} Software Developer, "
                f"{profile.get('estimated_years_of_experience', 5)} years experience, "
                f"Location: {profile.get('location', 'Cairo, Egypt')}.\n"
                "Reply with ONLY the exact option text from the Options list above, nothing else."
            )
            sys_inst = "Select the single best option from the provided list. Return only the exact option string."
            raw = (
                client._call_groq(prompt=prompt, system_instruction=sys_inst, temperature=0.0)
                if client.is_groq_configured
                else client.generate_text(prompt=prompt, system_instruction=sys_inst, temperature=0.0)
            )
            cleaned = (raw or "").strip().strip('"\'')
            for opt in options:
                if opt.strip().lower() == cleaned.lower():
                    return opt
        except Exception:
            pass
        return None

    @staticmethod
    def _get_cv_companies(candidate_profile: Optional[dict[str, Any]]) -> list[str]:
        """Extracts the list of company names from the candidate's CV profile."""
        profile = candidate_profile or {}
        nuextract = profile.get("nuextract_raw") or {}
        exps = nuextract.get("experience") or profile.get("experience") or []
        companies: list[str] = []
        for exp in exps:
            if isinstance(exp, dict):
                comp = (exp.get("company") or "").strip()
                if comp and comp.lower() not in [c.lower() for c in companies]:
                    companies.append(comp)
        return companies

    @staticmethod
    def _prune_extra_experiences(
        modal: Any,
        candidate_profile: Optional[dict[str, Any]],
    ) -> None:
        """Removes any work experience entries in the Easy Apply form whose company is not in the CV."""
        cv_companies = LinkedInJobsScraper._get_cv_companies(candidate_profile)
        if not cv_companies:
            return

        try:
            modal_text = (modal.inner_text() or "").lower()
            exp_headers = ("work experience", "experience", "الخبرة", "الخبرات", "experiencia", "expérience", "berufserfahrung")
            if not any(h in modal_text for h in exp_headers):
                return

            del_btns = modal.locator(
                'button[aria-label*="Delete"], button[aria-label*="Remove"], '
                'button:has-text("Delete"), button:has-text("Remove"), '
                'button:has-text("حذف"), button:has-text("إزالة"), '
                'button:has-text("Eliminar"), button:has-text("Supprimer")'
            )
            # Iterate backwards so removing an item doesn't shift earlier indices
            for idx in range(del_btns.count() - 1, -1, -1):
                btn = del_btns.nth(idx)
                try:
                    if not btn.is_visible():
                        continue
                    card = btn.locator("xpath=ancestor::div[contains(@class,'grouping') or contains(@class,'section') or self::li][1]")
                    card_text = (card.first.inner_text() if card.count() > 0 else "") or ""
                    card_low = card_text.lower()
                    # Only prune if this card looks like a work-experience item (not resume upload)
                    if ".pdf" in card_low or ".docx" in card_low or "resume" in card_low or "cv" in card_low:
                        continue
                    if not card_low.strip():
                        continue
                    matches_cv = any(comp.lower() in card_low for comp in cv_companies)
                    if not matches_cv:
                        logger.info(f"[Easy Apply] Removing extra experience not in CV: {card_text.splitlines()[0][:60]}")
                        btn.click()
                        time.sleep(0.4)
                        # Confirm delete if a confirmation dialog appears
                        confirm_btn = modal.page.locator(
                            'div[role="alertdialog"] button:has-text("Delete"), '
                            'div[role="alertdialog"] button:has-text("Remove"), '
                            'div[role="dialog"] button:has-text("Delete"):not([aria-label*="Delete "])'
                        )
                        if confirm_btn.count() > 0 and confirm_btn.first.is_visible():
                            confirm_btn.first.click()
                            time.sleep(0.4)
                except Exception:
                    continue
        except Exception:
            pass

    @staticmethod
    def _resolve_validation_error_value(
        err_msg: str,
        label: str,
        current_val: str = "",
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        options: Optional[list[str]] = None,
    ) -> Optional[str]:
        """Parses a LinkedIn Easy Apply inline validation message and returns a compliant value."""
        err = (err_msg or "").strip().lower()
        lbl = (label or "").strip().lower()
        profile = candidate_profile or {}
        nuextract = profile.get("nuextract_raw") or {}
        exp_years = profile.get("estimated_years_of_experience")
        exp_int = max(1, int(round(float(exp_years)))) if exp_years else 5

        if options:
            return LinkedInJobsScraper.resolve_field_answer(
                label=label,
                candidate_profile=candidate_profile,
                applied_salary=applied_salary,
                options=options,
            )

        # 1. Range: "between X and Y" (characters or numbers)
        m_range = re.search(r"between\s+(\d+(?:\.\d+)?)\s+and\s+(\d+(?:\.\d+)?)", err)
        if m_range:
            low = float(m_range.group(1))
            high = float(m_range.group(2))
            if "character" in err or "length" in err:
                text = current_val or LinkedInJobsScraper._answer_scenario_question(label or "Describe your experience", profile)
                while len(text) < int(low):
                    text += " I also collaborated closely with cross-functional teams to ensure high code quality and reliable delivery."
                return text[: int(high)].strip()
            # Numeric range
            target = float(applied_salary) if (applied_salary and any(k in lbl for k in ("salary", "pay", "compensation", "rate"))) else float(exp_int)
            clamped = max(low, min(high, target))
            return str(int(clamped)) if clamped.is_integer() else str(clamped)

        # 2. Minimum / larger than: "larger than X", "greater than X", "at least X", "minimum X"
        m_min = re.search(r"(?:larger than|greater than|more than|at least|minimum(?: of)?)\s+(-?\d+(?:\.\d+)?)", err)
        if m_min:
            min_v = float(m_min.group(1))
            if "character" in err:
                text = current_val or LinkedInJobsScraper._answer_scenario_question(label or "Describe your experience", profile)
                while len(text) < int(min_v) + 1:
                    text += " Additionally, I ensured thorough automated testing, monitoring, and documentation."
                return text
            is_strict = any(p in err for p in ("larger than", "greater than", "more than"))
            val = int(min_v) + 1 if is_strict else int(min_v)
            return str(max(val, 0))

        # 3. Maximum / smaller than: "smaller than X", "less than X", "at most X", "maximum X"
        m_max = re.search(r"(?:smaller than|less than|no more than|at most|maximum(?: of)?)\s+(\d+(?:\.\d+)?)", err)
        if m_max:
            max_v = float(m_max.group(1))
            if "character" in err:
                text = current_val or LinkedInJobsScraper._answer_scenario_question(label or "Describe your experience", profile)
                return text[: max(1, int(max_v))].strip()
            is_strict = any(p in err for p in ("smaller than", "less than"))
            val = max(0, int(max_v) - 1) if is_strict else int(max_v)
            return str(min(exp_int, val) if exp_int <= val else val)

        # 4. Whole number / decimal / numeric validation
        if any(k in err for k in ("whole number", "integer", "decimal", "valid number", "numeric", "only numbers", "digits")):
            digits = re.sub(r"[^\d.]", "", current_val or "")
            if digits:
                if "whole number" in err or "integer" in err:
                    return str(int(float(digits)))
                return digits
            if applied_salary and any(k in lbl for k in ("salary", "pay", "compensation", "ctc", "rate")):
                return str(int(applied_salary))
            if any(k in lbl for k in ("notice", "days")):
                return "30"
            return str(exp_int)

        # 5. Phone number validation
        if "phone" in err or "phone" in lbl or "mobile" in lbl:
            raw_phone = (profile.get("contact_phone") or nuextract.get("phone") or current_val or "").strip()
            if "without" in err or "digit" in err or "invalid" in err:
                compact = re.sub(r"[^\d+]", "", raw_phone)
                if "only digits" in err or "no special" in err:
                    compact = re.sub(r"\D", "", raw_phone)
                return compact or "01036746013"
            return raw_phone or "+20 1036746013"

        # 6. Email validation
        if "email" in err or "email" in lbl:
            return (profile.get("contact_email") or nuextract.get("email") or get_settings().smtp_from_email or "").strip()

        # 7. URL / Website validation
        if any(k in err for k in ("url", "link", "http", "website")) or any(k in lbl for k in ("linkedin", "website", "portfolio", "url")):
            url = (profile.get("website") or nuextract.get("website") or current_val or "https://www.linkedin.com").strip()
            if url and not url.startswith(("http://", "https://")):
                url = f"https://{url}"
            return url

        # 8. Required / generic invalid answer -> resolve from CV or LLM with error context
        base_ans = LinkedInJobsScraper.resolve_field_answer(
            label=label,
            candidate_profile=candidate_profile,
            applied_salary=applied_salary,
        )
        if base_ans and base_ans != current_val:
            return base_ans

        return LinkedInJobsScraper._answer_scenario_question(
            f"{label} (Note: previous value '{current_val}' failed validation with: {err_msg})",
            profile,
        )

    def _fix_validation_errors_in_step(
        self,
        modal: Any,
        candidate_profile: Optional[dict[str, Any]],
        applied_salary: Optional[float],
    ) -> list[str]:
        """Reads visible validation exceptions above/below inputs and updates fields to satisfy them."""
        errors_found: list[str] = []
        err_locator = modal.locator(
            'div.artdeco-inline-feedback--error, span.artdeco-inline-feedback__message, [role="alert"]'
        )
        for i in range(err_locator.count()):
            err_el = err_locator.nth(i)
            try:
                if not err_el.is_visible():
                    continue
                err_msg = (err_el.inner_text() or "").strip()
                if not err_msg:
                    continue
                errors_found.append(err_msg)

                # Locate the nearest form container holding the error and its input/select/textarea/fieldset
                container = err_el.locator(
                    "xpath=ancestor::*[self::div or self::fieldset][.//input or .//select or .//textarea][1]"
                )
                if container.count() == 0:
                    continue
                box = container.first

                # Handle <select>
                sel = box.locator("select")
                if sel.count() > 0 and sel.first.is_visible() and sel.first.is_enabled():
                    label_text = self._get_field_label(modal, sel.first)
                    opt_els = sel.first.locator("option")
                    options = [opt_els.nth(j).inner_text().strip() for j in range(opt_els.count())]
                    ans = self._resolve_validation_error_value(
                        err_msg=err_msg,
                        label=label_text,
                        candidate_profile=candidate_profile,
                        applied_salary=applied_salary,
                        options=options,
                    )
                    if ans:
                        try:
                            sel.first.select_option(label=ans)
                        except Exception:
                            for idx, opt_txt in enumerate(options):
                                if opt_txt.strip().lower() == ans.strip().lower():
                                    sel.first.select_option(index=idx)
                                    break
                    continue

                # Handle <input> / <textarea>
                inp = box.locator(
                    'input[type="text"], input[type="number"], input[type="tel"], input[type="email"], input:not([type]), textarea'
                )
                if inp.count() > 0 and inp.first.is_visible() and inp.first.is_enabled():
                    label_text = self._get_field_label(modal, inp.first)
                    current_val = (inp.first.input_value() or "").strip()
                    ans = self._resolve_validation_error_value(
                        err_msg=err_msg,
                        label=label_text,
                        current_val=current_val,
                        candidate_profile=candidate_profile,
                        applied_salary=applied_salary,
                    )
                    if ans and ans != current_val:
                        inp.first.fill(ans)
                    continue

                # Handle radio <fieldset>
                radios = box.locator('input[type="radio"]')
                if radios.count() > 0:
                    labels = box.locator("label")
                    options = [
                        (labels.nth(j).inner_text().strip() if j < labels.count() else "")
                        or (radios.nth(j).get_attribute("value") or "").strip()
                        for j in range(radios.count())
                    ]
                    label_text = self._get_field_label(modal, box)
                    ans = self._resolve_validation_error_value(
                        err_msg=err_msg,
                        label=label_text,
                        candidate_profile=candidate_profile,
                        applied_salary=applied_salary,
                        options=[o for o in options if o],
                    )
                    if ans:
                        for j, opt_txt in enumerate(options):
                            if opt_txt.strip().lower() == ans.strip().lower():
                                try:
                                    radios.nth(j).check(force=True)
                                except Exception:
                                    if j < labels.count():
                                        labels.nth(j).click(force=True)
                                break
            except Exception:
                continue

        return errors_found

    @staticmethod
    def _get_field_label(modal: Any, el: Any) -> str:
        """Extracts a field's label via aria-label, label[for], or surrounding SDUI container text."""
        try:
            aria = (el.get_attribute("aria-label") or "").strip()
            if aria:
                return aria
            el_id = el.get_attribute("id") or ""
            if el_id:
                lbl_el = modal.locator(f'label[for="{el_id}"]')
                if lbl_el.count() > 0:
                    txt = lbl_el.first.inner_text().strip()
                    if txt:
                        return txt
            # SDUI fallback: inspect nearest ancestor container for label/legend, preceding text, or question line
            ctx = el.evaluate("""(node) => {
                let cur = node.parentElement;
                const noise = /^(0\\/\\d+|\\d+ of \\d+ characters|invalid input|this field is required|select an option)$/i;
                for (let d = 0; d < 6 && cur; d++) {
                    const lbl = cur.querySelector('label, legend');
                    if (lbl && lbl.innerText) {
                        const t = lbl.innerText.trim();
                        if (t.length > 2 && t.length < 180 && !noise.test(t)) return t;
                    }
                    const prev = cur.previousElementSibling;
                    if (prev && prev.innerText) {
                        const pt = prev.innerText.trim().split('\\n')[0].trim();
                        if (pt.length > 2 && pt.length < 180 && !noise.test(pt)) return pt;
                    }
                    const lines = (cur.innerText || '').split('\\n').map(s => s.trim()).filter(s => s.length > 2 && !noise.test(s));
                    if (lines.length > 0 && lines[0].length < 180 && !lines[0].includes('Select an option')) {
                        return lines[0];
                    }
                    cur = cur.parentElement;
                }
                return '';
            }""")
            return (ctx or "").strip()
        except Exception:
            return ""

    def _fill_easy_apply_step(
        self,
        modal: Any,
        candidate_profile: Optional[dict[str, Any]],
        applied_salary: Optional[float],
        cv_path: Optional[Any],
    ) -> None:
        """Fills visible inputs, file uploads, selects, radios, checkboxes, and prunes extra experiences."""
        # 0. Remove any extra work experience companies not present in the CV
        self._prune_extra_experiences(modal, candidate_profile)

        # 1. Upload CV if a file input is present
        if cv_path:
            file_inputs = modal.locator('input[type="file"]')
            for i in range(file_inputs.count()):
                try:
                    file_inputs.nth(i).set_input_files(str(cv_path))
                except Exception:
                    pass

        # 2. Text / Number / Tel / Email inputs & Textareas
        cv_sync_keywords = (
            "phone", "mobile", "contact number", "email",
            "first name", "last name", "surname", "full name", "your name",
            "city", "location", "address", "linkedin", "website", "portfolio",
            "salary", "compensation", "ctc", "expectation",
        )
        inputs = modal.locator(
            'input[type="text"], input[type="number"], input[type="tel"], input[type="email"], input:not([type]), textarea'
        )
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            try:
                if not inp.is_visible() or not inp.is_enabled():
                    continue
                current_val = (inp.input_value() or "").strip()
                label_text = self._get_field_label(modal, inp)
                lbl_low = label_text.lower()
                is_cv_field = any(k in lbl_low for k in cv_sync_keywords)
                if current_val and not is_cv_field:
                    continue
                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary)
                if not ans:
                    tag_name = (inp.evaluate("el => el.tagName.toLowerCase()") or "").strip()
                    if tag_name == "textarea":
                        ans = self._answer_scenario_question(label_text or "Describe a challenging situation you handled.", candidate_profile)
                if ans and current_val != ans:
                    inp.fill(ans)
            except Exception:
                continue

        # 3. Select dropdowns (check selected option text, not just value, in case placeholder has value="0")
        selects = modal.locator("select")
        for i in range(selects.count()):
            sel = selects.nth(i)
            try:
                if not sel.is_visible() or not sel.is_enabled():
                    continue
                selected_text = (sel.evaluate(
                    "s => (s.selectedIndex >= 0 && s.options[s.selectedIndex]) ? s.options[s.selectedIndex].text.trim() : ''"
                ) or "").strip()
                label_text = self._get_field_label(modal, sel)
                is_country_field = "country" in label_text.lower()
                is_placeholder = not selected_text or any(
                    ph in selected_text.lower()
                    for ph in (
                        "select an option", "please select", "-- select", "choose",
                        "حدد خيار", "اختر", "seleccione", "selecciona", "sélectionner", "bitte wählen",
                    )
                ) or selected_text.lower() in ("select", "choose")
                if not is_placeholder and not is_country_field:
                    continue

                opt_els = sel.locator("option")
                options = [opt_els.nth(j).inner_text().strip() for j in range(opt_els.count())]
                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary, options=options)
                if ans:
                    try:
                        sel.select_option(label=ans)
                    except Exception:
                        # Fallback: select by matching trimmed option index
                        for idx, opt_txt in enumerate(options):
                            if opt_txt.strip().lower() == ans.strip().lower():
                                sel.select_option(index=idx)
                                break
            except Exception:
                continue

        # 3b. Custom ARIA combobox / listbox dropdowns (used in newer LinkedIn SDUI forms)
        custom_dropdowns = modal.locator('button[aria-haspopup="listbox"], [role="combobox"][aria-expanded]')
        for i in range(custom_dropdowns.count()):
            dd = custom_dropdowns.nth(i)
            try:
                if not dd.is_visible() or not dd.is_enabled():
                    continue
                current_txt = (dd.inner_text() or "").strip()
                is_placeholder = not current_txt or any(
                    ph in current_txt.lower()
                    for ph in (
                        "select an option", "please select", "-- select", "choose",
                        "حدد خيار", "اختر", "seleccione", "selecciona", "sélectionner", "bitte wählen",
                    )
                ) or current_txt.lower() in ("select", "choose")
                if not is_placeholder:
                    continue

                label_text = self._get_field_label(modal, dd)
                dd.click()
                time.sleep(0.4)
                opt_els = modal.page.locator('[role="listbox"] [role="option"], [role="option"]')
                if opt_els.count() == 0:
                    dd.press("Escape")
                    continue
                options = [opt_els.nth(j).inner_text().strip() for j in range(opt_els.count())]
                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary, options=options)
                clicked = False
                if ans:
                    for j in range(opt_els.count()):
                        if opt_els.nth(j).inner_text().strip().lower() == ans.strip().lower():
                            opt_els.nth(j).click()
                            clicked = True
                            break
                if not clicked:
                    dd.press("Escape")
                time.sleep(0.3)
            except Exception:
                continue

        # 4. Radio button fieldsets
        fieldsets = modal.locator("fieldset")
        for i in range(fieldsets.count()):
            fs = fieldsets.nth(i)
            try:
                if not fs.is_visible():
                    continue
                if fs.locator('input[type="radio"]:checked').count() > 0:
                    continue
                legend = fs.locator("legend")
                label_text = legend.first.inner_text().strip() if legend.count() > 0 else ""
                if not label_text:
                    label_text = self._get_field_label(modal, fs)
                fs_lines = [ln.strip() for ln in (fs.inner_text() or "").splitlines() if ln.strip()]
                if not label_text and fs_lines:
                    label_text = fs_lines[0]

                radios = fs.locator('input[type="radio"]')
                labels = fs.locator("label")
                options: list[str] = []
                for j in range(radios.count()):
                    lbl_txt = labels.nth(j).inner_text().strip() if j < labels.count() else ""
                    val_txt = (radios.nth(j).get_attribute("value") or "").strip()
                    opt_txt = lbl_txt or val_txt
                    if opt_txt:
                        options.append(opt_txt)
                if not options:
                    options = fs_lines

                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary, options=options)
                if ans:
                    for j in range(radios.count()):
                        opt_j = (
                            (labels.nth(j).inner_text().strip() if j < labels.count() else "")
                            or (radios.nth(j).get_attribute("value") or "").strip()
                            or (fs_lines[j] if j < len(fs_lines) else "")
                        )
                        if opt_j.lower() == ans.lower():
                            try:
                                radios.nth(j).scroll_into_view_if_needed()
                                radios.nth(j).check(force=True)
                            except Exception:
                                if j < labels.count():
                                    labels.nth(j).click(force=True)
                            break
            except Exception:
                continue

        # 5. Terms & Conditions / Consent / Agreement Checkboxes
        checkboxes = modal.locator('input[type="checkbox"]')
        for i in range(checkboxes.count()):
            cb = checkboxes.nth(i)
            try:
                if not cb.is_enabled():
                    continue
                cb_id = (cb.get_attribute("id") or "").lower()
                if "follow-company" in cb_id:
                    continue
                label_text = self._get_field_label(modal, cb).lower()
                if "follow " in label_text and "terms" not in label_text and "agree" not in label_text:
                    continue
                if not cb.is_checked():
                    try:
                        cb.check(force=True)
                    except Exception:
                        raw_id = cb.get_attribute("id")
                        if raw_id:
                            lbl = modal.locator(f'label[for="{raw_id}"]')
                            if lbl.count() > 0:
                                lbl.first.click(force=True)
            except Exception:
                continue

    def apply_job(
        self,
        job: dict[str, Any] | ScrapedJob,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        auto_submit: bool = False,
        **kwargs,
    ) -> dict[str, Any]:
        """Applies to a formal LinkedIn job posting via Playwright Easy Apply."""
        job_dict = job.model_dump() if hasattr(job, "model_dump") else dict(job)
        job_url = job_dict.get("url", "")
        job_id = job_dict.get("id", str(hash(job_url)))
        job_title = job_dict.get("title", "Unknown Role")
        company = job_dict.get("company", "Unknown Employer")

        if "linkedin.com/jobs" not in job_url.lower():
            return super().apply_job(
                job=job_dict,
                candidate_profile=candidate_profile,
                applied_salary=applied_salary,
                auto_submit=auto_submit,
                **kwargs,
            )

        settings = get_settings()
        auth_state_path = settings.base_dir / "data" / "linkedin_auth.json"
        profile_dir = settings.base_dir / "data" / "linkedin_browser_profile"
        shared_context = kwargs.get("playwright_context")

        if not shared_context and not self._has_valid_auth_state(auth_state_path) and not profile_dir.exists():
            return {
                "job_id": job_id,
                "title": job_title,
                "company": company,
                "url": job_url,
                "source": "LinkedIn (Job)",
                "applied_salary": applied_salary,
                "status": "REQUIRES_MANUAL",
                "can_auto_apply": False,
                "message": "No LinkedIn browser session found.",
                "action_required": "Run 'python login_linkedin.py' once to save your LinkedIn session.",
            }

        from core.email_service import EmailService
        from playwright.sync_api import sync_playwright

        if not candidate_profile:
            profile_path = settings.base_dir / "data" / "cv_profile.json"
            if profile_path.exists():
                try:
                    candidate_profile = json.loads(profile_path.read_text(encoding="utf-8"))
                except Exception:
                    pass

        cv_path = EmailService().resolve_cv_path(kwargs.get("cv_path"))
        live_submit = bool(auto_submit or kwargs.get("live_send", False))
        headless = kwargs.get("headless", True)

        pw = None
        browser = None
        own_context = None
        page = None

        try:
            if shared_context is not None:
                context = shared_context
            else:
                pw = sync_playwright().start()
                if self._has_valid_auth_state(auth_state_path):
                    browser = pw.chromium.launch(headless=headless)
                    context = browser.new_context(
                        storage_state=str(auth_state_path),
                        viewport={"width": 1280, "height": 900},
                    )
                else:
                    context = pw.chromium.launch_persistent_context(
                        user_data_dir=str(profile_dir),
                        headless=headless,
                        viewport={"width": 1280, "height": 900},
                    )
                own_context = context

            page = context.new_page()
            page.goto(job_url, wait_until="domcontentloaded", timeout=25000)
            time.sleep(2.5)

            if "/login" in page.url.lower() or "/checkpoint" in page.url.lower():
                return {
                    "job_id": job_id,
                    "title": job_title,
                    "company": company,
                    "url": job_url,
                    "source": "LinkedIn (Job)",
                    "applied_salary": applied_salary,
                    "status": "REQUIRES_MANUAL",
                    "can_auto_apply": False,
                    "message": "LinkedIn session expired or hit login checkpoint.",
                    "action_required": "Re-run 'python login_linkedin.py' to refresh your session.",
                }

            # Check if already applied
            applied_badge = page.locator('span.artdeco-inline-feedback__message:has-text("Applied")')
            if applied_badge.count() > 0:
                return {
                    "job_id": job_id,
                    "title": job_title,
                    "company": company,
                    "url": job_url,
                    "source": "LinkedIn (Job)",
                    "applied_salary": applied_salary,
                    "status": "APPLIED",
                    "can_auto_apply": True,
                    "message": "Already applied to this job on LinkedIn.",
                }

            easy_btn = page.locator(
                'button.jobs-apply-button:has-text("Easy Apply"), button[aria-label*="Easy Apply"], '
                'button.jobs-apply-button:has-text("تقديم سريع"), '
                'button.jobs-apply-button:has-text("Solicitud sencilla"), '
                'button.jobs-apply-button:has-text("Candidature simplifiée"), '
                'button.jobs-apply-button:has-text("Einfach bewerben"), '
                'button.jobs-apply-button'
            )
            if easy_btn.count() == 0:
                return {
                    "job_id": job_id,
                    "title": job_title,
                    "company": company,
                    "url": job_url,
                    "source": "LinkedIn (Job)",
                    "applied_salary": applied_salary,
                    "status": "REQUIRES_MANUAL",
                    "can_auto_apply": False,
                    "message": "No Easy Apply button found (external ATS or closed job).",
                    "action_required": f"Apply manually via: {job_url}",
                }

            easy_btn.first.click()

            # Wait up to 8 seconds for either a classic Easy Apply modal or the new SDUI inline form (any language)
            form_selector = (
                'div.jobs-easy-apply-modal, div[role="dialog"], '
                'button[data-easy-apply-next-button], button[data-live-test-easy-apply-submit-button], '
                'button:has-text("Next"), button:has-text("Review"), button:has-text("Submit application"), '
                'button:has-text("التالي"), button:has-text("مراجعة"), button:has-text("إرسال الطلب"), '
                'button:has-text("Siguiente"), button:has-text("Revisar"), button:has-text("Enviar solicitud"), '
                'button:has-text("Suivant"), button:has-text("Envoyer la candidature"), '
                'button[aria-label*="Continue to next step"], button[aria-label*="Submit application"]'
            )
            try:
                page.wait_for_selector(form_selector, timeout=8000)
            except Exception:
                pass
            time.sleep(0.8)

            modal = page.locator('div.jobs-easy-apply-modal, div[role="dialog"]')
            if modal.count() > 0 and modal.first.is_visible():
                active_modal = modal.first
            else:
                inline_controls = page.locator(
                    'button[data-easy-apply-next-button], button[data-live-test-easy-apply-submit-button], '
                    'button:has-text("Next"), button:has-text("Review"), button:has-text("Submit application"), '
                    'button:has-text("التالي"), button:has-text("مراجعة"), button:has-text("إرسال الطلب"), '
                    'button:has-text("Siguiente"), button:has-text("Revisar"), button:has-text("Enviar solicitud"), '
                    'button[aria-label*="Continue to next step"], button[aria-label*="Submit application"]'
                )
                if inline_controls.count() > 0:
                    active_modal = page.locator("body").first
                else:
                    return {
                        "job_id": job_id,
                        "title": job_title,
                        "company": company,
                        "url": job_url,
                        "source": "LinkedIn (Job)",
                        "applied_salary": applied_salary,
                        "status": "REQUIRES_MANUAL",
                        "can_auto_apply": False,
                        "message": "Easy Apply form did not open.",
                        "action_required": f"Apply manually via: {job_url}",
                    }
            max_steps = 10
            for _ in range(max_steps):
                self._fill_easy_apply_step(active_modal, candidate_profile, applied_salary, cv_path)
                time.sleep(0.6)

                submit_btn = active_modal.locator(
                    'button[data-live-test-easy-apply-submit-button], '
                    'button:has-text("Submit application"), button[aria-label*="Submit application"], '
                    'button:has-text("إرسال الطلب"), button:has-text("تقديم الطلب"), '
                    'button:has-text("Enviar solicitud"), button:has-text("Envoyer la candidature"), '
                    'button:has-text("Bewerbung absenden")'
                )
                if submit_btn.count() > 0 and submit_btn.first.is_visible():
                    # Uncheck follow company if present
                    try:
                        follow_cb = active_modal.locator('input#follow-company-checkbox')
                        if follow_cb.count() > 0 and follow_cb.first.is_checked():
                            follow_cb.first.uncheck()
                    except Exception:
                        pass

                    if not live_submit:
                        return {
                            "job_id": job_id,
                            "title": job_title,
                            "company": company,
                            "url": job_url,
                            "source": "LinkedIn (Job)",
                            "applied_salary": applied_salary,
                            "status": "ELIGIBLE_AUTO",
                            "can_auto_apply": True,
                            "message": "Easy Apply form filled up to Review step (Dry-Run; not submitted).",
                            "action_required": "Run with --live-send to submit automatically.",
                        }

                    submit_btn.first.click()
                    time.sleep(2.5)

                    # Check for validation errors after pressing Submit; repair & retry up to 2 times
                    for _retry in range(2):
                        errs = self._fix_validation_errors_in_step(active_modal, candidate_profile, applied_salary)
                        if not errs:
                            break
                        time.sleep(0.5)
                        if submit_btn.count() > 0 and submit_btn.first.is_visible():
                            submit_btn.first.click()
                            time.sleep(2.0)

                    remaining_errs = self._fix_validation_errors_in_step(active_modal, candidate_profile, applied_salary)
                    if remaining_errs and submit_btn.count() > 0 and submit_btn.first.is_visible():
                        return {
                            "job_id": job_id,
                            "title": job_title,
                            "company": company,
                            "url": job_url,
                            "source": "LinkedIn (Job)",
                            "applied_salary": applied_salary,
                            "status": "REQUIRES_MANUAL",
                            "can_auto_apply": False,
                            "message": f"Easy Apply validation error on Submit: {remaining_errs[0]}",
                            "action_required": f"Finish manually via: {job_url}",
                        }

                    return {
                        "job_id": job_id,
                        "title": job_title,
                        "company": company,
                        "url": job_url,
                        "source": "LinkedIn (Job)",
                        "applied_salary": applied_salary,
                        "status": "APPLIED",
                        "can_auto_apply": True,
                        "message": f"Successfully submitted Easy Apply application on LinkedIn for '{job_title}'.",
                    }

                next_btn = active_modal.locator(
                    'button[data-easy-apply-next-button], '
                    'button:has-text("Next"), button:has-text("Review"), '
                    'button:has-text("التالي"), button:has-text("مراجعة"), '
                    'button:has-text("Siguiente"), button:has-text("Revisar"), '
                    'button:has-text("Suivant"), button:has-text("Vérifier"), '
                    'button:has-text("Weiter"), button:has-text("Überprüfen"), '
                    'button[aria-label*="Continue to next step"], button[aria-label*="Review your application"], '
                    'footer button.artdeco-button--primary'
                )
                if next_btn.count() == 0 or not next_btn.first.is_visible():
                    break

                next_btn.first.scroll_into_view_if_needed()
                next_btn.first.click()
                time.sleep(1.5)

                # Check for inline validation errors; read exception, update input, and retry Next up to 2 times
                for _retry in range(2):
                    errs = self._fix_validation_errors_in_step(active_modal, candidate_profile, applied_salary)
                    if not errs:
                        break
                    logger.info(f"[Easy Apply] Repaired validation error(s): {errs}. Retrying Next...")
                    time.sleep(0.5)
                    if next_btn.count() > 0 and next_btn.first.is_visible():
                        next_btn.first.scroll_into_view_if_needed()
                        next_btn.first.click()
                        time.sleep(1.5)

                err_el = active_modal.locator('div.artdeco-inline-feedback--error, span.artdeco-inline-feedback__message, [role="alert"]')
                if err_el.count() > 0 and err_el.first.is_visible():
                    err_msg = err_el.first.inner_text().strip()
                    return {
                        "job_id": job_id,
                        "title": job_title,
                        "company": company,
                        "url": job_url,
                        "source": "LinkedIn (Job)",
                        "applied_salary": applied_salary,
                        "status": "REQUIRES_MANUAL",
                        "can_auto_apply": False,
                        "message": f"Easy Apply requires manual input: {err_msg}",
                        "action_required": f"Complete missing fields manually at: {job_url}",
                    }

            return {
                "job_id": job_id,
                "title": job_title,
                "company": company,
                "url": job_url,
                "source": "LinkedIn (Job)",
                "applied_salary": applied_salary,
                "status": "REQUIRES_MANUAL",
                "can_auto_apply": False,
                "message": "Easy Apply did not reach Submit step within max steps.",
                "action_required": f"Finish manually via: {job_url}",
            }

        except Exception as e:
            logger.error(f"[LinkedInJobsScraper] Easy Apply error for '{job_title}': {e}")
            return {
                "job_id": job_id,
                "title": job_title,
                "company": company,
                "url": job_url,
                "source": "LinkedIn (Job)",
                "applied_salary": applied_salary,
                "status": "ERROR",
                "can_auto_apply": False,
                "message": f"Easy Apply exception: {e}",
                "action_required": f"Apply manually via: {job_url}",
            }
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if own_context is not None:
                try:
                    own_context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            if pw is not None:
                try:
                    pw.stop()
                except Exception:
                    pass
