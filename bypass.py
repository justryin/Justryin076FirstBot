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
      window.__WS_LOG__.push("MSG: " + String(event.data));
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

def send_tg(msg, add_resolve_btn=False):
    payload = {"chat_id": CHAT, "text": msg, "disable_web_page_preview": True}
    if add_resolve_btn:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": "🔄 Resolve This Link", "callback_data": "byp|0"}]
            ]
        }
    for attempt in range(3):
        try:
            r = requests.post(TG, json=payload, timeout=20)
            print("[TG STATUS]", r.status_code)
            return
        except Exception as e:
            print(f"[TG RETRY {attempt + 1}]", e)
            time.sleep(2)

def main():
    extracted_url = None
    start_url = TARGET_URL

    # Resolve any initial 301/302 redirect (e.g. best-links.org -> speedy-links.com)
    try:
        r = requests.head(start_url, allow_redirects=True, timeout=15)
        if r.url and r.url.startswith("http"):
            start_url = r.url
            print("[RESOLVED REDIRECT]", start_url)
    except Exception as e:
        print("[HEAD NOTE]", e)

    with Stealth().use_sync(sync_playwright()) as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale="en-US",
            timezone_id="America/New_York",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
        )
        context.add_init_script(WS_HOOK_SCRIPT)

        page = context.new_page()
        page.on("popup", lambda popup: popup.close())

        page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
        time.sleep(3)
        print("[LOADED]", page.url, "|", page.title())

        # 1. Check if it's a direct wrapper (e.g. window.conf_rew.link)
        conf_link = page.evaluate("() => window.conf_rew && window.conf_rew.link")
        print("[CONF_REW]", conf_link)
        if conf_link and conf_link != start_url and conf_link != TARGET_URL:
            extracted_url = conf_link
        else:
            # 2. Otherwise click tasks and wait up to 45s for WebSocket r: link
            tasks = page.query_selector_all('[data-task]')
            print(f"[TASKS FOUND] {len(tasks)}")
            for t in tasks:
                try:
                    t.click(force=True)
                    time.sleep(0.5)
                    modal_btn = page.query_selector("body > div:last-child button:not([aria-label='Close'])")
                    if modal_btn and modal_btn.is_visible():
                        modal_btn.click(force=True)
                        time.sleep(0.5)
                except Exception:
                    pass

            for _ in range(90):
                r_val = page.evaluate("() => window.__CAPTURED_R__")
                if r_val:
                    extracted_url = decode_r(r_val)
                    print("[DECODED R]", extracted_url)
                    break
                time.sleep(0.5)

        print("[WS LOG]", page.evaluate("() => window.__WS_LOG__"))
        browser.close()

    if extracted_url and extracted_url.startswith("http"):
        send_tg(f"🔓 Unwrapped Link:\n{extracted_url}", add_resolve_btn=True)
    else:
        send_tg(f"❌ Could not unwrap:\n{TARGET_URL}")

if __name__ == "__main__":
    main()
