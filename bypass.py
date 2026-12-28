import base64, json, os, sys, time, requests
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

TARGET_URL = sys.argv[1]
CHAT = os.environ["ALLOWED_CHAT_ID"]
TG = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage"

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
    state = {"r": None, "ws_url": None, "tc_json": None}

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
        page.on("popup", lambda popup: (print("[POPUP]", popup.url), popup.close()))

        def on_ws(ws):
            state["ws_url"] = ws.url
            print("[WS OPEN]", ws.url)
            ws.on("framereceived", lambda payload: (
                print("[WS RECV]", str(payload)[:160]),
                state.update({"r": str(payload)[2:]}) if str(payload).startswith("r:") else None
            ))

        page.on("websocket", on_ws)

        def on_res(res):
            if "/tc" in res.url and res.status == 200:
                try:
                    state["tc_json"] = res.json()
                    print("[TC COUNT]", len(state["tc_json"]))
                except Exception:
                    pass

        page.on("response", on_res)

        try:
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            print("[GOTO NOTE]", e)

        # Wait up to 30s for [data-d30task] elements
        tasks = []
        for _ in range(60):
            tasks = page.query_selector_all("[data-d30task]")
            if tasks:
                break
            time.sleep(0.5)

        print(f"[D30TASKS FOUND] {len(tasks)}")

        # Click each [data-d30task] row and confirm any task modal button that opens
        for idx, t in enumerate(tasks):
            try:
                t.click(timeout=5000)
                print(f"[TASK {idx} CLICKED]")
                time.sleep(1.5)
                # If EARLY_TASK_MODAL popped up, click its visible action button (skip disabled #d30unlockBtn)
                for b in page.query_selector_all("#d30root button:not(#d30unlockBtn)"):
                    if b.is_visible():
                        txt = b.inner_text().strip()
                        if txt:
                            print(f"[MODAL BTN CLICK] {txt}")
                            b.click(force=True)
                            time.sleep(1)
            except Exception as e:
                print(f"[TASK {idx} ERR]", str(e).splitlines()[0])

        # Determine max wait from auto_complete_seconds in /tc (180s + 20s buffer)
        max_wait = 200
        if isinstance(state["tc_json"], list) and state["tc_json"]:
            ac = max((int(item.get("auto_complete_seconds") or 0) for item in state["tc_json"]), default=0)
            if ac > 0:
                max_wait = min(ac + 25, 260)

        print(f"[WAITING UP TO {max_wait}s FOR WS R:]")
        for _ in range(max_wait * 2):
            if state["r"]:
                break
            time.sleep(0.5)

        print("[PROGRESS]", page.evaluate("() => document.querySelector('#d30progressCount')?.innerText"))
        final_link = decode_r(state["r"]) if state["r"] else None
        print("[DECODED R]", final_link)
        browser.close()

    if final_link and final_link.startswith("http"):
        send_tg(f"🔓 Unwrapped Link:\n{final_link}", add_resolve_btn=True)
    else:
        send_tg(f"❌ Could not auto-bypass after {max_wait}s:\n{TARGET_URL}")

if __name__ == "__main__":
    main()
