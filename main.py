from playwright.sync_api import sync_playwright, Page
import subprocess
import os
import 


def startUp():
    chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    temp_dir = os.path.join(os.environ.get("TEMP", r"C:\Temp"), "chrome_dev_session")

    cmd = [
        chrome_path,
        "--remote-debugging-port=9222",
        f"--user-data-dir={temp_dir}"
    ]

    # Launch Chrome as a background process without blocking Python
    subprocess.Popen(cmd)
    print("Chrome launched on port 9222.")

def login(page: Page):
    page.goto()

if __name__ == "__main__":
    startUp()

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://localhost:9222")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()

        page.goto("https://sheridanworks.sheridancollege.ca/login.htm")
        print("Connected! Title:", page.title())

        page.get_by_role("link", name="Student / Alumni").first.click()

        page.get_by_role("textbox").fill("akoo@sheridancollege.ca")

        page.get_by_role("button", name="Next").first.click()

        page.get_by_role("textbox").fill("akoo@sheridancollege.ca")



