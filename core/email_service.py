import email.utils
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

    def __init__(self, settings: Optional[Settings] = None, dry_run: Optional[bool] = None):
        self.settings = settings or get_settings()
        # Dry-run is True by default for safety
        self.dry_run = dry_run if dry_run is not None else getattr(self.settings, "email_dry_run", True)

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
    ) -> dict[str, str]:
        """Generates a professional email subject, plain text body, and HTML body."""
        clean_title = re.sub(r"^\[HR Post\]\s*", "", job_title).strip()
        clean_title = re.sub(r"^[🚀🚨📢🔥✨]\s*", "", clean_title).strip()
        # Truncate title in subject if excessively long
        subject_title = clean_title if len(clean_title) <= 50 else f"{clean_title[:47]}..."

        subject = f"Application for {subject_title} - {candidate_name} ({seniority_level})"

        top_skills_str = ", ".join(core_skills[:5]) if core_skills else "Python, Full-Stack Development, APIs"

        salary_note = ""
        if applied_salary and currency:
            salary_note = f"\n• Targeted Compensation Expectation: {applied_salary:,.0f} {currency}"

        links_section = ""
        if linkedin_url:
            links_section += f"\n• LinkedIn: {linkedin_url}"
        if github_url:
            links_section += f"\n• GitHub: {github_url}"

        body_text = f"""Dear Hiring Team / Recruiter,

I hope this email finds you well.

I came across your LinkedIn hiring post regarding the {clean_title} role at {company}, and I am writing to submit my application.

With my background as a {seniority_level} Software Engineer specializing in {top_skills_str}, I am confident in my ability to immediately add value to your engineering team.

Key Highlights of My Experience:
• Core Expertise: {top_skills_str}
• Proven track record of architecting, deploying, and maintaining scalable web applications and APIs.
• Strong experience working in cross-functional, agile, and distributed engineering environments.{salary_note}

I have attached my updated CV ({cv_filename}) for your review. I would welcome the opportunity to discuss how my skill set aligns with your requirements.

Thank you for your time and consideration.

Best regards,

{candidate_name}
{candidate_phone}
{candidate_email}
{candidate_location}{links_section}
"""

        body_html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #1f2937; line-height: 1.6; font-size: 15px; }}
    .container {{ max-width: 650px; margin: 0 auto; padding: 20px; }}
    .header {{ font-size: 17px; font-weight: bold; color: #111827; margin-bottom: 16px; }}
    .highlights {{ background-color: #f3f4f6; border-left: 4px solid #3b82f6; padding: 12px 18px; margin: 16px 0; border-radius: 4px; }}
    .highlights ul {{ margin: 0; padding-left: 20px; }}
    .footer {{ margin-top: 24px; padding-top: 16px; border-top: 1px solid #e5e7eb; color: #4b5563; }}
  </style>
</head>
<body>
  <div class="container">
    <p>Dear Hiring Team / Recruiter,</p>
    <p>I hope this email finds you well.</p>
    <p>I came across your LinkedIn hiring post regarding the <strong>{clean_title}</strong> role at <strong>{company}</strong>, and I am writing to submit my application.</p>
    <div class="highlights">
      <strong>Key Highlights of My Experience:</strong>
      <ul>
        <li><strong>Core Tech Stack:</strong> {top_skills_str}</li>
        <li><strong>Engineering Impact:</strong> Proven experience designing, building, and delivering scalable, high-performance web applications and robust APIs.</li>
        <li><strong>Collaborative Delivery:</strong> Track record of thriving in collaborative, cross-functional and remote engineering teams.</li>
      </ul>
    </div>
    <p>I have attached my updated CV (<strong>{cv_filename}</strong>) for your review. I would welcome the opportunity to discuss how my background and technical capabilities can contribute to your engineering objectives.</p>
    <p>Thank you very much for your time and consideration.</p>
    <div class="footer">
      <strong>{candidate_name}</strong><br>
      {candidate_phone} &bull; <a href="mailto:{candidate_email}">{candidate_email}</a><br>
      {candidate_location}
      {"<br><a href='" + linkedin_url + "'>LinkedIn Profile</a>" if linkedin_url else ""}
      {" &bull; <a href='" + github_url + "'>GitHub</a>" if github_url else ""}
    </div>
  </div>
</body>
</html>
"""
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
    ) -> dict[str, Any]:
        """Sends or dry-runs an application email with CV attachment.

        In dry-run mode (default), prepares the entire MIME package and validates paths
        without transmitting network packets.
        """
        is_dry_run = dry_run if dry_run is not None else self.dry_run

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
