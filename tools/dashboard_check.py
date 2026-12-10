"""Gate 2, the last step: bundles, sources, jobs and events read on the dashboard in a real browser.

Start a run that stays up, then point this at it from a second terminal:

    uv run python tools/gate2_check.py --keep
    VAHAK_CHECK_PASSWORD=... uv run --with playwright python tools/dashboard_check.py \
        http://127.0.0.1:PORT

Playwright needs its Chromium once: `uv run --with playwright playwright install chromium`.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

# A phone and a laptop.
WIDTHS = (390, 1280)


def _click_nav(page, name: str) -> None:
    menu = page.get_by_role("button", name="Open the menu")
    if menu.is_visible():
        menu.click()
    page.get_by_role("link", name=name, exact=True).click()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--email", default="gate2@example.test")
    parser.add_argument("--shots", type=Path, help="save screenshots in this folder")
    args = parser.parse_args()
    password = os.environ.get("VAHAK_CHECK_PASSWORD")
    if not password:
        sys.exit("Set VAHAK_CHECK_PASSWORD to the password the run printed.")

    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in WIDTHS:
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.on("pageerror", lambda error: problems.append(f"script error: {error}"))
            page.on(
                "console",
                lambda message: (
                    problems.append(f"console: {message.text}")
                    if "Content Security Policy" in message.text
                    else None
                ),
            )
            page.goto(args.url)
            page.get_by_label("Email").fill(args.email)
            page.get_by_label("Password").fill(password)
            page.get_by_role("button", name="Sign in").click()
            expect(page.locator("#main")).to_be_visible()
            screens = {
                "Bundles": ["quotes", "hostile"],
                "Sources": ["quotes v1", "hostile v1"],
                "Events": [re.compile(r"bundle added", re.I)],
            }
            for screen, texts in screens.items():
                _click_nav(page, screen)
                for text in texts:
                    expect(page.get_by_text(text).first).to_be_visible()
                spill = page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                )
                if spill > 0:
                    problems.append(f"{screen} at {width}px scrolls sideways by {spill}px")
            _click_nav(page, "Jobs")
            page.get_by_text("3 of 3").wait_for()
            page.locator("tbody tr", has_text="3 of 3").get_by_role("link").first.click()
            page.get_by_role("tab", name=re.compile(r"^Requests")).click()
            expect(page.locator("tbody tr")).to_have_count(3)
            for row in page.locator("tbody tr").all():
                expect(row).to_contain_text("succeeded")
                expect(row).to_contain_text("HTTP 200")
            # Wide tables scroll inside their card. The page itself must not.
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            if overflow > 0:
                problems.append(f"{width}px wide: the page scrolls sideways by {overflow}px")
            if args.shots:
                args.shots.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=args.shots / f"jobs-{width}.png", full_page=True)
            page.get_by_role("tab", name=re.compile(r"^Fetched")).click()
            expect(page.locator("tbody tr")).to_have_count(3)
            page.close()
        browser.close()

    for problem in problems:
        print(problem)
    print("Dashboard check FAILED." if problems else "Dashboard check passed.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
