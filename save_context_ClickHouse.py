
from pathlib import Path
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
AUTH_FILE = BASE_DIR / "auth_state.json"

LOGIN_URL = "https://analytics-studio-us.internal.netomi.com/auth/login"


def save_auth_state(context):
    AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    context.storage_state(path=str(AUTH_FILE))

    if not AUTH_FILE.exists() or AUTH_FILE.stat().st_size == 0:
        raise RuntimeError(f"Authentication state was not saved to {AUTH_FILE}")

    print(f"Authentication state saved to: {AUTH_FILE.resolve()}")


with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()

    try:
        page.goto(LOGIN_URL, wait_until="domcontentloaded")

        print("Complete SSO login within 90 seconds...")
        page.wait_for_timeout(90000)

        # Saving the authenticated context is sufficient; a deep analytics page is
        # not required for this purpose and may fail while the page is still loading.
        save_auth_state(context)
        print(f"Current URL: {page.url}")
    finally:
        try:
            save_auth_state(context)
        except Exception as exc:
            print(f"Warning: unable to confirm auth state on shutdown: {exc}")
        finally:
            browser.close()
