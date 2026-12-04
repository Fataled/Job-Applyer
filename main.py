import asyncio
import os
import subprocess
from dotenv import load_dotenv
from geopy.distance import geodesic
from google import genai
from google.genai import types
from google.genai.errors import ServerError
from playwright.async_api import Page, async_playwright
from tenacity import retry, stop_after_attempt, wait_random_exponential, retry_if_exception_type
from pydantic import BaseModel, Field

load_dotenv()


def get_env_tuple(key: str, default: tuple = (), cast_type=float) -> tuple:
    val = os.getenv(key)
    if not val:
        return default
    try:
        return tuple(cast_type(x.strip()) for x in val.split(",") if x.strip())
    except ValueError as e:
        print(f"⚠️ Warning: Could not convert '{key}' to tuple of {cast_type.__name__}: {e}")
        return default


username = os.getenv("SHERIDAN_USERNAME")
password = os.getenv("SHERIDAN_PASSWORD")
addy = get_env_tuple("HOME_ADDY", default=(43.5890, -79.6441))
gemini_key = os.getenv("GEMINI_API_KEY")

client = genai.Client(api_key=gemini_key)

GTA_CITIES = {
    "mississauga": (43.5890, -79.6441),
    "brampton": (43.7315, -79.7624),
    "oakville": (43.4675, -79.6877),
    "milton": (43.5183, -79.8774),
    "toronto": (43.6532, -79.3832),
    "etobicoke": (43.6205, -79.5132),
    "burlington": (43.3255, -79.7990),
    "hamilton": (43.2557, -79.8711),
    "vaughan": (43.8563, -79.5085),
    "markham": (43.8561, -79.3370),
}


class JobAnalysis(BaseModel):
    tech_stack: list[str] = Field(description="Core required tech stack or tools mentioned.")
    match_score: float = Field(
        description="Match score from 1.0 to 10.0 for a CS student focused on AI, Python, and C.")

async def is_cdp_running() -> bool:
    """Checks if Chrome is listening on port 9222 without crashing the event loop."""
    async with async_playwright() as p:
        try:
            browser = await p.chromium.connect_over_cdp("http://localhost:9222", timeout=2000)
            await browser.close()
            return True
        except Exception:
            return False



async def startUp():
    if await is_cdp_running():
        print("✅ Found existing Chrome session on port 9222.")
    else:
        print("🌐 Chrome not detected on port 9222. Launching background process...")
        chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        temp_dir = os.path.join(os.environ.get("TEMP", r"C:\Temp"), "chrome_dev_session")

        cmd = [
            chrome_path,
            "--remote-debugging-port=9222",
            f"--user-data-dir={temp_dir}"
        ]

        subprocess.Popen(cmd)
        print("Chrome launched on port 9222.")

        await asyncio.sleep(2)

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9222")
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = context.pages[0] if context.pages else await context.new_page()

        await login(page)
        await navigate_to_listings(page)
        results = await navigate_all_job_pages(page)
        await roundTwoScouting(page, results)
        return results


@retry(
    retry=retry_if_exception_type(ServerError),
    wait=wait_random_exponential(min=2, max=10),
    stop=stop_after_attempt(5)
)
async def call_gemini_with_retry(prompt: str):
    return await client.aio.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=JobAnalysis,
        ),
    )


async def analyze_job_with_gemini(job_data: dict, semaphore: asyncio.Semaphore):
    async with semaphore:
        prompt = f"""
        Analyze this job posting:
        Title: {job_data['title']}
        Organization: {job_data['organization']}
        City: {job_data['city']}
        """

        try:
            response = await call_gemini_with_retry(prompt)
            print(f"✅ [Gemini] Completed: {job_data['title']}")
            await asyncio.sleep(2.5)
            analysis = JobAnalysis.model_validate_json(response.text)
            return {
                "job": job_data,
                "tech_stack": analysis.tech_stack,
                "match_score": float(analysis.match_score)
            }
        except Exception as e:
            print(f"❌ Failed to analyze {job_data['title']} after retries: {e}")
            await asyncio.sleep(1.5)
            return {
                "job": job_data,
                "tech_stack": [],
                "match_score": 0.0  # Kept numeric to prevent TypeError during > comparisons
            }


async def login(page: Page):
    await page.goto("https://sheridanworks.sheridancollege.ca/login.htm")
    print("Connected! Title:", await page.title())

    student_link = page.get_by_role("link", name="Student / Alumni").first
    if await student_link.is_visible():
        await student_link.click()

    username_input = page.get_by_label("Sign in")
    if await username_input.is_visible():
        await username_input.fill(username)
        await username_input.press("Enter")
    else:
        print("Username step already completed, skipping...")

    password_input = page.get_by_label("Password")
    try:
        await password_input.wait_for(state="visible", timeout=3000)
        await password_input.fill(password)
        await page.get_by_role("button", name="Sign in").click()
    except Exception:
        print("Login step skipped or already authenticated.")

