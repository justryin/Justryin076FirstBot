import base64, os, sys, time, requests
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

TARGET_URL = sys.argv[1]
CHAT = os.environ["ALLOWED_CHAT_ID"]
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage"

WS_HOOK_SCRIPT = """
(() => {
  window.__CAPTURED_R__ = null;
  window.__WS_LOG__ = [];
  const OrigWS = window.WebSocket;
  window.WebSocket = function(url, protocols) {
    window.__WS_LOG__.push("OPEN: " + url);
    const ws = protocols ? new OrigWS(url, protocols) : new OrigWS(url);
    ws.addEventListener("message", (event) => {
      window.__WS_LOG__.push("MSG: " + String(event.data).slice(0, 120));
      if (typeof event.data === "string" && event.data.startsWith("r:")) {
        window.__CAPTURED_R__ = event.data.slice(2);
      }
    });
    return ws;
  };
  window.WebSocket.prototype = OrigWS.prototype;
})();
"""

def decode_r(encoded_str):
    raw = base64.b64decode(encoded_str)
    key = raw[:5]
    cipher = raw[5:]
    return bytes([cipher[i] ^ key[i % 5] for i in range(len(cipher))]).decode("utf-8", errors="ignore")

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
        context.add_init_script(WS_HOOK_SCRIPT)
        page = context.new_page()

        popups = []
        context.on("page", lambda p_new: popups.append(p_new))

        page.goto(TARGET_URL, wait_until="networkidle", timeout=30000)
        print("[INITIAL HTML]", page.evaluate("() => document.body.innerHTML.slice(0, 1200)"))

        init_btn = page.query_selector("button, a.btn")
        if init_btn:
            print("[CLICKING INITIAL BUTTON]", init_btn.inner_text().strip())
            init_btn.click(force=True)
            time.sleep(3)
            print("[AFTER CLICK HTML]", page.evaluate("() => document.body.innerHTML.slice(0, 1200)"))
            print("[POPUPS OPENED]", [p_i.url for p_i in popups])

        for i in range(40):
            r_val = page.evaluate("() => window.__CAPTURED_R__")
            if r_val:
                final_url = decode_r(r_val)
                print("[DECODED WS R]", final_url)
                break

            tasks = page.query_selector_all('[data-task], .d30-task, [class*="task"]')
            if tasks and i == 0:
                print(f"[FOUND {len(tasks)} TASK ELEMENTS]")
                for t in tasks:
                    try:
                        t.click(force=True)
                        time.sleep(0.5)
                    except Exception:
                        pass

            btn = page.query_selector("#d30unlockBtn.enabled, button.d30-unlock-btn.enabled")
            if btn:
                btn.click(force=True)
                time.sleep(2)
                if "speedy-links.com" not in page.url:
                    final_url = page.url
                    break

            time.sleep(0.5)

        print("[WS LOG]", page.evaluate("() => window.__WS_LOG__"))
        current_url = page.url
        browser.close()

    if final_url and final_url.startswith("http") and "speedy-links.com" not in final_url:
        send_tg(f"🔓 Bypassed:\n{final_url}")
    else:
        print("Could not auto-bypass. Final URL:", final_url or current_url)
        send_tg(f"❌ Could not auto-bypass.\nLast URL: {final_url or current_url}")

if __name__ == "__main__":
    main()
