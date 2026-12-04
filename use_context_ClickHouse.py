
import csv
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

TARGET_ENDPOINTS = {"/api/charts/module/", "/api/charts/query/"}

BASE_DIR = Path(__file__).resolve().parent
AUTH_FILE = BASE_DIR / "auth_state.json"
OUTPUT_DIR = BASE_DIR / "output" / "clickhouse"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
CSV_FILE = OUTPUT_DIR / "api_response_times.csv"

ANALYTICS_URL = (
    "https://analytics-studio-us.internal.netomi.com/"
    "ai-agent/monitor/insights/analytics/kpi-summary"
)

UL_SELECTOR = "div.analytics-tab-panel-v2 ul"
TAB_SELECTOR = "div.analytics-tab-panel-v2 ul li"

results = []
request_starts = {}

# None means API requests must not be captured.
current_tab = {"name": None}


def is_target_endpoint(url):
    return urlparse(url).path in TARGET_ENDPOINTS


def extract_payload_ids(data):
    """Extract all id and moduleId values recursively from JSON."""
    ids = []

    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in ("id", "moduleid") and value is not None:
                if isinstance(value, (dict, list)):
                    ids.extend(extract_payload_ids(value))
                else:
                    ids.append(f"{key}={value}")
            else:
                ids.extend(extract_payload_ids(value))

    elif isinstance(data, list):
        for item in data:
            ids.extend(extract_payload_ids(item))

    return list(dict.fromkeys(ids))


def get_request_payload(request):
    """Read the request JSON payload when available."""
    try:
        return request.post_data_json
    except (ValueError, TypeError):
        return None


def extract_values(data, target_keys):
    """Extract matching fields recursively from JSON."""
    values = []

    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in target_keys and value is not None:
                if isinstance(value, (dict, list)):
                    rendered = str(value)
                else:
                    rendered = str(value)

                values.append(f"{key}={rendered}")
            else:
                values.extend(extract_values(value, target_keys))

    elif isinstance(data, list):
        for item in data:
            values.extend(extract_values(item, target_keys))

    return list(dict.fromkeys(values))


def on_request(request):
    # Ignore initial page requests until a tab is selected for capture.
    if current_tab["name"] is None:
        return

    if not is_target_endpoint(request.url):
        return

    payload = get_request_payload(request)

    request_starts[request] = {
        "start": time.perf_counter(),
        "tab": current_tab["name"],
        "payload_ids": extract_payload_ids(payload),
        "bot_ids": extract_values(
            payload,
            {"botid", "botids"},
        ),
        "time_range": extract_values(
            payload,
            {
                "timerange",
                "daterange",
                "startdate",
                "enddate",
                "starttime",
                "endtime",
                "fromdate",
                "todate",
                "start",
                "end",
            },
        ),
    }


def on_response(response):
    request = response.request

    if not is_target_endpoint(request.url):
        return

    info = request_starts.pop(request, None)

    if info is None:
        return

    duration_ms = (
        time.perf_counter() - info["start"]
    ) * 1000

    payload_ids = list(info["payload_ids"])
    date_range = "; ".join(info["time_range"])

    try:
        response_payload = response.json()
        payload_ids.extend(extract_payload_ids(response_payload))
        payload_ids = list(dict.fromkeys(payload_ids))
    except (ValueError, TypeError):
        response_payload = None

    row = {
        "Tab": info["tab"],
        "API Endpoint": request.url,
        "Method": request.method,
        "Status Code": response.status,
        "Response Time (ms)": round(duration_ms, 2),
        "Payload IDs": "; ".join(payload_ids),
        "Date Range": date_range,
    }

    results.append(row)

    print(
        f"[{row['Tab']}] {row['Status Code']} "
        f"{row['Response Time (ms)']} ms | "
        f"IDs: {row['Payload IDs'] or 'None found'} | "
        f"{row['API Endpoint']}"
    )


def on_request_failed(request):
    request_starts.pop(request, None)


def wait_for_tab_requests_to_finish(
    page, quiet_seconds=2, timeout_seconds=30
):
    """Wait for matching API requests to finish and then remain quiet."""
    deadline = time.monotonic() + timeout_seconds
    quiet_since = None

    while time.monotonic() < deadline:
        if not request_starts:
            if quiet_since is None:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= quiet_seconds:
                return
        else:
            quiet_since = None

        page.wait_for_timeout(200)

    if request_starts:
        print(
            f"Warning: {len(request_starts)} matching API request(s) "
            "did not finish before timeout."
        )


def click_with_fallback(locator, description, timeout_ms=8000):
    try:
        locator.first.wait_for(state="visible", timeout=timeout_ms)
        locator.first.click()
        return True
    except Exception:
        print(f"Skipping {description}: not visible or not clickable.")
        return False


