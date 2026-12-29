"""Find 100%-off English Udemy coupons and send them to one Telegram chat."""
import collections, hashlib, html, json, os, queue, re, threading, time
from datetime import datetime
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from urllib.parse import quote, unquote, urljoin, urlparse

from curl_cffi import requests  # imitates Chrome, so fewer 403s

E = os.environ
CHAT = E["ALLOWED_CHAT_ID"]
TG = f"https://api.telegram.org/bot{E['TELEGRAM_BOT_TOKEN']}"
KV = (f"https://api.cloudflare.com/client/v4/accounts/{E['CF_ACCOUNT_ID']}"
      f"/storage/kv/namespaces/{E['CF_NAMESPACE_ID']}")
AUTH = {"Authorization": f"Bearer {E['CF_API_TOKEN']}"}
START = time.time()
SCRAPE_SECONDS, RUN_SECONDS, DAY = 8 * 60, 11 * 60, 86400


def wp(domain):
    """Alternatives, tried in order until one works: WordPress API, RSS feed, homepage."""
    base = f"https://{domain}"
    return [(f"{base}/wp-json/wp/v2/posts?per_page=40&_fields=link,content",
             f"{base}/feed/", f"{base}/")]


# Add a source by adding a line. A tuple means "alternatives".
SITES = {
    "discudemy": ["https://www.discudemy.com/language/english",
                  "https://www.discudemy.com/language/english/2"],
    "couponami": ["https://www.couponami.com/language/english"],
    "udemyfreebies": ["https://www.udemyfreebies.com/free-udemy-courses/1",
                      "https://www.udemyfreebies.com/free-udemy-courses/2"],
    "realdiscount": ["https://cdn.real.discount/api/courses?page=1&limit=100"
                     "&sortBy=sale_start&store=Udemy&freeOnly=true"],
    "courson": ["https://courson.xyz/load-more-coupons"],
    "coursefolder": [("https://coursefolder.net/liveLanguage/English",
                      "https://coursefolder.net/")],
    "couponscorpion": wp("couponscorpion.com"),
    "coursecouponclub": wp("coursecouponclub.com"),
    # Udemy category only: the site's newest posts are mostly jobs and internships
    "coursejoiner": ["https://coursejoiner.com/category/free-udemy/feed/"],
    "freebiesglobal": wp("freebiesglobal.com"),
    "tutorialbar": wp("www.tutorialbar.com"),
    "udemyxpert": ["https://udemyxpert.com/"],
    "idownloadcoupon": [("https://idownloadcoupon.com/product-category/udemy-2/",
                         "https://idownloadcoupon.com/feed/?post_type=product")],
    "interviewgig": ["https://elearn.interviewgig.com/free-online-courses-coupons/"],
    "korshub": ["https://korshub.com/new-coupons"],
    "geeksgod": wp("geeksgod.com"),
}
# Public Telegram channels (web preview). Only posts from the last 2 days count.
for name in ("coursefolder", "udemyoff", "udemy_coupon_4_u"):
    SITES[f"t.me/{name}"] = [f"https://t.me/s/{name}"]

COUPON = re.compile(r"https?://(?:www\.)?udemy\.com/course/([\w-]+)/?\?(?:(?!https?:)[^\s\"'<>\\])*?"
                    r"couponCode=([\w.-]+)", re.I)
HREF = re.compile(r"href=[\"']([^\"'#]+)", re.I)
HOP = re.compile(r"/(go|out|redirect|visit)/|/scripts/udemy/out|/udemy/\d+", re.I)
ASSET = re.compile(r"\.(css|js|png|jpe?g|webp|svg|ico|xml|woff2?)$", re.I)
NOT_A_POST_HOST = ("t.me", "telegram.me", "udemy.com", "youtube.com", "whatsapp.com")
NOT_ENGLISH = re.compile(r"\b(curso|para|desde|cómo|como|aprende|für|und|avec|pour|les|"
                         r"formation|corso|eğitimi|kursu|dengan|untuk)\b", re.I)


ANCHOR = re.compile(r"<a\b([^>]*)>(.{0,300}?)</a>", re.I | re.S)
BUTTON = re.compile(r"single_add_to_cart|enrol|get\s+(the\s+)?(coupon|course|deal)|"
                    r"apply\s+here|redeem|take\s+(this\s+)?course", re.I)
CLOSED = re.compile(r"no longer accepting enrol", re.I)


