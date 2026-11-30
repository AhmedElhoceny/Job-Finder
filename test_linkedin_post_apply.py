import argparse
import json
import re
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

# UTF-8 terminal encoding fix for Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from config.settings import get_settings
from core.email_service import EmailService
from core.utils.company_filter import is_company_blacklisted
from core.utils.country_detector import (
    calculate_country_salary_data,
    calculate_job_target_salary,
    resolve_job_country,
)
from scrapers.linkedin_posts_scraper import LinkedInPostsScraper

console = Console()


def main():
    parser = argparse.ArgumentParser(
        description="Test LinkedIn Recruiter Post Email Generation & Application Workflow"
    )
    parser.add_argument(
        "--live-send",
        action="store_true",
        help="Actually send real emails via SMTP (requires valid SMTP credentials in .env). Default is SAFE DRY-RUN.",
    )
    parser.add_argument(
        "--max-posts",
        type=int,
        default=5,
        help="Maximum number of LinkedIn posts with emails to process (default: 5)",
    )
    parser.add_argument(
        "--jobs-file",
        type=str,
        default="data/discovered_jobs.json",
        help="Path to discovered jobs JSON (default: data/discovered_jobs.json)",
    )
    args = parser.parse_args()

    settings = get_settings()

    console.print(
        Panel.fit(
            "[bold cyan]LinkedIn Post Email Application Test & Preview[/bold cyan]\n"
            f"Execution Mode: {'[bold red]LIVE SMTP SEND[/bold red]' if args.live_send else '[bold green]SAFE DRY-RUN (Preview Only - No Emails Sent)[/bold green]'}\n"
            f"SMTP Configured: {'[green]YES[/green]' if (settings.smtp_user and settings.smtp_password) else '[yellow]NO (Dry-run only)[/yellow]'}\n"
            f"Default Sender: [cyan]{settings.smtp_from_name} <{settings.smtp_from_email or 'not-configured'}>[/cyan]",
            border_style="cyan",
        )
    )

    # 1. Load candidate CV and profile
    email_svc = EmailService(dry_run=not args.live_send)
    cv_path = email_svc.resolve_cv_path()

    inferred_name = "Candidate"
    if cv_path and cv_path.exists():
        console.print(f"[bold green]✓ Candidate CV Document Found:[/bold green] [white]{cv_path.name}[/white] ([dim]{cv_path.resolve()}[/dim])\n")
        # Extract candidate name from CV filename
        clean_stem = re.sub(r"[._-]+", " ", cv_path.stem).replace("pdf", "").replace("cv", "").strip().title()
        if clean_stem:
            inferred_name = clean_stem
    else:
        console.print("[bold yellow]! Candidate CV not found in data/. Defaulting to placeholder attachment.[/bold yellow]\n")

    # Load cached profile facts if available
    profile_data: dict = {}
    profile_file = Path("data/cv_profile.json")
    if profile_file.exists():
        try:
            profile_data = json.loads(profile_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    resolved_name = (
        profile_data.get("candidate_name")
        or (settings.smtp_from_name if settings.smtp_from_name and settings.smtp_from_name != "Adel Salah" else None)
        or inferred_name
    )

    candidate_profile = {
        "candidate_name": resolved_name,
        "contact_email": profile_data.get("contact_email") or settings.smtp_from_email or "applicant@example.com",
        "contact_phone": profile_data.get("contact_phone") or "+20 100 000 0000",
        "location": profile_data.get("location") or "Cairo, Egypt",
        "seniority_level": profile_data.get("seniority_level") or "Senior",
        "core_skills": profile_data.get("core_skills") or ["Full Stack Development", "Python", "React", "Node.js", "APIs", "SQL"],
        "website": profile_data.get("website") or "https://linkedin.com",
    }

    # 2. Load discovered jobs and filter for LinkedIn posts
    jobs_path = Path(args.jobs_file)
    if not jobs_path.exists():
        console.print(f"[bold red]Jobs file not found: {jobs_path.resolve()}[/bold red]")
        sys.exit(1)

    try:
        all_jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
    except Exception as e:
        console.print(f"[bold red]Failed to read {jobs_path}: {e}[/bold red]")
        sys.exit(1)

    linkedin_posts = [j for j in all_jobs if "post" in (j.get("source") or "").lower()]
    if settings.blacklisted_companies:
        linkedin_posts = [j for j in linkedin_posts if not is_company_blacklisted(j)]
    console.print(f"[cyan]Loaded [bold white]{len(all_jobs)}[/bold white] total jobs. Found [bold white]{len(linkedin_posts)}[/bold white] LinkedIn hiring posts.[/cyan]")

    # 3. Find posts that have recruiter email addresses
    posts_with_emails = []
    for post in linkedin_posts:
        content = f"{post.get('title', '')} {post.get('company', '')} {post.get('description_snippet', '')}"
        emails = EmailService.extract_emails_from_text(content)
        if emails:
            posts_with_emails.append((post, emails))

    console.print(f"[bold green]Discovered {len(posts_with_emails)} LinkedIn posts containing direct recruiter emails![/bold green]\n")

    if not posts_with_emails:
        console.print("[yellow]No LinkedIn posts with email addresses found.[/yellow]")
        sys.exit(0)

    # 4. Summary Table of matching posts
    summary_table = Table(title="LinkedIn Hiring Posts with Extracted Emails", border_style="cyan")
    summary_table.add_column("#", width=3, style="dim")
    summary_table.add_column("Recruiter / Hiring Email", style="bold green", max_width=30)
    summary_table.add_column("Job Title", style="bold white", max_width=35)
    summary_table.add_column("Country", style="cyan", width=16)
    summary_table.add_column("Type", style="magenta", width=8)
    summary_table.add_column("Applied Salary", style="bold yellow", justify="right")

    scraper = LinkedInPostsScraper()
    preview_records = []

    for idx, (post, emails) in enumerate(posts_with_emails[:args.max_posts], 1):
        sal_calc = calculate_job_target_salary(
            job=post,
            seniority_level=candidate_profile["seniority_level"],
        )
        applied_salary = sal_calc["applied_salary"]
        currency = sal_calc["currency"]
        ratio_pct = int(sal_calc["applying_ratio"] * 100)
        sal_str = f"{applied_salary:,.0f} {currency} ({ratio_pct}%)"

        clean_title = post.get("title", "").replace("[HR Post]", "").strip()
        summary_table.add_row(
            str(idx),
            ", ".join(emails),
            clean_title[:35],
            sal_calc["country"],
            "Remote" if sal_calc["is_remote"] else "Onsite",
            sal_str,
        )

    console.print(summary_table)
    console.print()

    # 5. Process and Preview Emails
    for idx, (post, emails) in enumerate(posts_with_emails[:args.max_posts], 1):
        sal_calc = calculate_job_target_salary(
            job=post,
            seniority_level=candidate_profile["seniority_level"],
        )
        applied_salary = sal_calc["applied_salary"]
        currency = sal_calc["currency"]
        ratio_pct = int(sal_calc["applying_ratio"] * 100)

        # Run application through LinkedInPostsScraper
        app_result = scraper.apply_job(
            job=post,
            candidate_profile=candidate_profile,
            applied_salary=applied_salary,
            dry_run=not args.live_send,
            live_send=args.live_send,
            cv_path=cv_path,
        )
        preview_records.append(app_result)

        # Render rich preview panel
        work_type_badge = "[bold cyan]Remote (60% Rate in USD)[/bold cyan]" if sal_calc["is_remote"] else "[bold green]Onsite/Hybrid[/bold green]"
        panel_content = (
            f"[bold]To:[/bold] [green]{app_result.get('recipient_email')}[/green]\n"
            f"[bold]CC:[/bold] {', '.join(app_result.get('cc_emails', [])) or 'None'}\n"
            f"[bold]Subject:[/bold] [bold white]{app_result.get('email_subject')}[/bold white]\n"
            f"[bold]Attachment:[/bold] [bold cyan]{app_result.get('cv_attached')}[/bold cyan] ([dim]{app_result.get('cv_path')}[/dim])\n"
            f"[bold]Country & Work Type:[/bold] {sal_calc['country']} ({work_type_badge})\n"
            f"[bold]Target Application Salary ({ratio_pct}%):[/bold] [yellow]{applied_salary:,.0f} {currency}[/yellow] ({sal_calc['period']})\n"
            f"[bold]Status:[/bold] [{'green' if app_result.get('status') == 'APPLIED' else 'cyan'}]{app_result.get('status')}[/{'green' if app_result.get('status') == 'APPLIED' else 'cyan'}]\n"
            f"[dim]{app_result.get('message')}[/dim]\n\n"
            "[bold underline]Body Preview:[/bold underline]\n"
            f"{app_result.get('body_preview')}"
        )

        console.print(
            Panel(
                panel_content,
                title=f"[bold magenta]Email Application #{idx}: {post.get('title')[:45]}[/bold magenta]",
                border_style="magenta",
            )
        )

    # 6. Save preview output
    preview_out = Path("data/linkedin_email_applications_preview.json")
    preview_out.write_text(json.dumps(preview_records, indent=2, ensure_ascii=False), encoding="utf-8")

    console.print(
        f"\n[bold green]✓ Done! Previewed {len(preview_records)} application emails.[/bold green]\n"
        f"• Saved preview JSON to: [bold cyan]{preview_out}[/bold cyan]\n"
        "• [bold green]Safe Mode:[/bold green] No real emails were dispatched (DRY-RUN mode).\n"
        "• To test live email delivery in the future: configure SMTP credentials in [bold cyan].env[/bold cyan] and run:\n"
        "  [yellow]python test_linkedin_post_apply.py --live-send[/yellow]\n"
    )


if __name__ == "__main__":
    main()
