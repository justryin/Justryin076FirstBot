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

        # Block popups/new tabs from opening ads when clicking tasks
        context.on("page", lambda p_new: p_new.close())

        page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        time.sleep(3)

        # Click any initial "UNLOCK CONTENT" button if present before #d30root loads
        init_btn = page.query_selector("button:not(#d30unlockBtn)")
        if init_btn:
            print("[CLICKING INITIAL BUTTON]", init_btn.inner_text().strip())
            try:
                init_btn.click(force=True)
                time.sleep(2)
            except Exception as e:
                print("[INIT BTN ERR]", e)

        clicked = False
        for i in range(90):
            r_val = page.evaluate("() => window.__CAPTURED_R__")
            if r_val:
                final_url = decode_r(r_val)
                print("[DECODED WS R]", final_url)
                break

            if not clicked:
                tasks = page.query_selector_all('#d30root [data-task]')
                if tasks:
                    print(f"[CLICKING {len(tasks)} TASKS]")
                    for t in tasks:
                        try:
                            t.click(force=True)
                            time.sleep(0.5)
                        except Exception:
                            pass
                    clicked = True
                elif i == 6:
                    print("[D30ROOT HTML]", page.evaluate("() => document.querySelector('#d30root')?.innerHTML?.slice(0, 600) || 'NO_D30ROOT'"))

            btn = page.query_selector("#d30unlockBtn.enabled, button.d30-unlock-btn.enabled")
            if btn:
                print("[UNLOCK BTN ENABLED]")
                try:
                    btn.click()
                    time.sleep(2)
                except Exception:
                    pass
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