def key(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def norm(text):
    """Ignore punctuation and years when comparing course names."""
    return re.sub(r"[^a-z0-9]|20\d\d", "", text.lower())


def recent(item):
    stamp = re.search(r"<pubDate>([^<]+)</pubDate>", item)
    return not stamp or parsedate_to_datetime(stamp[1]).timestamp() > START - 7 * DAY


def coupons(text):
    """All (slug, code) pairs, including ones hidden inside affiliate redirect URLs."""
    text = text.replace("\\/", "/").replace("\\u0026", "&")
    for _ in range(2):
        text = unquote(html.unescape(text))
    return {(slug.lower(), code.rstrip(".")) for slug, code in COUPON.findall(text)}


def get(session, url, timeout=20):
    try:
        return session.get(url, timeout=timeout)
    except Exception:
        return None


def looks_like_post(url):
    p = urlparse(url)
    last = p.path.rstrip("/").split("/")[-1]
    return (url.startswith("http") and last.count("-") >= 2 and not ASSET.search(last)
            and not re.search(r"/(category|tag)/", p.path)
            and p.netloc.removeprefix("www.") not in NOT_A_POST_HOST)


def read(listing, text):
    """Split a listing into coupons shown directly and detail pages still to open."""
    host = urlparse(listing).netloc.removeprefix("www.")
    if host == "t.me":
        blocks = []
        for post in text.split('class="tgme_widget_message_wrap')[1:]:
            stamp = re.search(r'datetime="([^"]+)"', post)
            if stamp and datetime.fromisoformat(stamp[1]).timestamp() > START - 2 * DAY:
                links = map(html.unescape, HREF.findall(post))
                blocks.append((post, [u for u in links if looks_like_post(u)]))
    else:
        try:
            data = json.loads(text)
        except ValueError:
            if not (text.lstrip().startswith("<?xml") and "<item>" in text):  # plain HTML
                links = (urljoin(listing, html.unescape(h)) for h in HREF.findall(text))
                pages = [u for u in links if looks_like_post(u)
                         and urlparse(u).netloc.removeprefix("www.") == host]
                return coupons(text), list(dict.fromkeys(pages))
            blocks = [(item, re.findall(r"<link>\s*(https?://[^<\s]+)", item)[:1])
                      for item in text.split("<item>")[1:] if recent(item)]
        else:
            if not isinstance(data, list):  # JSON API
                return coupons(text), []
            blocks = [(json.dumps(p), [p["link"]]) for p in data  # WordPress API
                      if isinstance(p, dict) and p.get("link")]
    direct, pages = set(), []
    for body, links in blocks:
        found = coupons(body)
        direct |= found
        if not found:
            pages += links
    return direct, list(dict.fromkeys(pages))


def outbound(url, page):
    """Links on a detail page that probably lead to Udemy."""
    links = []
    for attrs, label in ANCHOR.findall(page):
        m = HREF.search(attrs)
        if m and (HOP.search(m[1]) or BUTTON.search(f"{attrs} {label}")):
            links.append(urljoin(url, html.unescape(m[1])))
    return list(dict.fromkeys(links))[:3]


def resolve(session, url):
    """(coupons, problem). coupons is None if the page could not be fetched."""
    r = get(session, url)
    if r is None or r.status_code != 200:
        return None, "timeout" if r is None else r.status_code
    found = coupons(str(r.url)) | coupons(r.text)
    for link in [] if found else outbound(url, r.text):
        r2 = get(session, link)
        if r2 is not None:  # the final address is useful even if Udemy answers 403
            final = str(r2.url)
            found |= coupons(final)
            # Udemy's own pages link to other courses, so only scan other sites
            if not urlparse(final).netloc.endswith("udemy.com"):
                found |= coupons(r2.text)
        if found:
            break
    return found, None


def ask(ctx, session, kind, url):
    """One Udemy request. Pauses that kind for a minute after 5 straight failures."""
    breaker = ctx.breakers[kind]  # [failures in a row, paused until]
    if time.time() < breaker[1]:
        return None
    r = get(session, url, 8)
    status = "timeout" if r is None else r.status_code
    ctx.udemy[f"{kind} {status}"] += 1
    breaker[0] = 0 if status in (200, 404, 410) else breaker[0] + 1
    if breaker[0] >= 5:
        breaker[:] = [0, time.time() + 60]
    return r


def shows_closed(page):
    """True if the page itself says enrolment is closed. Scripts are ignored."""
    return bool(CLOSED.search(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)))


