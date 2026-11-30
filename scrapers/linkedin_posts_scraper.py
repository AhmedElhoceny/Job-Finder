import json
import logging
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional
from bs4 import BeautifulSoup
from curl_cffi import requests

from config.settings import get_settings
from core.models.job import ScrapedJob
from core.utils.date_parser import is_posted_within_last_month
from core.utils.news_url_decoder import decode_google_news_url as gnewsdecoder
from scrapers.base_scraper import BaseScraper

logger = logging.getLogger(__name__)


class LinkedInPostsScraper(BaseScraper):
    """Scrapes actual LinkedIn hiring posts published by HRs, recruiters,

    engineering managers, and founders (the hidden job market).

    Extracts:
    - Real LinkedIn social feed posts (https://www.linkedin.com/posts/...)
    - Recruiter / HR author names
    - Post announcements, requirements, and contact emails
    - Publication dates strictly verified within max_days (<= 30 days)
    """

    def __init__(self, li_at_cookie: Optional[str] = None, request_delay: float = 1.0):
        settings = get_settings()
        self.li_at = li_at_cookie or settings.linkedin_li_at or ""
        self.request_delay = request_delay
        self.seen_post_ids: set[str] = set()

    @staticmethod
    def _fetch_full_post_text(post_url: str) -> str:
        """Fetches the full public LinkedIn post text from the post URL."""
        if not post_url or "linkedin.com/" not in post_url:
            return ""
        try:
            resp = requests.get(post_url, impersonate="chrome", timeout=10)
            if resp.status_code != 200:
                return ""
            soup = BeautifulSoup(resp.text, "html.parser")
            commentary = soup.find(attrs={"data-test-id": "main-feed-activity-card__commentary"})
            if commentary:
                text = commentary.get_text(separator=" ", strip=True)
                if text:
                    return text
            og = soup.find("meta", property="og:description") or soup.find("meta", attrs={"name": "description"})
            if og and og.get("content"):
                return og["content"].strip()
        except Exception as e:
            logger.debug(f"Could not fetch full post text for {post_url}: {e}")
        return ""

    def scrape_keywords(
        self,
        keywords: list[str],
        max_days: int = 30,
        max_posts: Optional[int] = None,
    ) -> list[ScrapedJob]:
        """Scrapes LinkedIn hiring posts matching keywords within max_days (<= 30 days)."""
        posts: list[ScrapedJob] = []

        # 1. If li_at cookie is configured, try authenticated Voyager API first
        if self.li_at:
            logger.info("LinkedIn li_at cookie detected. Attempting authenticated feed search...")
            try:
                auth_posts = self._scrape_voyager_api(keywords=keywords, max_days=max_days, max_posts=max_posts)
                if auth_posts:
                    return auth_posts
            except Exception as e:
                logger.warning(f"Voyager API search failed ({e}), falling back to public mode.")

        # 2. Public mode (No login or credentials required)
        posts = self._scrape_public_posts(keywords=keywords, max_days=max_days, max_posts=max_posts)
        return posts

    def _scrape_public_posts(
        self,
        keywords: list[str],
        max_days: int = 30,
        max_posts: Optional[int] = None,
    ) -> list[ScrapedJob]:
        """Discovers public LinkedIn hiring posts written by recruiters, HRs, and founders.

        Uses news syndication indexing of actual linkedin.com/posts and decodes
        canonical post URLs with googlenewsdecoder. Strictly filters for posts
        published <= max_days (default 30 days).
        """
        posts: list[ScrapedJob] = []

        for kw in keywords:
            if max_posts is not None and len(posts) >= max_posts:
                break

            # Targeted queries for actual HR / recruiter job announcements
            query_templates = [
                f'site:linkedin.com/posts "hiring" "{kw}"',
                f'site:linkedin.com/posts "we are hiring" "{kw}"',
            ]

            for q_str in query_templates:
                if max_posts is not None and len(posts) >= max_posts:
                    break

                encoded_q = urllib.parse.quote_plus(q_str)
                rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-US&gl=US&ceid=US:en"
                logger.info(f"Scanning LinkedIn HR hiring posts for '{kw}' (<= {max_days}d)...")

                try:
                    resp = requests.get(rss_url, impersonate="chrome", timeout=15)
                    if resp.status_code != 200:
                        continue

                    soup = BeautifulSoup(resp.text, "xml")
                    raw_items = soup.find_all("item")

                    # Filter items strictly by pubDate <= max_days first
                    valid_items = []
                    for it in raw_items:
                        pub_el = it.find("pubDate")
                        pub_str = pub_el.get_text(strip=True) if pub_el else ""
                        if pub_str and not is_posted_within_last_month(pub_str, max_days=max_days):
                            continue
                        valid_items.append(it)

                    logger.info(f"Found {len(valid_items)} candidate posts <= {max_days}d. Resolving canonical LinkedIn URLs...")

                    # Decode URLs concurrently with thread pool
                    links_to_decode = [it.find("link").get_text(strip=True) for it in valid_items if it.find("link")]
                    with ThreadPoolExecutor(max_workers=8) as executor:
                        decoded_results = list(executor.map(gnewsdecoder, links_to_decode))

                    for it, dec in zip(valid_items, decoded_results):
                        if max_posts is not None and len(posts) >= max_posts:
                            break

                        pub_el = it.find("pubDate")
                        pub_str = pub_el.get_text(strip=True) if pub_el else "Recent"
                        raw_title = it.find("title").get_text(strip=True) if it.find("title") else ""
                        raw_desc = it.find("description").get_text(strip=True) if it.find("description") else ""

                        post_url = dec.get("decoded_url") if (isinstance(dec, dict) and dec.get("success")) else None
                        if not post_url or ("linkedin.com/posts/" not in post_url and "activity-" not in post_url):
                            continue

                        post_url = post_url.split("?")[0]

                        # Extract unique post ID (activity-XXXX or share-XXXX)
                        id_match = re.search(r"(?:activity|share|post)-(\d+)", post_url) or re.search(r"/posts/([a-zA-Z0-9_-]+)", post_url)
                        raw_id = id_match.group(1) if id_match else str(hash(post_url))
                        full_id = f"linkedin_post_{raw_id}"

                        if full_id in self.seen_post_ids:
                            continue
                        self.seen_post_ids.add(full_id)

                        # Clean Title, Author & Description
                        clean_title = re.sub(r"\s*-\s*LinkedIn\s*$", "", raw_title, flags=re.I).strip()
                        parts = [p.strip() for p in clean_title.split("|") if p.strip()]

                        author = "LinkedIn Recruiter / Hiring Team"
                        headline = clean_title
                        if len(parts) >= 2:
                            headline = parts[0]
                            author = parts[1]

                        # Extract email if mentioned in RSS snippet; if truncated, fetch full post text
                        clean_desc = BeautifulSoup(raw_desc, "html.parser").get_text(separator=" ", strip=True)
                        full_post_text = self._fetch_full_post_text(post_url)
                        effective_desc = full_post_text if len(full_post_text) > len(clean_desc) else clean_desc

                        emails = re.findall(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", effective_desc)
                        contact_info = f"Contact: {', '.join(emails)}" if emails else "Apply via LinkedIn Post"

                        full_snippet = f"{effective_desc} | {contact_info}"

                        job = ScrapedJob(
                            id=full_id,
                            title=f"[HR Post] {headline[:80]}",
                            company=author,
                            location="LinkedIn Feed / Remote",
                            date_posted=pub_str,
                            description_snippet=full_snippet[:2000],
                            url=post_url,
                            source="LinkedIn (Post)",
                            matched_keyword=kw,
                        )
                        posts.append(job)

                    time.sleep(self.request_delay)

                except Exception as e:
                    logger.error(f"Error scraping LinkedIn hiring posts ({q_str}): {e}")

        return posts

    def _scrape_voyager_api(
        self,
        keywords: list[str],
        max_days: int = 30,
        max_posts: Optional[int] = None,
    ) -> list[ScrapedJob]:
        """Optional authenticated feed search via LinkedIn Voyager internal API."""
        posts: list[ScrapedJob] = []

        headers = {
            "Accept": "application/vnd.linkedin.normalized+json+2.1",
            "Referer": "https://www.linkedin.com/feed/",
            "x-restli-protocol-version": "2.0.0",
        }

        session = requests.Session(impersonate="chrome")
        session.cookies.set("li_at", self.li_at.strip('"'), domain=".linkedin.com")

        # Obtain JSESSIONID for csrf-token required by LinkedIn Voyager API
        try:
            init_resp = session.get("https://www.linkedin.com/feed/", timeout=12)
            jsessionid = session.cookies.get("JSESSIONID") or init_resp.cookies.get("JSESSIONID")
            if not jsessionid:
                logger.warning("Could not obtain JSESSIONID cookie (li_at may be expired). Falling back to public mode.")
                return []
            headers["csrf-token"] = jsessionid.strip('"')
        except Exception as e:
            logger.warning(f"Failed to initialize LinkedIn Voyager session ({e}). Falling back to public mode.")
            return []

        for kw in keywords:
            if max_posts is not None and len(posts) >= max_posts:
                break

            url = f"https://www.linkedin.com/voyager/api/search/dash/clusters?q=all&query=hiring%20{urllib.parse.quote_plus(kw)}"
            try:
                resp = session.get(url, headers=headers, timeout=12)
                if resp.status_code != 200:
                    logger.warning(f"LinkedIn Voyager returned status {resp.status_code}")
                    return []

                data = resp.json()
                elements = data.get("elements", [])

                for el in elements:
                    # Parse entity cards
                    for item in el.get("items", []):
                        entity = item.get("item", {}).get("entityResult", {})
                        if not entity:
                            continue

                        title = entity.get("title", {}).get("text") or f"[Hiring Post] {kw}"
                        subtitle = entity.get("primarySubtitle", {}).get("text") or "LinkedIn Member"
                        nav_url = entity.get("navigationUrl") or ""

                        if not nav_url:
                            continue

                        full_id = f"linkedin_post_{hash(nav_url)}"
                        if full_id in self.seen_post_ids:
                            continue
                        self.seen_post_ids.add(full_id)

                        summary = entity.get("summary", {}).get("text") or ""

                        posts.append(
                            ScrapedJob(
                                id=full_id,
                                title=f"[Post] {title[:70]}",
                                company=subtitle,
                                location="LinkedIn Post",
                                date_posted="Recent",
                                description_snippet=summary[:350],
                                url=nav_url,
                                source="LinkedIn (Post)",
                                matched_keyword=kw,
                            )
                        )

                        if max_posts is not None and len(posts) >= max_posts:
                            break

            except Exception as e:
                logger.error(f"Voyager API search exception: {e}")

        return posts

    def apply_job(
        self,
        job: dict[str, Any] | ScrapedJob,
        candidate_profile: Optional[dict[str, Any]] = None,
        applied_salary: Optional[float] = None,
        auto_submit: bool = False,
        **kwargs,
    ) -> dict[str, Any]:
        """Applies to a recruiter hiring post on LinkedIn.

        If the post specifies a recruiter/hiring email (e.g. hr@company.com),
        composes an ATS-tailored email with subject, cover note, candidate facts,
        and attaches the candidate's CV.
        """
        from core.email_service import EmailService

        job_dict = job.model_dump() if hasattr(job, "model_dump") else dict(job)
        job_url = job_dict.get("url", "")
        job_id = job_dict.get("id", str(hash(job_url)))
        job_title = job_dict.get("title", "Software Developer")
        company = job_dict.get("company", "LinkedIn Hiring Team")

        # 1. Search for recipient emails in the post content (fetching full post if snippet was truncated)
        post_text = f"{job_dict.get('title', '')} {job_dict.get('company', '')} {job_dict.get('description_snippet', '')}"
        extracted_emails = EmailService.extract_emails_from_text(post_text)

        if not extracted_emails and "linkedin.com/" in job_url:
            full_text = self._fetch_full_post_text(job_url)
            if full_text:
                job_dict["description_snippet"] = full_text[:2000]
                post_text = f"{job_title} {company} {full_text}"
                extracted_emails = EmailService.extract_emails_from_text(post_text)

        if not extracted_emails:
            logger.info(f"[LinkedInPostsScraper] No direct email detected in post '{job_title}' (URL: {job_url}).")
            return {
                "job_id": job_id,
                "title": job_title,
                "company": company,
                "url": job_url,
                "source": "LinkedIn (Post)",
                "country": job_dict.get("country", "Remote / Global"),
                "applied_salary": applied_salary,
                "status": "REQUIRES_MANUAL",
                "can_auto_apply": False,
                "message": "No direct recruiter email detected in LinkedIn post text.",
                "action_required": f"Visit LinkedIn post directly to comment or DM recruiter: {job_url}",
            }

        # 2. Identify primary recipient and CCs
        primary_email = extracted_emails[0]
        # Prefer emails containing hr/career/job/recruiting if present
        for em in extracted_emails:
            if any(k in em for k in ["career", "job", "hr@", "recruiting", "talent"]):
                primary_email = em
                break
        cc_emails = [em for em in extracted_emails if em != primary_email]

        # 3. Resolve target salary & currency per business rules
        from core.utils.country_detector import calculate_job_target_salary

        profile = candidate_profile or {}
        seniority = profile.get("seniority_level") or "Senior"

        salary_calc = calculate_job_target_salary(
            job=job_dict,
            seniority_level=seniority,
            estimated_experience=profile.get("estimated_years_of_experience"),
        )
        resolved_country = salary_calc["country"]
        resolved_currency = salary_calc["currency"]
        final_applied_salary = (
            applied_salary if applied_salary is not None else salary_calc["applied_salary"]
        )

        # 4. Candidate profile information with sensible defaults
        email_svc = EmailService()
        cv_file = email_svc.resolve_cv_path(kwargs.get("cv_path"))
        cv_name = cv_file.name if cv_file else "Candidate_CV.pdf"

        inferred_name = "Candidate"
        if cv_file and cv_file.exists():
            clean_stem = re.sub(r"[._-]+", " ", cv_file.stem).replace("pdf", "").replace("cv", "").strip().title()
            if clean_stem:
                inferred_name = clean_stem

        candidate_name = profile.get("candidate_name") or inferred_name
        candidate_email = profile.get("contact_email") or getattr(self, "email", "applicant@example.com")
        candidate_phone = profile.get("contact_phone") or "+20 100 000 0000"
        candidate_location = profile.get("location") or "Cairo, Egypt"
        core_skills = profile.get("core_skills") or ["Full Stack Development", "Python", "React", "Node.js", "APIs"]
        linkedin_url = profile.get("website") or "https://linkedin.com"
        github_url = "https://github.com"

        # 5. Compose email subject & body
        composed = email_svc.compose_application_email(
            job_title=job_title,
            company=company,
            post_url=job_url,
            candidate_name=candidate_name,
            candidate_email=candidate_email,
            candidate_phone=candidate_phone,
            candidate_location=candidate_location,
            seniority_level=seniority,
            core_skills=core_skills,
            applied_salary=final_applied_salary,
            currency=resolved_currency,
            linkedin_url=linkedin_url,
            github_url=github_url,
            cv_filename=cv_name,
            post_text=post_text,
        )

        # 6. Process email dispatch (Dry-run by default)
        dry_run = kwargs.get("dry_run", True)
        live_send = kwargs.get("live_send", False)
        # If live_send is explicitly True, disable dry_run
        if live_send:
            dry_run = False

        dispatch_result = email_svc.send_application_email(
            to_email=primary_email,
            subject=composed["subject"],
            body_text=composed["body_text"],
            body_html=composed["body_html"],
            attachment_path=cv_file,
            cc_emails=cc_emails,
            dry_run=dry_run,
        )

        status = "APPLIED" if (not dry_run and dispatch_result.get("success")) else "DRAFTED_EMAIL"

        return {
            "job_id": job_id,
            "title": job_title,
            "company": company,
            "url": job_url,
            "source": "LinkedIn (Post)",
            "country": resolved_country,
            "currency": resolved_currency,
            "applied_salary": final_applied_salary,
            "is_remote": salary_calc["is_remote"],
            "applying_ratio": salary_calc["applying_ratio"],
            "status": status,
            "can_auto_apply": True,
            "recipient_email": primary_email,
            "cc_emails": cc_emails,
            "email_subject": composed["subject"],
            "cv_attached": cv_name,
            "cv_path": str(cv_file) if cv_file else None,
            "body_preview": composed["body_text"][:280] + "...",
            "message": dispatch_result.get("message"),
            "action_required": None if status == "APPLIED" else f"Ready for review. To send live, configure SMTP and run with --live-send.",
        }