async def navigate_to_listings(page: Page):
    await page.goto("https://sheridanworks.sheridancollege.ca/myAccount/careerservices/postings.htm")
    await page.wait_for_load_state("networkidle")

    view_all_btn = page.get_by_role("button", name="View all available postings")
    if await view_all_btn.is_visible():
        await view_all_btn.click()
        await page.wait_for_load_state("networkidle")


async def navigate_all_job_pages(page: Page):
    gemini_semaphore = asyncio.Semaphore(2)  # Keep API load steady
    all_gemini_tasks = []

    page_num = 1
    next_button = page.get_by_role("link", name="»", exact=True).first
      # Set a limit or loop until 'Next' button is disabled

    while await next_button.is_visible():
        print(f"\n📄 [Scraper] Processing Page {page_num}...")

        # 1. Wait for page table to settle
        await page.wait_for_load_state("networkidle")
        rows = await page.locator("table tbody tr").all()

        # 2. Extract job data from the current page
        raw_jobs = await extract_rows_from_page(rows)
        filtered_jobs = filter_by_distance(raw_jobs)

        # 3. FIRE-AND-FORGET: Dispatch Gemini tasks for this page
        #    Notice we do NOT 'await' the tasks here!
        for job in filtered_jobs:
            task = asyncio.create_task(analyze_job_with_gemini(job, gemini_semaphore))
            all_gemini_tasks.append(task)

        print(f"🚀 Dispatched {len(filtered_jobs)} tasks for Page {page_num}. Moving to next page...")

        # 4. Navigate to Next Page immediately
          # Or your portal's next link locator

        if await next_button.is_visible() and await next_button.is_enabled():
            await next_button.click()
            page_num += 1
        else:
            print(f"Reached the final page! Went though {page_num} pages.")
            break

    # 5. NOW WE WAIT: Once Playwright has scraped all pages, wait for remaining background AI calls
    print(
        f"\n⏳ [Main] All {page_num} pages scraped! Waiting for {len(all_gemini_tasks)} total Gemini calls to complete...")
    all_results = await asyncio.gather(*all_gemini_tasks)

    return all_results

def filter_by_distance(raw_jobs):
    filtered_jobs = []
    for job in raw_jobs:
        city_key = job["city"].strip().lower()

        if city_key in GTA_CITIES:
            coords = GTA_CITIES[city_key]
            dist = geodesic(addy, coords).kilometers
            if dist <= 30:
                job["distance_km"] = round(dist, 2)
                filtered_jobs.append(job)
        else:
            filtered_jobs.append(job)

    return filtered_jobs


async def extract_rows_from_page(rows):
    raw_jobs = []

    for row in rows:
        tds = row.locator("td")
        td_count = await tds.count()

        # Skip header rows, pagination footers, or empty spacer rows
        if td_count < 10:
            continue

        try:
            # Use short 1-second timeouts for inner_text reads to prevent 30s hangs
            job_id = (await tds.nth(3).inner_text(timeout=1000)).strip()
            job_title = (await tds.nth(4).inner_text(timeout=1000)).strip()

            # Safely fetch optional fields—defaults to "N/A" if empty or missing
            org_name = (await tds.nth(5).inner_text(timeout=1000)).strip() if td_count > 5 else "N/A"
            position_type = (await tds.nth(7).inner_text(timeout=1000)).strip() if td_count > 7 else "N/A"
            city = (await tds.nth(9).inner_text(timeout=1000)).strip() if td_count > 9 else "N/A"
            deadline = (await tds.nth(10).inner_text(timeout=1000)).strip() if td_count > 10 else "N/A"

            # Fallback if the inner text itself returned an empty string
            raw_jobs.append({
                "id": job_id or "N/A",
                "title": job_title or "Untitled",
                "organization": org_name or "N/A",
                "position_type": position_type or "N/A",
                "city": city or "Remote",
                "deadline": deadline or "N/A"
            })
        except Exception as e:
            # Skip malformed non-job rows silently without crashing the script
            print(f"⚠️ Skipped non-standard row: {e}")
            continue

    return raw_jobs

async def roundTwoScouting(page: Page, results: list[dict]):
    # Safely filter float scores
    high_match_jobs = [item for item in results if
                       isinstance(item["match_score"], (int, float)) and item["match_score"] > 7.0]

    print(f"\n🎯 Found {len(high_match_jobs)} top-tier job matches (>7.0/10):")
    for item in high_match_jobs:
        tech = ', '.join(item['tech_stack']) if item['tech_stack'] else "None listed"
        print(f"🎯 [{item['match_score']}/10] {item['job']['title']} at {item['job']['organization']}")
        print(f"   Tech Stack: {tech}\n")


if __name__ == "__main__":
    results = asyncio.run(startUp())