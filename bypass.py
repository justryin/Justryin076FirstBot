import base64, json, os, sys, time, requests
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

TARGET_URL = sys.argv[1]
CHAT = os.environ["ALLOWED_CHAT_ID"]
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage"

os.makedirs("forensics", exist_ok=True)
LOG_LINES = []

def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line)
    LOG_LINES.append(line)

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
            log(f"TG status: {r.status_code}")
            return
        except Exception as e:
            log(f"TG retry {attempt + 1}: {e}")
            time.sleep(2)

def main():
    state = {"r": None, "ws_url": None, "tc_json": None}
    TASK_SELECTOR = "[data-task], [data-d30task], .d31-task-item"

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

        page = context.new_page()
        page.on("popup", lambda popup: (log(f"POPUP: {popup.url}"), popup.close()))

        def on_ws(ws):
            state["ws_url"] = ws.url
            log(f"WS OPEN: {ws.url}")
            ws.on("framereceived", lambda payload: (
                log(f"WS RECV: {str(payload)[:160]}"),
                state.update({"r": str(payload)[2:]}) if str(payload).startswith("r:") else None
            ))

        page.on("websocket", on_ws)

        def on_res(res):
            if any(k in res.url for k in ("/tc", "/st", "/td", "/p?", "speedy-links", "onsultingco", "captcha")):
                log(f"RES {res.status}: {res.url}")
                if "/tc" in res.url and res.status == 200:
                    try:
                        state["tc_json"] = res.json()
                        log(f"TC items: {len(state['tc_json'])}")
                    except Exception as e:
                        log(f"TC parse err: {e}")

        page.on("response", on_res)

        try:
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            log(f"GOTO note: {e}")

        # Wait up to 35s for either 30.js or 31.js task elements
        tasks = []
        for _ in range(70):
            tasks = page.query_selector_all(TASK_SELECTOR)
            if tasks:
                break
            time.sleep(0.5)

        log(f"Tasks found: {len(tasks)}")
        with open("forensics/01_before_click.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        page.screenshot(path="forensics/01_before_click.png", full_page=False)

        for idx, t in enumerate(tasks):
            try:
                t.click(timeout=5000)
                log(f"Task {idx} clicked")
                time.sleep(1.5)
                for b in page.query_selector_all("button"):
                    if b.is_visible() and b.inner_text().strip() in ("×", "Close"):
                        b.click(force=True)
            except Exception as e:
                log(f"Task {idx} err: {str(e).splitlines()[0]}")

        # Inspect & interact with the Task 4 captcha iframe (iframe.jjfyuls)
        time.sleep(3)
        for frame in page.frames:
            if "captcha" in frame.url or "nerventualken" in frame.url:
                log(f"CAPTCHA FRAME URL: {frame.url}")
                try:
                    html_dump = frame.content()
                    with open("forensics/captcha_frame.html", "w", encoding="utf-8") as f:
                        f.write(html_dump)
                    log(f"CAPTCHA FRAME HTML: {html_dump[:1000]}")
                    btn = frame.query_selector("input[type='checkbox'], button, [role='checkbox'], #checkbox, .checkbox")
                    if btn:
                        log("Clicking captcha element inside iframe...")
                        btn.click(force=True)
                except Exception as e:
                    log(f"Captcha frame err: {e}")

        max_wait = 200
        if isinstance(state["tc_json"], list) and state["tc_json"]:
            ac = max((int(item.get("auto_complete_seconds") or 0) for item in state["tc_json"]), default=0)
            if ac > 0:
                max_wait = min(ac + 25, 260)

        log(f"Waiting up to {max_wait}s for WS r:")
        for _ in range(max_wait * 2):
            if state["r"]:
                break
            time.sleep(0.5)

        progress = page.evaluate("() => document.querySelector('#d30progressCount, .d31-progress-counter')?.innerText")
        log(f"Progress: {progress}")
        with open("forensics/02_final.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        page.screenshot(path="forensics/02_final.png", full_page=False)

        final_link = decode_r(state["r"]) if state["r"] else None
        log(f"Decoded R: {final_link}")
        browser.close()

    with open("forensics/events.log", "w", encoding="utf-8") as f:
        f.write("\n".join(LOG_LINES))

    if final_link and final_link.startswith("http"):
        send_tg(f"🔓 Unwrapped Link:\n{final_link}", add_resolve_btn=True)
    else:
        send_tg(f"❌ Could not auto-bypass (artifacts saved):\n{TARGET_URL}")

if __name__ == "__main__":
    main()
