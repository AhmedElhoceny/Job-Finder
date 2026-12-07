import email.utils
import imaplib
import logging
import mimetypes
import re
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Optional

from config.settings import Settings, get_settings

logger = logging.getLogger(__name__)

# Regular expression for matching valid email addresses in post text
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")


class EmailService:
    """Manages composing and delivering job application emails with CV attachments.

    Features:
    - Safety First: Dry-Run mode enabled by default (no emails sent over network unless explicitly enabled).
    - ATS-Optimized Email Generation: Professional subject line, role-tailored body, candidate facts.
    - Automatic CV Attachment: Automatically locates candidate PDF/DOCX from data/.
    - Multi-part MIME messages: Clean text and responsive HTML versions.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        dry_run: Optional[bool] = None,
    ):
        self.settings = settings or get_settings()
        # Dry-run is True by default for safety
        self.dry_run = dry_run if dry_run is not None else getattr(self.settings, "email_dry_run", True)
        self._gmail_sent_cache: dict[str, bool] = {}

    @staticmethod
    def _find_sent_mailbox(imap: imaplib.IMAP4_SSL) -> list[str]:
        """Returns candidate Sent mailbox names, prioritizing the folder flagged with \\Sent."""
        candidates: list[str] = []
        try:
            typ, mailboxes = imap.list()
            if typ == "OK" and mailboxes:
                for raw in mailboxes:
                    line = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
                    m = re.match(r'\(([^)]*)\)\s+"[^"]*"\s+(.+)$', line.strip())
                    if m:
                        flags, name = m.group(1), m.group(2).strip()
                        if "\\Sent" in flags:
                            if not (name.startswith('"') and name.endswith('"')):
                                name = f'"{name}"'
                            candidates.append(name)
        except Exception as e:
            logger.debug(f"Could not list IMAP mailboxes: {e}")

        for fallback in ('"[Gmail]/Sent Mail"', '"[Google Mail]/Sent Mail"', '"Sent"'):
            if fallback not in candidates:
                candidates.append(fallback)
        return candidates

    def has_previous_email_in_gmail(self, to_email: str) -> bool:
        """Checks Gmail Sent Mail via IMAP to see if an email was already sent to `to_email`."""
        normalized_to = (to_email or "").strip().lower()
        if not normalized_to:
            return False

        if normalized_to in self._gmail_sent_cache:
            return self._gmail_sent_cache[normalized_to]

        smtp_user = getattr(self.settings, "smtp_user", "")
        smtp_password = getattr(self.settings, "smtp_password", "")
        if not smtp_user or not smtp_password:
            logger.debug("Gmail IMAP check skipped: SMTP_USER / SMTP_PASSWORD not configured.")
            return False

        imap_host = getattr(self.settings, "imap_host", "imap.gmail.com") or "imap.gmail.com"
        imap_port = getattr(self.settings, "imap_port", 993) or 993

        imap: Optional[imaplib.IMAP4_SSL] = None
        try:
            imap = imaplib.IMAP4_SSL(imap_host, imap_port, timeout=15)
            imap.login(smtp_user, smtp_password)

            sent_selected = False
            for folder in self._find_sent_mailbox(imap):
                try:
                    typ, _ = imap.select(folder, readonly=True)
                    if typ == "OK":
                        sent_selected = True
                        break
                except Exception:
                    continue

            if not sent_selected:
                logger.warning("Could not select Gmail Sent Mail folder for duplicate check.")
                return False

            typ, data = imap.search(None, "TO", f'"{normalized_to}"')
            found = bool(typ == "OK" and data and data[0] and data[0].strip())
            self._gmail_sent_cache[normalized_to] = found
            return found
        except Exception as e:
            logger.warning(f"Gmail IMAP duplicate check failed for '{to_email}': {e}")
            return False
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:
                    pass

    @staticmethod
    def extract_emails_from_text(text: str) -> list[str]:
        """Extracts and deduplicates all email addresses found within a text string."""
        if not text:
            return []
        matches = EMAIL_REGEX.findall(text)
        # Deduplicate while preserving order, lowercase
        seen: set[str] = set()
        cleaned: list[str] = []
        for m in matches:
            low = m.lower().strip(".,;:()")
            # Filter out non-email artifacts or image extensions like @2x.png
            if low not in seen and not low.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                seen.add(low)
                cleaned.append(low)
        return cleaned

    @staticmethod
    def extract_subject_from_text(text: str) -> Optional[str]:
        """Extracts an explicitly requested email subject from a job post, if present."""
        if not text:
            return None

        patterns = [
            r'(?:mention|put|write|use|include)\s+["“\']([^"”\'\n]{2,100})["”\']\s+(?:in|as)\s+(?:the\s+)?subject',
            r'(?:email\s+)?subject(?:\s+line)?\s*(?::|-|=|\bas\b)\s*["“\']([^"”\'\n]{2,100})["”\']',
            r'(?:email\s+)?subject(?:\s+line)?\s*(?::|=)\s*([^\n|.;]{2,100})',
        ]
        for pattern in patterns:
            m = re.search(pattern, text, flags=re.IGNORECASE)
            if m:
                val = m.group(1).strip().strip('"\'“”.,;:')
                if val and not val.lower().startswith("to "):
                    return val
        return None

    def resolve_cv_path(self, explicit_path: Optional[str | Path] = None) -> Optional[Path]:
        """Finds the candidate's CV document (PDF or DOCX)."""
        if explicit_path:
            p = Path(explicit_path)
            if p.exists():
                return p

        # Check project data directory
        data_dir = self.settings.base_dir / "data"
        if data_dir.exists():
            # 1. Prioritize any PDF named with 'CV' or similar
            cv_pdfs = [p for p in data_dir.glob("*.pdf") if "cv" in p.name.lower()]
            if cv_pdfs:
                return cv_pdfs[0]

            # 2. Any PDF
            all_pdfs = list(data_dir.glob("*.pdf"))
            if all_pdfs:
                return all_pdfs[0]

            # 3. Any Word doc
            all_docx = list(data_dir.glob("*.docx"))
            if all_docx:
                return all_docx[0]

        return None

    def compose_application_email(
        self,
        job_title: str,
        company: str,
        post_url: str,
        candidate_name: str,
        candidate_email: str,
        candidate_phone: str,
        candidate_location: str,
        seniority_level: str,
        core_skills: list[str],
        applied_salary: Optional[float] = None,
        currency: Optional[str] = None,
        linkedin_url: Optional[str] = None,
        github_url: Optional[str] = None,
        cv_filename: str = "Adel_Salah_CV.pdf",
        post_text: Optional[str] = None,
    ) -> dict[str, str]:
        """Generates a professional email subject, plain text body, and HTML body."""
        clean_title = re.sub(r"^\[HR Post\]\s*", "", job_title).strip()
        clean_title = re.sub(r"^[🚀🚨📢🔥✨]\s*", "", clean_title).strip()

        requested_subject = self.extract_subject_from_text(post_text or "")
        subject = requested_subject if requested_subject else clean_title

        is_generic_company = not company or company.strip().lower() in {
            "linkedin recruiter / hiring team",
            "unknown employer",
            "linkedin",
        }
        role_phrase = f"the {clean_title} role" if is_generic_company else f"the {clean_title} role at {company}"

        salary_line = ""
        if applied_salary and currency:
            salary_line = f"\nExpected salary: {applied_salary:,.0f} {currency}/month."

        links = [u for u in (linkedin_url, github_url) if u]
        links_line = f"\n{' | '.join(links)}" if links else ""

        body_text = f"""Hi,

I saw your LinkedIn post about {role_phrase} and would like to apply.

My CV ({cv_filename}) is attached.{salary_line}

Thanks,
{candidate_name}
{candidate_phone} | {candidate_email}{links_line}"""

        links_html = " | ".join(
            f'<a href="{u}">{"LinkedIn" if "linkedin" in u.lower() else "GitHub" if "github" in u.lower() else u}</a>'
            for u in links
        )
        salary_html = f"<p>Expected salary: {applied_salary:,.0f} {currency}/month.</p>" if (applied_salary and currency) else ""
        links_html_block = f"<br>{links_html}" if links_html else ""

        body_html = f"""<div style="font-family: Arial, sans-serif; font-size: 14px; color: #222; line-height: 1.5;">
  <p>Hi,</p>
  <p>I saw your LinkedIn post about {role_phrase} and would like to apply.</p>
  <p>My CV ({cv_filename}) is attached.</p>
  {salary_html}
  <p>Thanks,<br>
  {candidate_name}<br>
  {candidate_phone} | <a href="mailto:{candidate_email}">{candidate_email}</a>{links_html_block}</p>
</div>"""

        return {
            "subject": subject,
            "body_text": body_text.strip(),
            "body_html": body_html.strip(),
        }

    def send_application_email(
        self,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: Optional[str] = None,
        attachment_path: Optional[str | Path] = None,
        cc_emails: Optional[list[str]] = None,
        dry_run: Optional[bool] = None,
        check_duplicate: bool = True,
        job_id: str = "",
        job_url: str = "",
    ) -> dict[str, Any]:
        """Sends or dry-runs an application email with CV attachment.

        Checks Gmail Sent Mail to see whether a previous email was already sent to `to_email`
        and skips sending if a duplicate exists.
        In dry-run mode (default), prepares the entire MIME package and validates paths
        without transmitting network packets.
        """
        is_dry_run = dry_run if dry_run is not None else self.dry_run
        normalized_to = (to_email or "").strip().lower()

        if check_duplicate and normalized_to and self.has_previous_email_in_gmail(normalized_to):
            logger.info(
                f"Skipping application email to '{to_email}': a previous email already exists in Gmail Sent Mail."
            )
            return {
                "success": False,
                "skipped": True,
                "duplicate": True,
                "dry_run": is_dry_run,
                "status": "SKIPPED",
                "recipient": to_email,
                "cc": cc_emails or [],
                "subject": subject,
                "message": f"Skipped: a previous email to {to_email} already exists in Gmail Sent Mail.",
            }

        from_email = self.settings.smtp_from_email or self.settings.smtp_user or "applicant@example.com"
        from_name = getattr(self.settings, "smtp_from_name", "Job Applicant") or "Job Applicant"

        # 1. Build MIME Multipart Message
        msg = MIMEMultipart("mixed")
        msg["From"] = f"{from_name} <{from_email}>"
        msg["To"] = to_email
        msg["Subject"] = subject
        msg["Date"] = email.utils.formatdate(localtime=True)

        if cc_emails:
            msg["Cc"] = ", ".join(cc_emails)

        # 2. Attach Body (Text & HTML alternatives)
        body_part = MIMEMultipart("alternative")
        body_part.attach(MIMEText(body_text, "plain", "utf-8"))
        if body_html:
            body_part.attach(MIMEText(body_html, "html", "utf-8"))
        msg.attach(body_part)

        # 3. Attach CV document if available
        attached_file_name = None
        attached_size_bytes = 0

        cv_file = Path(attachment_path) if attachment_path else self.resolve_cv_path()
        if cv_file and cv_file.exists():
            try:
                attached_file_name = cv_file.name
                file_bytes = cv_file.read_bytes()
                attached_size_bytes = len(file_bytes)

                mime_type, _ = mimetypes.guess_type(str(cv_file))
                maintype, subtype = (mime_type or "application/pdf").split("/", 1)

                part = MIMEApplication(file_bytes, _subtype=subtype)
                part.add_header("Content-Disposition", "attachment", filename=cv_file.name)
                msg.attach(part)
                logger.info(f"Attached CV document: {cv_file.name} ({attached_size_bytes:,} bytes)")
            except Exception as e:
                logger.warning(f"Could not attach CV file {cv_file}: {e}")

        # 4. Check Dry-Run Mode
        if is_dry_run:
            logger.info(
                f"[DRY-RUN] Prepared application email for '{to_email}'. "
                f"Subject: '{subject}', Attachment: '{attached_file_name}' ({attached_size_bytes} bytes). "
                f"No network packets sent."
            )
            return {
                "success": True,
                "dry_run": True,
                "status": "DRAFTED_EMAIL",
                "recipient": to_email,
                "cc": cc_emails or [],
                "subject": subject,
                "attached_file": attached_file_name,
                "attachment_path": str(cv_file) if cv_file else None,
                "attached_size_bytes": attached_size_bytes,
                "body_preview": body_text[:300] + "...",
                "message": f"Email successfully composed in DRY-RUN mode for {to_email}. CV attached: {attached_file_name}.",
            }

        # 5. Live Send via SMTP
        if not self.settings.smtp_user or not self.settings.smtp_password:
            return {
                "success": False,
                "dry_run": False,
                "status": "ERROR",
                "recipient": to_email,
                "message": "SMTP credentials (SMTP_USER / SMTP_PASSWORD) not configured in .env",
            }

        try:
            recipients = [to_email] + (cc_emails or [])
            logger.info(f"Connecting to SMTP server {self.settings.smtp_host}:{self.settings.smtp_port}...")

            with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=20) as server:
                if self.settings.smtp_use_tls:
                    server.starttls()
                server.login(self.settings.smtp_user, self.settings.smtp_password)
                server.sendmail(from_email, recipients, msg.as_string())

            if normalized_to:
                self._gmail_sent_cache[normalized_to] = True

            logger.info(f"Successfully delivered email to {to_email} via SMTP!")
            return {
                "success": True,
                "dry_run": False,
                "status": "APPLIED",
                "recipient": to_email,
                "cc": cc_emails or [],
                "subject": subject,
                "attached_file": attached_file_name,
                "message": f"Application email successfully sent to {to_email} with CV {attached_file_name}.",
            }

        except Exception as e:
            logger.error(f"Failed to send email to {to_email}: {e}")
            return {
                "success": False,
                "dry_run": False,
                "status": "ERROR",
                "recipient": to_email,
                "message": f"SMTP delivery failure: {e}",
            }
