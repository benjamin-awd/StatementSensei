# ruff: noqa: INP001  (standalone CI script, not part of a package)
"""
Smoke test for the deployed Streamlit app.

Checks, in order:
1. (optional) the About page reports ``--expected-version`` or ``--expected-build``, polling until it does.
   Streamlit Community Cloud redeploys on its own after a push to main and has no
   deploy API, so the live page is the only signal that a release is served.
2. ``/healthz`` returns 200.
3. The app loads without an error page.
4. Uploading the example statement renders a transactions table.

Streamlit Community Cloud puts idle apps to sleep, and a push doesn't wake them, so a sleeping
app is woken up first.

Streamlit renders pages in the browser over a websocket, so the checks drive a real
browser rather than fetching HTML. Failures are printed as GitHub Actions ``::error::``
annotations and exit non-zero.
"""

import argparse
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import FrameLocator, Page, sync_playwright

DEFAULT_APP_URL = "https://statementsensei.streamlit.app"
EXAMPLE_STATEMENT = Path("docs/example_statement.pdf")
LOAD_TIMEOUT_MS = 60_000
RENDER_WAIT_MS = 5_000
WAKE_TIMEOUT_SECONDS = 300
HTTP_OK = 200
VERSION_PATTERN = re.compile(r"StatementSensei v(\S+)")
BUILD_PATTERN = re.compile(r"Build ([0-9a-f]{40})")


class SmokeTestError(Exception):
    """A check failed."""


def log(message: str) -> None:
    sys.stdout.write(f"{message}\n")
    sys.stdout.flush()


def app_root(page: Page) -> Page | FrameLocator:
    """Return the element tree the Streamlit app lives in; Streamlit Cloud wraps it in an iframe."""
    if page.locator("iframe").count():
        return page.frame_locator("iframe").first
    return page


def page_text(page: Page) -> str:
    """Concatenate the visible text of every frame, so wrapped and unwrapped apps read the same."""
    texts = []
    for frame in page.frames:
        try:
            texts.append(frame.locator("body").inner_text())
        except PlaywrightError:
            continue
    return "\n".join(texts)


def badge_alts(page: Page) -> str:
    """Concatenate the alt text of every image in every frame; the About page badges carry the versions."""
    alts = []
    for frame in page.frames:
        try:
            alts.extend(a or "" for a in frame.locator("img").evaluate_all("els => els.map(e => e.alt)"))
        except PlaywrightError:
            continue
    return "\n".join(alts)


def wake_if_asleep(page: Page) -> None:
    button = page.get_by_test_id("wakeup-button-viewer")
    if not button.count():
        return
    log("App is asleep, waking it up")
    button.click()
    deadline = time.monotonic() + WAKE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        page.wait_for_timeout(RENDER_WAIT_MS)
        if app_root(page).locator('[data-testid="stApp"]').count():
            log("App is awake")
            return
    msg = f"App did not wake up within {WAKE_TIMEOUT_SECONDS} seconds"
    raise SmokeTestError(msg)


def wait_for_deploy(  # noqa: PLR0913
    page: Page, app_url: str, expected: str, pattern: re.Pattern, timeout_minutes: float, poll_seconds: float
) -> None:
    """Poll the About page until the version or build matched by ``pattern`` is the expected one."""
    deadline = time.monotonic() + timeout_minutes * 60
    seen = "nothing yet"
    while time.monotonic() < deadline:
        try:
            page.goto(f"{app_url}/about", timeout=LOAD_TIMEOUT_MS)
            page.wait_for_timeout(RENDER_WAIT_MS)
            wake_if_asleep(page)
            match = pattern.search(f"{badge_alts(page)}\n{page_text(page)}")
            seen = match.group(1) if match else "no match on the page"
            if seen == expected:
                log(f"Deployed: {expected}")
                return
        except PlaywrightError as err:
            seen = f"load error: {str(err).splitlines()[0]}"
        log(f"Waiting for {expected}, saw {seen}")
        time.sleep(poll_seconds)
    msg = f"{expected} was not deployed within {timeout_minutes:g} minutes (last saw {seen})"
    raise SmokeTestError(msg)


def check_health(page: Page, app_url: str) -> None:
    response = page.request.get(f"{app_url}/healthz", timeout=LOAD_TIMEOUT_MS)
    if response.status != HTTP_OK:
        msg = f"Health check failed with status {response.status}"
        raise SmokeTestError(msg)
    log(f"Health check passed (HTTP {response.status})")


def check_app_loads(page: Page, app_url: str) -> None:
    page.goto(f"{app_url}/", timeout=LOAD_TIMEOUT_MS)
    page.wait_for_timeout(RENDER_WAIT_MS)
    wake_if_asleep(page)
    body = page.locator("body").inner_text()
    if "Error" in body:
        raise SmokeTestError(body.strip())
    log("App loads successfully")


def check_statement_processes(page: Page) -> None:
    root = app_root(page)
    file_input = root.locator('[data-testid="stFileUploader"] input[type="file"]')
    file_input.wait_for(state="attached", timeout=LOAD_TIMEOUT_MS)
    file_input.set_input_files(EXAMPLE_STATEMENT)
    log("Uploaded example statement")

    root.locator('[data-testid="stDataFrame"], table').first.wait_for(state="visible", timeout=LOAD_TIMEOUT_MS)
    log("Statement processed successfully")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--app-url", default=DEFAULT_APP_URL)
    parser.add_argument("--expected-version", default="", help='wait for this version first, e.g. "v0.10.6"')
    parser.add_argument("--expected-build", default="", help="wait for this commit SHA first (dev deploys only)")
    parser.add_argument("--version-timeout-minutes", type=float, default=20)
    parser.add_argument("--poll-seconds", type=float, default=30)
    args = parser.parse_args()

    app_url = args.app_url.rstrip("/")
    expected = args.expected_version.removeprefix("v")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        try:
            for value, pattern in ((expected, VERSION_PATTERN), (args.expected_build, BUILD_PATTERN)):
                if value:
                    wait_for_deploy(page, app_url, value, pattern, args.version_timeout_minutes, args.poll_seconds)
            check_health(page, app_url)
            check_app_loads(page, app_url)
            check_statement_processes(page)
        except (SmokeTestError, PlaywrightError) as err:
            log(f"::error::{err}")
            return 1
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
