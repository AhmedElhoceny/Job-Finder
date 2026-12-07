import logging
import re
import time
import urllib.parse
from typing import Any, Optional
from bs4 import BeautifulSoup
from curl_cffi import requests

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
        if auth_state_path.exists() or profile_dir.exists():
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
                        resp = requests.get(search_url, impersonate="chrome", headers=headers, timeout=15)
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
            if auth_state_path.exists():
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
                            const cards = document.querySelectorAll('li[data-occludable-job-id], div.job-card-container, div[data-job-id]');
                            cards.forEach(card => {
                                const jobId = card.getAttribute('data-occludable-job-id')
                                    || card.getAttribute('data-job-id')
                                    || '';
                                const linkEl = card.querySelector('a[href*="/jobs/view/"]');
                                const href = linkEl ? linkEl.getAttribute('href') : '';
                                const idMatch = (jobId || href).match(/(\\d{6,})/);
                                const rawId = idMatch ? idMatch[1] : '';
                                if (!rawId) return;

                                const titleEl = card.querySelector('a.job-card-container__link, a[href*="/jobs/view/"] strong, a[href*="/jobs/view/"]');
                                const title = titleEl ? titleEl.innerText.split('\\n')[0].trim() : '';
                                if (!title) return;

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
        """Determines the best answer for a LinkedIn Easy Apply form field label."""
        lbl = (label or "").strip().lower()
        profile = candidate_profile or {}
        exp_years = profile.get("estimated_years_of_experience")
        exp_str = str(max(1, int(round(float(exp_years))))) if exp_years else "5"

        if options:
            opt_lower = {o.strip().lower(): o for o in options if o.strip()}
            if "country" in lbl:
                loc_str = (profile.get("location") or "Egypt").lower()
                valid_opts = [o for o in options if o.strip() and "select" not in o.lower()]
                for opt in valid_opts:
                    if "egypt" in loc_str and "egypt" in opt.lower():
                        return opt
                for opt in valid_opts:
                    if opt.strip().lower() in loc_str:
                        return opt
                for fallback in ["Egypt", "Others", "Other"]:
                    for opt in valid_opts:
                        if opt.strip().lower() == fallback.lower():
                            return opt
            if "proficiency" in lbl or "level" in lbl or ("english" in lbl and "yes" not in opt_lower):
                for cand in ["professional", "native or bilingual", "fluent", "advanced"]:
                    for k, orig in opt_lower.items():
                        if cand in k:
                            return orig
            if any(k in lbl for k in ["sponsorship", "visa"]):
                for cand in ["yes", "no"]:
                    if cand in opt_lower:
                        return opt_lower[cand]
            if "yes" in opt_lower and "no" in opt_lower:
                if any(neg in lbl for neg in ["criminal", "felony", "convicted", "terminated", "fired"]):
                    return opt_lower["no"]
                return opt_lower["yes"]

        if any(k in lbl for k in ["phone", "mobile", "contact number"]):
            return profile.get("contact_phone") or "+20 100 000 0000"
        if "email" in lbl:
            return profile.get("contact_email") or get_settings().smtp_from_email or ""
        if any(k in lbl for k in ["first name"]):
            name = (profile.get("candidate_name") or "").split()
            return name[0] if name else ""
        if any(k in lbl for k in ["last name", "surname"]):
            name = (profile.get("candidate_name") or "").split()
            return name[-1] if len(name) > 1 else ""
        if any(k in lbl for k in ["city", "location", "address"]) and not options:
            return profile.get("location") or "Cairo, Egypt"
        if any(k in lbl for k in ["salary", "compensation", "ctc", "pay", "rate", "expectation"]):
            if applied_salary:
                return str(int(applied_salary))
            return None
        if any(k in lbl for k in ["notice period", "days to join", "availability"]):
            return "30"
        if any(k in lbl for k in ["years of experience", "how many years", "experience in", "experience with"]):
            return exp_str

        return None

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
        """Fills visible inputs, file uploads, selects, and radio buttons in the current Easy Apply modal step."""
        # 1. Upload CV if a file input is present
        if cv_path:
            file_inputs = modal.locator('input[type="file"]')
            for i in range(file_inputs.count()):
                try:
                    file_inputs.nth(i).set_input_files(str(cv_path))
                except Exception:
                    pass

        # 2. Text / Number / Tel inputs & Textareas
        inputs = modal.locator(
            'input[type="text"], input[type="number"], input[type="tel"], input:not([type]), textarea'
        )
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            try:
                if not inp.is_visible() or not inp.is_enabled():
                    continue
                current_val = (inp.input_value() or "").strip()
                if current_val:
                    continue
                label_text = self._get_field_label(modal, inp)
                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary)
                if ans:
                    inp.fill(ans)
            except Exception:
                continue

        # 3. Select dropdowns
        selects = modal.locator("select")
        for i in range(selects.count()):
            sel = selects.nth(i)
            try:
                if not sel.is_visible() or not sel.is_enabled():
                    continue
                current_val = (sel.input_value() or "").strip()
                if current_val and current_val.lower() not in ("select an option", ""):
                    continue
                label_text = self._get_field_label(modal, sel)
                opt_els = sel.locator("option")
                options = [opt_els.nth(j).inner_text().strip() for j in range(opt_els.count())]
                ans = self.resolve_field_answer(label_text, candidate_profile, applied_salary, options=options)
                if ans:
                    sel.select_option(label=ans)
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

        if not shared_context and not auth_state_path.exists() and not profile_dir.exists():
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
                if auth_state_path.exists():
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

            easy_btn = page.locator('button.jobs-apply-button:has-text("Easy Apply"), button[aria-label*="Easy Apply"]')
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

            # Wait up to 8 seconds for either a classic Easy Apply modal or the new SDUI inline form
            form_selector = (
                'div.jobs-easy-apply-modal, div[role="dialog"], '
                'button:has-text("Next"), button:has-text("Review"), button:has-text("Submit application"), '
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
                    'button:has-text("Next"), button:has-text("Review"), button:has-text("Submit application"), '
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

                submit_btn = active_modal.locator('button:has-text("Submit application"), button[aria-label*="Submit application"]')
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
                    'button:has-text("Next"), button:has-text("Review"), button[aria-label*="Continue to next step"], button[aria-label*="Review your application"]'
                )
                if next_btn.count() == 0 or not next_btn.first.is_visible():
                    break

                next_btn.first.scroll_into_view_if_needed()
                next_btn.first.click()
                time.sleep(1.5)

                # Check for inline validation errors
                err_el = active_modal.locator('div.artdeco-inline-feedback--error, span.artdeco-inline-feedback__message')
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