def closed_on_page(ctx, session, slug):
    r = ask(ctx, session, "page", f"https://www.udemy.com/course/{slug}/")
    return r is not None and (r.status_code in (404, 410)
                              or r.status_code == 200 and shows_closed(r.text))


def udemy_info(ctx, session, slug):
    """(course_id, title, language, closed, page_was_read)"""
    r = ask(ctx, session, "info", f"https://www.udemy.com/api-2.0/courses/{slug}/"
                                  "?fields[course]=title,locale,is_published")
    if r is not None and CLOSED.search(r.text):
        return None, None, None, True, False
    try:
        d = r.json()
        return (d["id"], d.get("title"), (d.get("locale") or {}).get("locale"),
                d.get("is_published") is False, False)
    except Exception:
        pass
    r = ask(ctx, session, "page", f"https://www.udemy.com/course/{slug}/")
    if r is None or r.status_code != 200:
        return None, None, None, r is not None and r.status_code in (404, 410), False
    page = html.unescape(r.text)
    cid = re.search(r'(?:data-clp-course-id="|"courseId":\s*)(\d+)', page)
    title = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
    lang = re.search(r'"localeSimpleEnglishTitle":\s*"([^"]+)"', page)
    return (cid and cid[1], title and html.unescape(title[1]), lang and lang[1],
            shows_closed(r.text), True)


def is_free(ctx, session, course_id, code):
    """True = 100% off, False = paid or expired, "closed", None = could not check."""
    r = ask(ctx, session, "price", "https://www.udemy.com/api-2.0/course-landing-components/"
            f"{course_id}/me/?components=purchase&couponCode={quote(code)}")
    if r is not None and CLOSED.search(r.text):
        return "closed"
    try:
        p = r.json()["purchase"]["data"]["pricing_result"]
        return p.get("discount_percent") == 100 or p["price"]["amount"] == 0
    except Exception:
        return None


def looks_english(title):
    letters = [c for c in title if c.isalpha()]
    return (not NOT_ENGLISH.search(title)
            and sum(c.isascii() for c in letters) >= 0.9 * len(letters))


def claim(ctx, names):
    """Reserve names for one coupon. False if another coupon already holds one."""
    with ctx.lock:
        if names & ctx.claimed or names & ctx.done:
            return False
        ctx.claimed |= names
        return True


def check(ctx, session, slug, code):
    """Decide what to do with a coupon. None = nothing to do."""
    short_id, upper = key(slug), code.upper()
    done_key = f"{short_id}:{upper}"
    with ctx.lock:  # several sources list the same link
        if done_key in ctx.links:
            return None
        ctx.links.add(done_key)
    if short_id in ctx.blocked or done_key in ctx.done:
        ctx.tally["already sent/owned/ignored"] += 1
        return None
    names = {f"n:{norm(slug)}:{upper}"}
    if not claim(ctx, names):
        ctx.tally["same course, other address"] += 1
        return None
    with ctx.slots:  # at most 4 coupons being checked at once
        cid, title, lang, closed, saw_page = udemy_info(ctx, session, slug)
        title = title or slug.replace("-", " ").title()
        # One course can circulate under two addresses: compare title and Udemy ID too
        more = {f"n:{norm(title)}:{upper}"} | ({f"i:{cid}:{upper}"} if cid else set())
        if not claim(ctx, more - names):
            return SimpleNamespace(verdict="same course, other address", keys=[done_key])
        english = lang.lower().startswith("en") if lang else looks_english(title)
        muted = any(w in title.lower() for w in ctx.words)
        wanted = english and not muted and not closed
        free = is_free(ctx, session, cid, code) if wanted and cid else None
        if wanted and free is not False and not saw_page:
            closed = closed_on_page(ctx, session, slug)
    verdict = ("closed" if closed or free == "closed" else "not English" if not english
               else "muted" if muted else "expired" if free is False else "send")
    return SimpleNamespace(keys=[done_key, *(names | more)], id=short_id, slug=slug,
                           code=code, title=title, verdict=verdict, verified=free is True)


