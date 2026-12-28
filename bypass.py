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

def send_tg(msg):
    for attempt in range(3):
        try:
            requests.post(TG, json={"chat_id": CHAT, "text": msg, "disable_web_page_preview": True}, timeout=20)
            return
        except Exception as e:
            log(f"TG retry {attempt + 1}: {e}")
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

        # Start full Playwright trace (captures every network body, DOM snapshot, and console event)
        context.tracing.start(screenshots=True, snapshots=True, sources=False)

        page = context.new_page()
        page.on("console", lambda msg: log(f"CONSOLE [{msg.type}]: {msg.text}"))
        page.on("pageerror", lambda err: log(f"PAGEERROR: {err}"))
        page.on("popup", lambda popup: (log(f"POPUP OPENED: {popup.url}"), popup.close()))

        def on_ws(ws):
            state["ws_url"] = ws.url
            log(f"WS OPEN: {ws.url}")
            ws.on("framereceived", lambda payload: (
                log(f"WS RECV: {str(payload)}"),
                state.update({"r": str(payload)[2:]}) if str(payload).startswith("r:") else None
            ))
            ws.on("framesent", lambda payload: log(f"WS SENT: {str(payload)}"))
            ws.on("close", lambda: log("WS CLOSED"))

        page.on("websocket", on_ws)

        def on_res(res):
            if any(k in res.url for k in ("/tc", "/st", "/td", "speedy-links", "best-links", "onsultingco")):
                log(f"RES {res.status}: {res.url}")
                if "/tc" in res.url and res.status == 200:
                    try:
                        data = res.json()
                        state["tc_json"] = data
                        with open("forensics/tc_response.json", "w", encoding="utf-8") as f:
                            json.dump(data, f, indent=2)
                        log(f"Saved forensics/tc_response.json ({len(data)} items)")
                    except Exception as e:
                        log(f"TC JSON err: {e}")

        page.on("response", on_res)

        try:
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            log(f"GOTO note: {e}")

        time.sleep(5)
        page.screenshot(path="forensics/01_initial_5s.png", full_page=True)
        with open("forensics/01_initial_5s.html", "w", encoding="utf-8") as f:
            f.write(page.content())
        log(f"At 5s: URL={page.url} | TITLE={page.title()}")

        # Wait up to 30s for [data-task] without clicking anything else first
        tasks = []
        for _ in range(60):
            tasks = page.query_selector_all("[data-task]")
            if tasks:
                break
            time.sleep(0.5)

        log(f"Tasks found: {len(tasks)}")
        page.screenshot(path="forensics/02_before_click.png", full_page=True)
        with open("forensics/02_before_click.html", "w", encoding="utf-8") as f:
            f.write(page.content())

        # Click each task cleanly and record what happens
        for idx, t in enumerate(tasks):
            try:
                log(f"Clicking task {idx}: {t.inner_text().strip()[:80]}")
                t.click(timeout=5000)
                time.sleep(2)
                page.screenshot(path=f"forensics/03_after_task_{idx}.png", full_page=True)
            except Exception as e:
                log(f"Task {idx} click failed: {str(e).splitlines()[0]}")

        # Observe WebSocket and DOM for 45 seconds after clicking
        for _ in range(90):
            if state["r"]:
                break
            time.sleep(0.5)

        page.screenshot(path="forensics/04_final.png", full_page=True)
        with open("forensics/04_final.html", "w", encoding="utf-8") as f:
            f.write(page.content())

        context.tracing.stop(path="forensics/trace.zip")
        browser.close()

    with open("forensics/events.log", "w", encoding="utf-8") as f:
        f.write("\n".join(LOG_LINES))

    final_link = decode_r(state["r"]) if state["r"] else None
    if final_link and final_link.startswith("http"):
        send_tg(f"🔓 Bypassed:\n{final_link}")
    else:
        send_tg(f"📦 Forensic capture complete for:\n{TARGET_URL}\nDownload 'bypass-forensics' artifact in GitHub Actions.")

if __name__ == "__main__":
    main()
