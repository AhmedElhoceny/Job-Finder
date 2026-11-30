import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from rich.console import Console
from rich.panel import Panel

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console()

PROFILE_DIR = Path(__file__).resolve().parent / "data" / "linkedin_browser_profile"
AUTH_STATE_PATH = Path(__file__).resolve().parent / "data" / "linkedin_auth.json"


def main():
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    AUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    console.print(
        Panel.fit(
            "[bold cyan]LinkedIn Persistent Session Setup[/bold cyan]\n"
            "1. A Chromium window will open to LinkedIn.\n"
            "2. Log in to your account (complete 2FA/CAPTCHA if prompted).\n"
            "3. Once your LinkedIn feed loads, the session will be saved automatically.",
            border_style="cyan",
        )
    )

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 850},
            args=["--disable-blink-features=AutomationControlled"],
        )

        page = context.pages[0] if context.pages else context.new_page()
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")

        console.print("[yellow]Waiting for LinkedIn login (up to 5 minutes)...[/yellow]")
        logged_in = False
        deadline = time.time() + 300

        while time.time() < deadline:
            cookies = context.cookies("https://www.linkedin.com")
            has_li_at = any(c.get("name") == "li_at" and c.get("value") for c in cookies)
            current_url = page.url.lower()

            if has_li_at and ("/feed" in current_url or "/jobs" in current_url or "/mynetwork" in current_url):
                logged_in = True
                break
            time.sleep(1.5)

        if logged_in:
            context.storage_state(path=str(AUTH_STATE_PATH))
            console.print(
                f"\n[bold green]✓ LinkedIn session saved successfully![/bold green]\n"
                f"• Persistent profile: [cyan]{PROFILE_DIR}[/cyan]\n"
                f"• Storage state JSON: [cyan]{AUTH_STATE_PATH}[/cyan]\n"
            )
        else:
            console.print("\n[bold red]Timed out waiting for LinkedIn login.[/bold red]")

        context.close()


if __name__ == "__main__":
    main()
