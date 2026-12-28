import base64, os, sys, time, requests
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

TARGET_URL = sys.argv[1]
CHAT = os.environ["ALLOWED_CHAT_ID"]
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage"

WS_HOOK_SCRIPT = """
(() => {
  window.__CAPTURED_R__ = null;
  window.__WS_URL__ = null;
  window.__WS_LOG__ = [];
  const OrigWS = window.WebSocket;
  window.WebSocket = function(url, protocols) {
    window.__WS_URL__ = url;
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

        try:
            page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            print("[GOTO NOTE]", e)

        print("[LOADED]", page.url, "|", page.title())

        # Wait up to 45s for [data-task] elements to render (clicking UNLOCK CONTENT at 5s if needed)
        tasks = []
        for i in range(90):
            tasks = page.query_selector_all('[data-task]')
            if tasks:
                break
            if i == 10:
                init_btn = page.query_selector("button:not(#d30unlockBtn)")
                if init_btn:
                    print("[CLICKING INIT BTN]", init_btn.inner_text().strip())
                    try:
                        init_btn.click(force=True)
                    except Exception:
                        pass
            time.sleep(0.5)
          
        print(f"[TASKS FOUND] {len(tasks)}")
        if tasks:
            try:
                tasks[0].click(force=True)
            except Exception:
                pass
            time.sleep(2)

        # Extract WebSocket host + uid/cat pairs and log /st beacon responses
        ws_url = page.evaluate("() => window.__WS_URL__")
        if ws_url:
            parsed = urlparse(ws_url)
            qs = parse_qs(parsed.query)
            uids = qs.get("uid", [""])[0].split(",")
            cats = qs.get("cat", [""])[0].split(",")
            base_http = f"https://{parsed.netloc}"
            st_urls = [f"{base_http}/st?uid={u}&tid={c}" for u, c in zip(uids, cats) if u and c]
            print("[FIRING /ST BEACONS]", st_urls)
            statuses = page.evaluate(
                """async (urls) => {
                    const out = [];
                    for (const u of urls) {
                        try {
                            const r = await fetch(u, { credentials: 'include' });
                            out.push(r.status + ' ' + (await r.text()).slice(0, 60));
                        } catch (e) {
                            out.push('ERR ' + e.message);
                        }
                    }
                    return out;
                }""",
                st_urls,
            )
            print("[ST RESPONSES]", statuses)

        # Wait up to 45s for WebSocket r:<encoded_url>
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