def set_custom_date_range(page):
    try:
        period_button = page.locator("button.period-selector")
        if period_button.count() == 0:
            print("Date picker selector not found; leaving date range unchanged.")
            return

        if not click_with_fallback(period_button, "period selector"):
            return

        print("Waiting 20 seconds for manual date/time selection...")
        page.wait_for_timeout(20000)

        apply_button = page.locator(
            "button.el-button.el-button--small.is-plain.el-picker-panel__link-btn"
        )
        if apply_button.count() > 0:
            # Start capturing Overview traffic the moment the user confirms the
            # date selection, so the API calls triggered by the OK action are not missed.
            current_tab["name"] = "Overview"
            if click_with_fallback(
                apply_button,
                "date picker apply button",
                timeout_ms=15000,
            ):
                print("Applied the manually selected date range.")
                wait_for_tab_requests_to_finish(
                    page,
                    quiet_seconds=2,
                    timeout_seconds=30,
                )
        else:
            print("Date picker apply button was not visible after the timeout.")

        page.wait_for_timeout(2000)
    except Exception as exc:
        print(f"Date range setup skipped safely: {exc}")


if not AUTH_FILE.exists():
    raise FileNotFoundError(
        f"{AUTH_FILE} not found. Run save_context_ClickHouse.py first."
    )


with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)

    try:
        context = browser.new_context(
            storage_state=str(AUTH_FILE)
        )
        page = context.new_page()

        # Register listeners before navigation.
        page.on("request", on_request)
        page.on("response", on_response)
        page.on("requestfailed", on_request_failed)

        # Initial navigation is deliberately excluded from capture.
        current_tab["name"] = None

        page.goto(
            ANALYTICS_URL,
            wait_until="domcontentloaded"
        )

        print("Waiting for the Analytics tab list to become visible...")

        page.locator(UL_SELECTOR).wait_for(
            state="visible",
            timeout=90000
        )

        page.locator(TAB_SELECTOR).first.wait_for(
            state="visible",
            timeout=30000
        )

        set_custom_date_range(page)

        tabs = page.locator(TAB_SELECTOR)
        tab_count = tabs.count()

        print(f"Found {tab_count} tabs.")

        if tab_count == 0:
            raise RuntimeError("No dashboard tabs were found.")

        # Prefer the real Overview tab explicitly so it is not missed when the
        # default active tab does not align with the visible tab list.
        overview_tab = None
        overview_name = "Overview"

        for index in range(tab_count):
            candidate = tabs.nth(index)
            text = (candidate.inner_text().strip().replace("\n", " ") or "").strip()
            if text.lower() == "overview":
                overview_tab = candidate
                overview_name = text or "Overview"
                break

        if overview_tab is not None:
            print(f"\nClicking Overview tab before capturing requests: {overview_name}")
            current_tab["name"] = overview_name
            overview_tab.click()
        else:
            overview_name = (
                tabs.first.inner_text().strip().replace("\n", " ")
                or "Overview"
            )
            print(f"\nCapturing active tab: {overview_name}")
            current_tab["name"] = overview_name

        page.wait_for_timeout(500)

        wait_for_tab_requests_to_finish(
            page,
            quiet_seconds=3,
            timeout_seconds=60
        )

        # Capture the remaining tabs without re-clicking the Overview tab.
        overview_index = None
        for index in range(tab_count):
            candidate = tabs.nth(index)
            text = (candidate.inner_text().strip().replace("\n", " ") or "").strip()
            if text.lower() == "overview":
                overview_index = index
                break

        for index in range(tab_count):
            tabs = page.locator(TAB_SELECTOR)

            if index >= tabs.count():
                break
            if overview_index is not None and index == overview_index:
                continue

            tab = tabs.nth(index)
            tab_name = (
                tab.inner_text().strip().replace("\n", " ")
                or f"Tab {index + 1}"
            )

            print(
                f"\nClicking tab {index + 1}/{tab_count}: "
                f"{tab_name}"
            )

            current_tab["name"] = tab_name

            tab.click()

            # Allow click-triggered requests to begin.
            page.wait_for_timeout(300)

            wait_for_tab_requests_to_finish(
                page,
                quiet_seconds=3,
                timeout_seconds=60
            )

        # Stop capture before writing the CSV.
        current_tab["name"] = None

        fieldnames = [
            "Tab",
            "API Endpoint",
            "Method",
            "Status Code",
            "Response Time (ms)",
            "Payload IDs",
            "Date Range",
        ]

        with CSV_FILE.open(
            "w", newline="", encoding="utf-8-sig"
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=fieldnames
            )
            writer.writeheader()
            writer.writerows(results)

        print(f"\nTotal tab API responses: {len(results)}")
        print(f"CSV saved to: {CSV_FILE.resolve()}")

    except PlaywrightTimeoutError:
        current_tab["name"] = None

        print(
            "Timed out waiting for the tab list. "
            f"Current URL: {page.url}"
        )

        page.screenshot(
            path="debug_analytics.png",
            full_page=True
        )

        print("Screenshot saved as debug_analytics.png")

    finally:
        current_tab["name"] = None
        browser.close()