def crawl(name, listings, ctx):
    session = requests.Session(impersonate="chrome")
    stat = ctx.stats[name]

    def late():
        return time.time() > START + SCRAPE_SECONDS

    for group in listings:
        for listing in ([group] if isinstance(group, str) else group):
            if late():
                return
            try:
                if name == "courson":
                    r = session.post(listing, json={"filters": {}, "offset": 0}, timeout=20)
                else:
                    r = session.get(listing, timeout=20)
                stat["listing"].append(r.status_code)
                if r.status_code != 200:
                    continue
                if name == "courson":
                    direct = {(c["id_name"].lower(), c["coupon_code"]) for c in r.json()["coupons"]}
                    pages = []
                else:
                    direct, pages = read(listing, r.text)
                if not (direct or pages):
                    continue  # try the next alternative
                stat["found"] |= direct
                for slug, code in direct:
                    if late():
                        return
                    result = check(ctx, session, slug, code)
                    if result:
                        ctx.out.put((name, None, [result]))
                for url in pages[:60]:
                    if late():
                        return
                    if ctx.pages.get(key(url), 0) > START:
                        stat["cached"] += 1
                        continue
                    found, problem = resolve(session, url)
                    if found is None:
                        stat["failed"][problem] += 1
                        continue
                    stat["opened"] += 1
                    stat["found"] |= found
                    ctx.out.put((name, url, [check(ctx, session, s, c) for s, c in found]))
                    time.sleep(0.3)
                break
            except Exception as exc:
                stat["listing"].append(type(exc).__name__)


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


def send(c, silent):
    url = f"https://www.udemy.com/course/{c.slug}/?couponCode={quote(c.code)}"
    text = (f"🎓 <b>{html.escape(c.title)}</b>\n"
            f"🎟️ Code: <code>{html.escape(c.code)}</code> | ID: <code>{c.id}</code>")
    if not c.verified:
        text += "\n⚠️ Price not verified. Check that it shows Free."
    keyboard = [[{"text": "🔗 Open coupon", "url": url}],
                [{"text": "✅ Enrolled", "callback_data": f"e|{c.id}"},
                 {"text": "❌ Expired", "callback_data": f"x|{c.id}"}]]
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
    old = json.loads(kv_get("state") or "{}")
    # "pages" replaces the old "seen" cache, so every page gets re-read after this update
    state = {n: {k: expiry for k, expiry in old.get(n, {}).items() if expiry > START}
             for n in ("done", "pages")}
    blocked = {n.split(":", 1)[1] for n in kv_list("course:")}
    blocked |= {key(s.lower()) for s in json.loads(kv_get("library") or "[]")}
    ctx = SimpleNamespace(
        blocked=blocked, words=[n.split(":", 1)[1] for n in kv_list("kw:")],
        done=set(state["done"]), pages=dict(state["pages"]), claimed=set(), links=set(),
        breakers={k: [0, 0] for k in ("info", "price", "page")}, udemy=collections.Counter(),
        lock=threading.Lock(), slots=threading.Semaphore(4), out=queue.Queue(),
        tally=collections.Counter(),
        stats={n: {"found": set(), "listing": [], "opened": 0, "cached": 0,
                   "failed": collections.Counter()} for n in SITES})
    threads = [threading.Thread(target=crawl, args=(n, u, ctx), daemon=True)
               for n, u in SITES.items()]
    for t in threads:
        t.start()

    sent = unchecked = 0
    try:
        while time.time() < START + RUN_SECONDS:
            try:
                name, source, results = ctx.out.get(timeout=1)
            except queue.Empty:
                if not any(t.is_alive() for t in threads) and ctx.out.empty():
                    break
                continue
            complete = True
            for c in filter(None, results):
                if c.verdict == "send":
                    if time.time() > START + RUN_SECONDS or not send(c, sent > 0):
                        complete = False  # not marked, so it is retried next run
                        continue
                    sent += 1
                    unchecked += not c.verified
                    print(f"  sent [{name}] {c.slug} {c.code}")
                else:
                    ctx.tally[c.verdict] += 1
                for done_key in c.keys:
                    state["done"][done_key] = time.time() + 45 * DAY
                if c.verdict == "send" and sent % 25 == 0:
                    save(state)
            if source and complete:
                state["pages"][key(source)] = time.time() + (2 * DAY if results else DAY / 4)
    finally:
        save(state)
        print(f"Sent {sent} ({unchecked} without a price check)")
        print(f"Unique links: {len(ctx.links)} | "
              + ", ".join(f"{k}: {v}" for k, v in ctx.tally.most_common()))
        print("Udemy answers:", dict(sorted(ctx.udemy.items())))
        if not ctx.out.empty():
            print("Ran out of time; the rest follows in the next run")
        for name, s in ctx.stats.items():
            print(f"{name:32} coupons={len(s['found']):<4} listing={s['listing']} "
                  f"pages={s['opened']} cached={s['cached']} failed={dict(s['failed'])}")


if __name__ == "__main__":
    main()
