"""Find 100%-off English Udemy coupons and send them to one Telegram chat."""
import hashlib, html, json, os, queue, re, threading, time
from urllib.parse import quote, unquote, urljoin, urlparse

from curl_cffi import requests  # imitates Chrome, so fewer 403s

E = os.environ
CHAT = E["ALLOWED_CHAT_ID"]
TG = f"https://api.telegram.org/bot{E['TELEGRAM_BOT_TOKEN']}"
KV = (f"https://api.cloudflare.com/client/v4/accounts/{E['CF_ACCOUNT_ID']}"
      f"/storage/kv/namespaces/{E['CF_NAMESPACE_ID']}")
AUTH = {"Authorization": f"Bearer {E['CF_API_TOKEN']}"}
START = time.time()
SCRAPE_SECONDS, RUN_SECONDS, DAY = 7 * 60, 11 * 60, 86400


def wp(domain):  # WordPress sites: one request returns many posts with content
    return f"https://{domain}/wp-json/wp/v2/posts?per_page=40&_fields=link,content"


# Add a site by adding a line.
SITES = {
    "discudemy": ["https://www.discudemy.com/language/english",
                  "https://www.discudemy.com/language/english/2"],
    "couponami": ["https://www.couponami.com/language/english"],
    "udemyfreebies": ["https://www.udemyfreebies.com/free-udemy-courses/1",
                      "https://www.udemyfreebies.com/free-udemy-courses/2"],
    "realdiscount": ["https://cdn.real.discount/api/courses?page=1&limit=100"
                     "&sortBy=sale_start&store=Udemy&freeOnly=true"],
    "idownloadcoupon": ["https://idownloadcoupon.com/wp-json/wc/store/v1/products"
                        "?per_page=100&orderby=date"],
    "courson": ["https://courson.xyz/load-more-coupons"],
    "couponscorpion": [wp("couponscorpion.com")],
    "coursejoiner": [wp("www.coursejoiner.com")],
    "onlinecourses": [wp("www.onlinecourses.ooo")],
    "freebiesglobal": [wp("freebiesglobal.com")],
    "geeksgod": [wp("geeksgod.com")],
    "tutorialbar": [wp("www.tutorialbar.com")],
    "coursecouponclub": [wp("coursecouponclub.com")],
    "enext": ["https://e-next.in/e/udemy.php"],
    "korshub": ["https://www.korshub.com/"],
    "coursefolder": ["https://coursefolder.net/"],
    "interviewgig": ["https://www.interviewgig.com/"],
    "udemyxpert": ["https://udemyxpert.com/"],
    "udemycoupons.me": ["https://udemycoupons.me/"],
}

COUPON = re.compile(r"https?://(?:www\.)?udemy\.com/course/([\w-]+)/?\?[^\s\"'<>\\]*?"
                    r"couponCode=([\w.-]+)", re.I)
HREF = re.compile(r"href=[\"']([^\"'#]+)", re.I)
HOP = re.compile(r"/(go|out|redirect|visit)/|/scripts/udemy/out", re.I)
ASSET = re.compile(r"\.(css|js|png|jpe?g|webp|svg|ico|xml|woff2?)$", re.I)
NOT_ENGLISH = re.compile(r"\b(curso|para|desde|cómo|como|aprende|für|und|avec|pour|les|"
                         r"formation|corso|eğitimi|kursu|dengan|untuk)\b", re.I)


