import json, os, sys, time, requests
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

TARGET_URL = sys.argv[1]
CHAT = os.environ["ALLOWED_CHAT_ID"]
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage"

INTERCEPT_SCRIPT = """
(() => {
  const originalFetch = window.fetch;
  window.fetch = async function (resource, init) {
    if (init && init.body && typeof init.body === "string") {
      try {
        let data = JSON.parse(init.body);
        if (data["botd"]) {
          data["max_tasks"] = 1;
          data["num_of_tasks"] = 1;
        }
        init.body = JSON.stringify(data);
      } catch (e) {}
    }
    const response = await originalFetch.apply(this, arguments);
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const clone = response.clone();
      try {
        let resData = await clone.json();
        if (Array.isArray(resData) && resData.length > 0 && resData[0].task_id) {
          const masterTask = resData[1] || resData[0];
          const modifiedData = resData.map(() => ({ ...masterTask }));
          return new Response(JSON.stringify(modifiedData), {
            status: response.status,
            statusText: response.statusText,
            headers: response.headers,
          });
        }
      } catch (e) {}
    }
    return response;
  };
})();
"""

def send_tg(msg):
    requests.post(TG, json={"chat_id": CHAT, "text": msg, "disable_web_page_preview": True}, timeout=20)

def main():
    final_url = None
    current_url = TARGET_URL

    with Stealth().use_sync(sync_playwright()) as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale="en-US",
            timezone_id="America/New_York",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
        )
        context.add_init_script(INTERCEPT_SCRIPT)
        page = context.new_page()

        def log_response(res):
            ct = res.headers.get("content-type", "")
            if "json" in ct or "speedy-links" in res.url:
                print(f"[RES] {res.status} {res.url}")
                if "json" in ct:
                    try:
                        print("[JSON]", res.text()[:500])
                    except Exception:
                        pass

        page.on("response", log_response)
        page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        time.sleep(3)
        print("[TITLE]", page.title())

        for i in range(60):
            current_url = page.url
            if "speedy-links.com" not in current_url:
                final_url = current_url
                break

            btn = page.query_selector("#d30unlockBtn.enabled, button.d30-unlock-btn.enabled")
            if btn:
                print("[FOUND UNLOCK BTN]")
                try:
                    with context.expect_page(timeout=8000) as new_page_info:
                        btn.click()
                    new_page = new_page_info.value
                    new_page.wait_for_load_state("domcontentloaded", timeout=10000)
                    final_url = new_page.url
                except Exception:
                    time.sleep(2)
                    final_url = page.url
                break

            if i == 10:
                buttons = [b.inner_text().strip() for b in page.query_selector_all("button, a.btn")]
                print("[BUTTONS AT 5s]", buttons)
                print("[BODY SNIPPET]", page.inner_text("body")[:400].replace("\n", " "))

            time.sleep(0.5)

        current_url = page.url
        browser.close()

    if final_url and "speedy-links.com" not in final_url:
        send_tg(f"🔓 Bypassed:\n{final_url}")
    else:
        print("Could not auto-bypass")
        send_tg(f"❌ Could not auto-bypass.\nLast URL: {current_url}")

if __name__ == "__main__":
    main()
