import base64, json, os, sys, time, requests
from urllib.parse import urlparse, parse_qs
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
    captured = {"r": None, "ws_url": None, "tc_json": None, "tc_url": None}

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
        page.on("popup", lambda popup: print("[POPUP]", popup.url))

        def on_ws(ws):
            captured["ws_url"] = ws.url
            print("[WS OPEN]", ws.url)
            def on_recv(payload):
                s = str(payload)
                print("[WS RECV]", s[:200])
                if s.startswith("r:"):
                    captured["r"] = s[2:]
            ws.on("framereceived", on_recv)
            ws.on("framesent", lambda payload: print("[WS SENT]", str(payload)[:200]))

        page.on("websocket", on_ws)

        def on_res(res):
            if any(k in res.url for k in ("/tc", "/st", "/td", "speedy-links", "best-links", "loot")):
                print("[RES]", res.status, res.url)
                if "/tc" in res.url and res.status == 200:
                    try:
                        captured["tc_url"] = res.url
                        captured["tc_json"] = res.json()
                        print("[TC JSON]", json.dumps(captured["tc_json"])[:800])
                    except Exception as e:
                        print("[TC PARSE ERR]", e)

        page.on("response", on_res)

        try:
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            print("[GOTO NOTE]", e)

        print("[LOADED]", page.url, "|", page.title())

        # Wait up to 45s for [data-task] elements
        tasks = []
        for _ in range(90):
            tasks = page.query_selector_all('[data-task]')
            if tasks:
                break
            time.sleep(0.5)

        print(f"[TASKS FOUND] {len(tasks)}")
        print("[VISIBLE BUTTONS]", [b.inner_text().strip() for b in page.query_selector_all("button") if b.is_visible()])

        # Strategy 1: Real click on tasks + dismiss/confirm any modal
        for idx, t in enumerate(tasks):
            try:
                t.click(timeout=3000)
                print(f"[TASK {idx} REAL CLICK OK]")
            except Exception as e:
                print(f"[TASK {idx} REAL CLICK BLOCKED]", str(e).splitlines()[0])
                # Click whatever visible button is on top (e.g. UNLOCK CONTENT or modal button)
                for b in page.query_selector_all("button"):
                    if b.is_visible() and "UNLOCK" in b.inner_text().upper():
                        print("[CLICKING OVERLAY BTN]", b.inner_text().strip())
                        b.click(force=True)
                        time.sleep(1)
                try:
                    t.click(force=True)
                    print(f"[TASK {idx} FORCE CLICK OK]")
                except Exception as e2:
                    print(f"[TASK {idx} FORCE CLICK ERR]", str(e2).splitlines()[0])
            time.sleep(1)

            # Check if an early-task modal opened with an action button
            for b in page.query_selector_all("button"):
                txt = b.inner_text().strip()
                if b.is_visible() and txt and txt.upper() not in ("UNLOCK CONTENT",):
                    print("[CLICKING MODAL BTN]", txt)
                    try:
                        b.click(force=True)
                    except Exception:
                        pass

        # Strategy 2: If WebSocket still didn't open, inspect DOM/iframes/scripts
        if not captured["ws_url"]:
            print("[NO WS YET - DUMPING DOM]", page.evaluate("() => document.body.innerHTML.slice(0, 1500)"))

        # Strategy 3: Fire /st + action_pixel_url from captured /tc JSON and log exact HTTP status
        if captured["tc_json"] and isinstance(captured["tc_json"], list):
            ws_host = urlparse(captured["ws_url"]).netloc if captured["ws_url"] else urlparse(captured["tc_url"]).netloc
            beacon_urls = []
            for item in captured["tc_json"]:
                urid = item.get("urid")
                tid = item.get("task_id") or item.get("cat")
                pix = item.get("action_pixel_url")
                if urid and tid:
                    beacon_urls.append(f"https://{ws_host}/st?uid={urid}&tid={tid}")
                if pix:
                    beacon_urls.append("https:" + pix if pix.startswith("//") else pix)
            print("[TESTING BEACONS]", beacon_urls)
            results = page.evaluate(
                """async (urls) => {
                    const out = [];
                    for (const u of urls) {
                        try {
                            const r = await fetch(u, { credentials: 'include' });
                            out.push(r.status + ' ' + u.slice(0, 55));
                        } catch (e) {
                            out.push('ERR ' + e.message + ' ' + u.slice(0, 55));
                        }
                    }
                    return out;
                }""",
                beacon_urls,
            )
            print("[BEACON RESULTS]", results)

        # Wait up to 40s for WebSocket r: message
        for _ in range(80):
            if captured["r"]:
                break
            time.sleep(0.5)

        final_link = decode_r(captured["r"]) if captured["r"] else None
        print("[FINAL DECODED R]", final_link)
        print("[FINAL CONF_REW]", page.evaluate("() => window.conf_rew && window.conf_rew.link"))
        browser.close()

    if final_link and final_link.startswith("http"):
        send_tg(f"🔓 Unwrapped Link:\n{final_link}", add_resolve_btn=True)
    else:
        send_tg(f"❌ Could not auto-bypass (check GitHub Actions log for full telemetry):\n{TARGET_URL}")

if __name__ == "__main__":
    main()