def key(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def coupons(text):
    """All (slug, code) pairs, including ones hidden inside affiliate redirect URLs."""
    text = text.replace("\\/", "/").replace("\\u0026", "&")
    for _ in range(2):
        text = unquote(html.unescape(text))
    return {(slug.lower(), code.rstrip(".")) for slug, code in COUPON.findall(text)}


def get(session, url):
    try:
        return session.get(url, timeout=20)
    except Exception:
        return None


def resolve(session, url):
    """Coupons on a detail page. None means the fetch failed, so retry next run."""
    r = get(session, url)
    if r is None or r.status_code != 200:
        return None
    found = coupons(str(r.url)) | coupons(r.text)
    if not found:
        hops = [urljoin(url, html.unescape(h)) for h in HREF.findall(r.text)]
        for hop in [h for h in hops if HOP.search(h)][:2]:
            r2 = get(session, hop)
            if r2 is not None:  # the final URL is useful even if Udemy answers 403
                found |= coupons(str(r2.url)) | coupons(r2.text)
            if found:
                break
    return found


def detail_links(listing, page):
    host = urlparse(listing).netloc.removeprefix("www.")
    links = []
    for href in HREF.findall(page):
        url = urljoin(listing, html.unescape(href))
        p = urlparse(url)
        last = p.path.rstrip("/").split("/")[-1]
        if (p.netloc.removeprefix("www.") == host and last.count("-") >= 2
                and not ASSET.search(last) and not re.search(r"/(category|tag)/", p.path)):
            links.append(url)
    return list(dict.fromkeys(links))


def crawl(name, listings, seen, out, stats):
    session = requests.Session(impersonate="chrome")
    deadline = START + SCRAPE_SECONDS
    stats[name] = {"coupons": 0, "status": []}
    for listing in listings:
        try:
            if name == "courson":
                r = session.post(listing, json={"filters": {}, "offset": 0}, timeout=20)
                direct = {(c["id_name"].lower(), c["coupon_code"]) for c in r.json()["coupons"]}
                details = []
            else:
                r = session.get(listing, timeout=20)
                direct, details = coupons(r.text), []
                try:
                    data = r.json()
                except Exception:
                    data = None
                if isinstance(data, list):  # WordPress: open only posts lacking a link
                    details = [p["link"] for p in data if isinstance(p, dict)
                               and p.get("link") and not coupons(json.dumps(p))]
                elif data is None:
                    details = detail_links(listing, r.text)
            stats[name]["status"].append(r.status_code)
            if direct:
                stats[name]["coupons"] += len(direct)
                out.put((None, direct))
            for url in details[:60]:
                if time.time() > deadline:
                    return
                if seen.get(key(url), 0) > time.time():
                    continue
                found = resolve(session, url)
                if found is not None:
                    stats[name]["coupons"] += len(found)
                    out.put((url, found))
                time.sleep(0.3)
        except Exception as exc:
            stats[name]["status"].append(type(exc).__name__)


def udemy_info(session, slug):
    """(course_id, title, language); any of them may be None if Udemy blocks us."""
    r = get(session, f"https://www.udemy.com/api-2.0/courses/{slug}/?fields[course]=title,locale")
    try:
        d = r.json()
        return d["id"], d.get("title"), (d.get("locale") or {}).get("locale")
    except Exception:
        pass
    r = get(session, f"https://www.udemy.com/course/{slug}/")
    if r is None or r.status_code != 200:
        return None, None, None
    page = html.unescape(r.text)
    cid = re.search(r'(?:data-clp-course-id="|"courseId":\s*)(\d+)', page)
    title = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    lang = re.search(r'"localeSimpleEnglishTitle":\s*"([^"]+)"', page)
    return (cid and cid[1], title and html.unescape(title[1]), lang and lang[1])


def is_free(session, course_id, code):
    """True = 100% off, False = paid or expired, None = could not check."""
    r = get(session, "https://www.udemy.com/api-2.0/course-landing-components/"
                     f"{course_id}/me/?components=purchase&couponCode={quote(code)}")
    try:
        p = r.json()["purchase"]["data"]["pricing_result"]
        return p.get("discount_percent") == 100 or p["price"]["amount"] == 0
    except Exception:
        return None


def looks_english(title):
    letters = [c for c in title if c.isalpha()]
    return (not NOT_ENGLISH.search(title)
            and sum(c.isascii() for c in letters) >= 0.9 * len(letters))


def kv_get(name):
    r = requests.get(f"{KV}/values/{name}", headers=AUTH, timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()  # never carry on with empty state: it would resend everything
    return r.text


def kv_list(prefix):
    names, cursor = [], None
    while True:
        params = {"prefix": prefix, **({"cursor": cursor} if cursor else {})}
        r = requests.get(f"{KV}/keys", params=params, headers=AUTH, timeout=30)
        r.raise_for_status()
        data = r.json()
        names += [k["name"] for k in data["result"]]
        cursor = (data.get("result_info") or {}).get("cursor")
        if not cursor:
            return names


def save(state):
    requests.put(f"{KV}/values/state", data=json.dumps(state).encode(), timeout=30,
                 headers={**AUTH, "Content-Type": "application/octet-stream"}).raise_for_status()


def send(title, code, short_id, url, verified, silent):
    text = (f"🎓 <b>{html.escape(title)}</b>\n"
            f"🎟️ Code: <code>{html.escape(code)}</code> | ID: <code>{short_id}</code>")
    if not verified:
        text += "\n⚠️ Price not verified. Check that it shows Free."
    keyboard = [[{"text": "🔗 Open coupon", "url": url}],
                [{"text": "✅ Enrolled", "callback_data": f"e|{short_id}"},
                 {"text": "❌ Expired", "callback_data": f"x|{short_id}"}]]
    body = {"chat_id": CHAT, "text": text, "parse_mode": "HTML",
            "disable_notification": silent, "link_preview_options": {"is_disabled": True},
            "reply_markup": {"inline_keyboard": keyboard}}
    for _ in range(3):
        r = requests.post(f"{TG}/sendMessage", json=body, timeout=20)
        if r.status_code == 200:
            time.sleep(1.1)
            return True
        if r.status_code != 429:
            print("Telegram error", r.status_code, r.text[:200])
            return False
        time.sleep(r.json()["parameters"]["retry_after"] + 1)
    return False


def main():
    if kv_get("setup") is None:
        print("Setup not finished: send /start to your bot and tap Done.")
        return
    state = json.loads(kv_get("state") or '{"done": {}, "seen": {}}')
    state = {name: {k: expiry for k, expiry in state[name].items() if expiry > START}
             for name in ("done", "seen")}
    blocked = {n.split(":", 1)[1] for n in kv_list("course:")}
    blocked |= {key(s.lower()) for s in json.loads(kv_get("library") or "[]")}
    words = [n.split(":", 1)[1] for n in kv_list("kw:")]

    out, stats = queue.Queue(), {}
    threads = [threading.Thread(target=crawl, args=(n, u, state["seen"], out, stats), daemon=True)
               for n, u in SITES.items()]
    for t in threads:
        t.start()

    udemy = requests.Session(impersonate="chrome")
    sent = 0
    try:
        while time.time() < START + RUN_SECONDS:
            try:
                source, found = out.get(timeout=1)
            except queue.Empty:
                if any(t.is_alive() for t in threads):
                    continue
                if out.empty():
                    break
                continue
            complete = True
            for slug, code in found:
                if time.time() > START + RUN_SECONDS:
                    complete = False
                    break
                short_id = key(slug)
                done_key = f"{short_id}:{code.upper()}"
                if short_id in blocked or done_key in state["done"]:
                    continue
                course_id, title, lang = udemy_info(udemy, slug)
                title = title or slug.replace("-", " ").title()
                english = lang.lower().startswith("en") if lang else looks_english(title)
                if english and not any(w in title.lower() for w in words):
                    free = is_free(udemy, course_id, code) if course_id else None
                    if free is not False:
                        url = f"https://www.udemy.com/course/{slug}/?couponCode={quote(code)}"
                        if not send(title, code, short_id, url, free is True, sent > 0):
                            complete = False  # not marked, so it is retried
                            continue
                        sent += 1
                        if sent % 25 == 0:
                            state["done"][done_key] = time.time() + 45 * DAY
                            save(state)
                state["done"][done_key] = time.time() + 45 * DAY
            if source and complete:
                state["seen"][key(source)] = time.time() + (2 * DAY if found else DAY / 4)
    finally:
        save(state)
        print(f"Sent {sent}")
        for name, s in sorted(stats.copy().items()):
            print(f"{name:18} coupons={s['coupons']:<4} status={s['status']}")


if __name__ == "__main__":
    main()
