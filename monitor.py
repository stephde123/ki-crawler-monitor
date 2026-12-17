#!/usr/bin/env python3

import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import glob
import html
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RAW_DIR = os.path.join(BASE_DIR, "raw")
DATA_DIR = os.path.join(BASE_DIR, "data")
PAGE_PATH = os.path.join(BASE_DIR, "page.html")

USER_AGENT = "seo-head-ki-crawler-monitor/1.0 (+https://www.seo-head.de/ki-crawler-monitor/)"
TIMEOUT = 15.0
MAX_WORKERS = 16
MAX_ROBOTS_BYTES = 512 * 1024
MAX_LLMS_BYTES = 64 * 1024
TLDS = (".de", ".at", ".ch")
TRANCO_API = "https://tranco-list.eu/api/lists/date/latest"
PROBE_PATH = "/seo-head-probe/beispiel-seite.html"

BOTS = [
    ("GPTBot", "OpenAI", "Training von KI-Modellen", "training", "https://developers.openai.com/api/docs/bots"),
    ("OAI-SearchBot", "OpenAI", "Suche in ChatGPT", "suche", "https://developers.openai.com/api/docs/bots"),
    ("ChatGPT-User", "OpenAI", "Abruf auf Nutzeranfrage", "nutzer", "https://developers.openai.com/api/docs/bots"),
    ("ClaudeBot", "Anthropic", "Training von KI-Modellen", "training", "https://support.claude.com/en/articles/8896518"),
    ("Claude-SearchBot", "Anthropic", "Suche in Claude", "suche", "https://support.claude.com/en/articles/8896518"),
    ("Claude-User", "Anthropic", "Abruf auf Nutzeranfrage", "nutzer", "https://support.claude.com/en/articles/8896518"),
    ("anthropic-ai", "Anthropic", "älteres Token, nicht mehr in der Anthropic-Doku", "alt", ""),
    ("Google-Extended", "Google", "Steuerungs-Token für KI-Nutzung, kein eigener Crawler", "training", "https://developers.google.com/search/docs/crawling-indexing/google-common-crawlers"),
    ("Applebot-Extended", "Apple", "Steuerungs-Token gegen KI-Training, kein eigener Crawler", "training", "https://support.apple.com/en-us/119829"),
    ("PerplexityBot", "Perplexity", "Suche in Perplexity", "suche", "https://docs.perplexity.ai/guides/bots"),
    ("Perplexity-User", "Perplexity", "Abruf auf Nutzeranfrage", "nutzer", "https://docs.perplexity.ai/guides/bots"),
    ("CCBot", "Common Crawl", "offener Web-Datensatz, auch für KI-Training genutzt", "training", "https://commoncrawl.org/ccbot"),
    ("Meta-ExternalAgent", "Meta", "Training von KI-Modellen und Indexierung", "training", "https://developers.facebook.com/docs/sharing/webmasters/web-crawlers/"),
    ("Amazonbot", "Amazon", "Amazon-Dienste, laut Amazon auch KI-Training", "training", "https://developer.amazon.com/amazonbot"),
    ("Bytespider", "ByteDance", "Crawler von ByteDance, keine offizielle Doku gefunden", "training", ""),
    ("cohere-ai", "Cohere", "wird Cohere zugeschrieben, keine offizielle Doku gefunden", "alt", ""),
]
BOT_NAMES = [b[0] for b in BOTS]
TOP_TABLE_BOTS = ["GPTBot", "ClaudeBot", "Google-Extended", "PerplexityBot"]

RESULT_PRIORITY = {"ok": 0, "html": 1, "missing": 2, "access_denied": 3, "server_error": 4, "unreachable": 5}
EVALUABLE = ("ok", "html", "missing")


_SSL_CTX = ssl.create_default_context()
_OPENER = urllib.request.build_opener(
    urllib.request.HTTPRedirectHandler(),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
)


def http_get(url, max_bytes):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/plain, text/markdown;q=0.9, */*;q=0.5",
        "Accept-Encoding": "identity",
    })
    start = time.monotonic()
    res = {"url": url, "final_url": None, "status": None, "content_type": "", "body": b"", "error": None}
    try:
        resp = _OPENER.open(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        res["status"] = e.code
        res["final_url"] = e.geturl() if hasattr(e, "geturl") else url
        res["content_type"] = (e.headers.get("Content-Type") or "") if e.headers else ""
        try:
            e.close()
        except Exception:
            pass
        return res
    except (urllib.error.URLError, socket.timeout, TimeoutError, ssl.SSLError, ConnectionError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        res["error"] = "%s: %s" % (type(reason).__name__, str(reason)[:200])
        return res
    except Exception as e:
        res["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
        return res
    try:
        res["status"] = resp.status
        res["final_url"] = resp.geturl()
        res["content_type"] = resp.headers.get("Content-Type") or ""
        chunks, total = [], 0
        while total < max_bytes:
            if time.monotonic() - start > TIMEOUT:
                res["error"] = "Timeout beim Lesen"
                break
            chunk = resp.read(min(16384, max_bytes - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        res["body"] = b"".join(chunks)
    except Exception as e:
        res["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    finally:
        try:
            resp.close()
        except Exception:
            pass
    return res


def decode_body(raw):
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


_HTML_RE = re.compile(r"<\s*(!doctype\s+html|html[\s>]|head[\s>]|body[\s>])", re.I)
_UA_LINE_RE = re.compile(r"(?im)^\s*user[\s-]?agent\s*:")


def looks_like_html(text):
    head = text[:4096]
    return bool(_HTML_RE.search(head)) and not _UA_LINE_RE.search(text)


def classify_robots(res):
    if res["status"] is None:
        return "unreachable"
    st = res["status"]
    if 200 <= st < 300:
        if res["error"] and not res["body"]:
            return "unreachable"
        return "html" if looks_like_html(decode_body(res["body"])) else "ok"
    if st in (401, 403, 429):
        return "access_denied"
    if 400 <= st < 500:
        return "missing"
    return "server_error"


_KEY_ALIASES = {
    "user-agent": "user-agent", "useragent": "user-agent", "user agent": "user-agent",
    "allow": "allow",
    "disallow": "disallow", "dissallow": "disallow", "dissalow": "disallow",
    "disalow": "disallow", "diasllow": "disallow", "disallaw": "disallow",
    "sitemap": "sitemap", "site-map": "sitemap",
}


def parse_robots(text):
    groups = []
    current = None
    last_was_ua = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = _KEY_ALIASES.get(re.sub(r"\s+", " ", key.strip().lower()))
        val = val.strip()
        if key == "user-agent":
            if current is None or not last_was_ua:
                current = {"agents": [], "rules": []}
                groups.append(current)
            token = val.split("/", 1)[0].strip().lower() if val != "*" else "*"
            if token:
                current["agents"].append(token)
            last_was_ua = True
        elif key in ("allow", "disallow"):
            if current is not None:
                current["rules"].append((key == "allow", val))
            last_was_ua = False
        elif key == "sitemap":
            last_was_ua = False
    return groups


def rules_for(groups, bot):
    b = bot.lower()
    specific = [g for g in groups if b in g["agents"]]
    if specific:
        return [r for g in specific for r in g["rules"]], True
    wildcard = [g for g in groups if "*" in g["agents"]]
    return [r for g in wildcard for r in g["rules"]], False


_PATTERN_CACHE = {}


def _pattern_re(pattern):
    rx = _PATTERN_CACHE.get(pattern)
    if rx is None:
        anchored = pattern.endswith("$")
        p = pattern[:-1] if anchored else pattern
        rx = re.compile("".join(".*" if c == "*" else re.escape(c) for c in p) + ("$" if anchored else ""))
        _PATTERN_CACHE[pattern] = rx
    return rx


def is_allowed(rules, path):
    best_len, best_allow = -1, True
    for allow, pattern in rules:
        if not pattern:
            continue
        if not pattern.startswith("/") and not pattern.startswith("*"):
            pattern = "/" + pattern
        if _pattern_re(pattern).match(path):
            ln = len(pattern)
            if ln > best_len or (ln == best_len and allow):
                best_len, best_allow = ln, allow
    return best_allow


def bot_status(rules):
    disallows = [p for a, p in rules if not a and p]
    if not disallows:
        return "allowed"
    root_ok = is_allowed(rules, "/")
    probe_ok = is_allowed(rules, PROBE_PATH)
    if not root_ok and not probe_ok:
        opening = [p for a, p in rules if a and p and p not in ("/", "/$")]
        return "partial" if opening else "blocked"
    return "partial"


def check_domain(entry):
    domain = entry["domain"]
    candidates = ["https://%s/robots.txt" % domain, "https://www.%s/robots.txt" % domain,
                  "http://%s/robots.txt" % domain]
    attempts = []
    best = None
    for url in candidates:
        res = http_get(url, MAX_ROBOTS_BYTES)
        cls = classify_robots(res)
        attempts.append({"url": url, "status": res["status"], "class": cls, "error": res["error"]})
        if best is None or RESULT_PRIORITY[cls] < RESULT_PRIORITY[best[1]]:
            best = (res, cls)
        if cls == "ok":
            break
    res, cls = best
    out = {
        "domain": domain, "rank": entry["rank"], "tld": entry["tld"],
        "robots": {
            "class": cls, "http_status": res["status"], "url": res["url"], "final_url": res["final_url"],
            "content_type": res["content_type"], "bytes": len(res["body"]), "error": res["error"],
            "attempts": attempts,
        },
        "bots": {},
        "llms_txt": {"checked": False, "exists": False},
    }
    if cls in EVALUABLE:
        groups = parse_robots(decode_body(res["body"])) if cls == "ok" else []
        out["robots"]["groups"] = len(groups)
        for bot in BOT_NAMES:
            rules, explicit = rules_for(groups, bot)
            out["bots"][bot] = {"status": bot_status(rules), "explicit": explicit}
    else:
        for bot in BOT_NAMES:
            out["bots"][bot] = {"status": "unknown", "explicit": False}

    if res["status"] is not None:
        p = urllib.parse.urlsplit(res["final_url"] or res["url"])
        llms_url = "%s://%s/llms.txt" % (p.scheme, p.netloc)
        lr = http_get(llms_url, MAX_LLMS_BYTES)
        ctype = (lr["content_type"] or "").split(";")[0].strip().lower()
        body = decode_body(lr["body"]) if lr["body"] else ""
        exists = (lr["status"] == 200 and ctype in ("text/plain", "text/markdown", "text/x-markdown")
                  and bool(body.strip()) and not looks_like_html(body)
                  and not body.lstrip().startswith("<"))
        out["llms_txt"] = {"checked": True, "exists": exists, "url": llms_url, "final_url": lr["final_url"],
                           "http_status": lr["status"], "content_type": ctype, "bytes": len(lr["body"])}
    return out


def fetch_json(url):
    r = http_get(url, 1024 * 1024)
    if r["status"] != 200:
        raise RuntimeError("Abruf fehlgeschlagen: %s (%s %s)" % (url, r["status"], r["error"]))
    return json.loads(decode_body(r["body"]))


def get_tranco(args):
    if args.tranco_csv:
        meta = {"list_id": args.tranco_id or "unbekannt", "source_file": os.path.abspath(args.tranco_csv)}
        meta_path = os.path.join(os.path.dirname(os.path.abspath(args.tranco_csv)), "list_%s.json" % meta["list_id"])
        if os.path.exists(meta_path):
            with open(meta_path, encoding="utf-8") as f:
                meta.update(json.load(f))
        return args.tranco_csv, meta
    if args.tranco_id:
        meta = fetch_json("https://tranco-list.eu/api/lists/id/%s" % args.tranco_id)
    else:
        meta = fetch_json(TRANCO_API)
    list_id = meta["list_id"]
    target_dir = os.path.join(RAW_DIR, "tranco-%s" % list_id)
    csv_path = os.path.join(target_dir, "tranco_%s.csv" % list_id)
    if not os.path.exists(csv_path):
        os.makedirs(target_dir, exist_ok=True)
        req = urllib.request.Request(meta["download"], headers={"User-Agent": USER_AGENT})
        tmp = csv_path + ".part"
        with _OPENER.open(req, timeout=120) as resp, open(tmp, "wb") as f:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        os.replace(tmp, csv_path)
        with open(os.path.join(target_dir, "list_%s.json" % list_id), "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
    meta["source_file"] = csv_path
    return csv_path, meta


def load_domains(csv_path, limit):
    out = []
    with open(csv_path, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            dom = row[1].strip().lower().rstrip(".")
            if not re.fullmatch(r"[a-z0-9.-]+", dom):
                continue
            for tld in TLDS:
                if dom.endswith(tld):
                    out.append({"rank": int(row[0]), "domain": dom, "tld": tld})
                    break
            if len(out) >= limit:
                break
    return out


def pct(n, d):
    return round(100.0 * n / d, 1) if d else 0.0


def summarize(results):
    total = len(results)
    classes = {}
    for r in results:
        classes[r["robots"]["class"]] = classes.get(r["robots"]["class"], 0) + 1
    evaluable = [r for r in results if r["robots"]["class"] in EVALUABLE]
    reachable = [r for r in results if r["robots"]["http_status"] is not None]
    n_eval = len(evaluable)

    def bot_stats(rows):
        stats = {}
        n = len(rows)
        for bot in BOT_NAMES:
            c = {"allowed": 0, "blocked": 0, "partial": 0, "explicit": 0}
            for r in rows:
                b = r["bots"][bot]
                c[b["status"]] += 1
                c["explicit"] += 1 if b["explicit"] else 0
            stats[bot] = {
                "blocked": c["blocked"], "blocked_pct": pct(c["blocked"], n),
                "partial": c["partial"], "partial_pct": pct(c["partial"], n),
                "allowed": c["allowed"], "allowed_pct": pct(c["allowed"], n),
                "explicit": c["explicit"], "explicit_pct": pct(c["explicit"], n),
            }
        return stats

    def any_blocked(rows, bots):
        return sum(1 for r in rows if any(r["bots"][b]["status"] == "blocked" for b in bots))

    ki_bots = [b for b in BOT_NAMES]
    training = [b[0] for b in BOTS if b[3] == "training"]
    search_user = [b[0] for b in BOTS if b[3] in ("suche", "nutzer")]
    wildcard_all = sum(1 for r in evaluable
                       if all(r["bots"][b]["status"] == "blocked" and not r["bots"][b]["explicit"] for b in BOT_NAMES))
    named_any = sum(1 for r in evaluable if any(r["bots"][b]["explicit"] for b in BOT_NAMES))

    llms_checked = [r for r in results if r["llms_txt"]["checked"]]
    llms_yes = [r for r in llms_checked if r["llms_txt"]["exists"]]

    by_tld = {}
    for tld in TLDS:
        rows = [r for r in results if r["tld"] == tld]
        ev = [r for r in rows if r["robots"]["class"] in EVALUABLE]
        lc = [r for r in rows if r["llms_txt"]["checked"]]
        bs = bot_stats(ev)
        by_tld[tld] = {
            "domains": len(rows), "evaluable": len(ev),
            "any_ki_bot_blocked": any_blocked(ev, ki_bots), "any_ki_bot_blocked_pct": pct(any_blocked(ev, ki_bots), len(ev)),
            "bots_blocked_pct": {b: bs[b]["blocked_pct"] for b in BOT_NAMES},
            "llms_checked": len(lc), "llms_txt": sum(1 for r in lc if r["llms_txt"]["exists"]),
            "llms_txt_pct": pct(sum(1 for r in lc if r["llms_txt"]["exists"]), len(lc)),
        }

    bs = bot_stats(evaluable)
    avg = lambda names: round(sum(bs[b]["blocked_pct"] for b in names) / len(names), 1) if names else 0.0
    return {
        "domains_total": total,
        "reachable": len(reachable),
        "evaluable": n_eval,
        "robots_classes": classes,
        "robots_classes_doc": {
            "ok": "HTTP 2xx mit robots.txt-Inhalt",
            "html": "HTTP 2xx, aber HTML-Seite statt robots.txt (fehlerhaft, wie leere robots.txt gewertet)",
            "missing": "HTTP 4xx (ausser 401/403/429): keine robots.txt, laut RFC 9309 alles erlaubt",
            "access_denied": "HTTP 401/403/429: Zugriff verweigert (oft Bot-Schutz), nicht auswertbar",
            "server_error": "HTTP 5xx: nicht auswertbar",
            "unreachable": "keine HTTP-Antwort (DNS, TLS, Timeout): nicht auswertbar",
        },
        "bots": bs,
        "any_ki_bot_blocked": any_blocked(evaluable, ki_bots),
        "any_ki_bot_blocked_pct": pct(any_blocked(evaluable, ki_bots), n_eval),
        "any_training_bot_blocked_pct": pct(any_blocked(evaluable, training), n_eval),
        "avg_blocked_pct_training": avg(training),
        "avg_blocked_pct_search_user": avg(search_user),
        "all_bots_blocked_via_wildcard_only": wildcard_all,
        "any_bot_named_explicitly": named_any,
        "any_bot_named_explicitly_pct": pct(named_any, n_eval),
        "llms_checked": len(llms_checked),
        "llms_txt": len(llms_yes),
        "llms_txt_pct": pct(len(llms_yes), len(llms_checked)),
        "llms_txt_domains": [r["domain"] for r in sorted(llms_yes, key=lambda x: x["rank"])],
        "by_tld": by_tld,
    }


def compare(prev_data, results, summary):
    prev_sum = prev_data.get("summary") or {}
    prev_by_dom = {r["domain"]: r for r in prev_data.get("results", [])}
    bot_delta = {}
    for bot in BOT_NAMES:
        old = (prev_sum.get("bots") or {}).get(bot)
        if old:
            bot_delta[bot] = {"old_blocked_pct": old["blocked_pct"], "new_blocked_pct": summary["bots"][bot]["blocked_pct"],
                              "delta_pp": round(summary["bots"][bot]["blocked_pct"] - old["blocked_pct"], 1)}
    newly_blocked, newly_unblocked = {}, {}
    common = 0
    for r in results:
        o = prev_by_dom.get(r["domain"])
        if not o:
            continue
        common += 1
        for bot in BOT_NAMES:
            ob = (o.get("bots") or {}).get(bot, {}).get("status")
            nb = r["bots"][bot]["status"]
            if ob in (None, "unknown") or nb == "unknown":
                continue
            if nb == "blocked" and ob != "blocked":
                newly_blocked.setdefault(bot, []).append(r["domain"])
            elif ob == "blocked" and nb != "blocked":
                newly_unblocked.setdefault(bot, []).append(r["domain"])
    return {
        "previous_date": prev_data.get("meta", {}).get("date"),
        "previous_tranco_id": prev_data.get("meta", {}).get("tranco", {}).get("list_id"),
        "domains_in_both": common,
        "bots": bot_delta,
        "llms_txt_old_pct": prev_sum.get("llms_txt_pct"), "llms_txt_new_pct": summary["llms_txt_pct"],
        "any_ki_bot_blocked_old_pct": prev_sum.get("any_ki_bot_blocked_pct"),
        "any_ki_bot_blocked_new_pct": summary["any_ki_bot_blocked_pct"],
        "newly_blocked": newly_blocked, "newly_unblocked": newly_unblocked,
    }


def find_previous(date_str):
    files = sorted(f for f in glob.glob(os.path.join(DATA_DIR, "????-??-??.json"))
                   if os.path.basename(f)[:10] < date_str)
    if not files:
        return None
    with open(files[-1], encoding="utf-8") as f:
        return json.load(f)


MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]


def de_date(iso):
    d = dt.date.fromisoformat(iso[:10])
    return "%d. %s %d" % (d.day, MONATE[d.month - 1], d.year)


def de_num(x, digits=1):
    s = ("%." + str(digits) + "f") % x
    return s.replace(".", ",")


def de_int(n):
    return "{:,}".format(n).replace(",", ".")


def p(text):
    return "<!-- wp:paragraph -->\n<p>%s</p>\n<!-- /wp:paragraph -->\n" % text


def h2(text):
    return '<!-- wp:heading -->\n<h2 class="wp-block-heading">%s</h2>\n<!-- /wp:heading -->\n' % text


def ul(items):
    li = "".join("<!-- wp:list-item -->\n<li>%s</li>\n<!-- /wp:list-item -->\n" % i for i in items)
    return '<!-- wp:list -->\n<ul class="wp-block-list">%s</ul>\n<!-- /wp:list -->\n' % li


def table(head, rows, caption=None):
    th = "".join("<th>%s</th>" % c for c in head)
    body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows)
    cap = '<figcaption class="wp-element-caption">%s</figcaption>' % caption if caption else ""
    return ('<!-- wp:table -->\n<figure class="wp-block-table"><table><thead><tr>%s</tr></thead>'
            '<tbody>%s</tbody></table>%s</figure>\n<!-- /wp:table -->\n' % (th, body, cap))


def a(url, text):
    return '<a href="%s">%s</a>' % (html.escape(url, quote=True), text)


STATUS_SYMBOL = {"allowed": "✓ erlaubt", "blocked": "✗ gesperrt", "partial": "teilweise", "unknown": "k. A."}


def render_page(meta, summary, results, comparison):
    e = html.escape
    date_de = de_date(meta["date"])
    tr = meta["tranco"]
    tr_id = tr.get("list_id", "")
    tr_url = "https://tranco-list.eu/list/%s/1000000" % tr_id
    s = summary
    n_eval = s["evaluable"]
    bs = s["bots"]
    main_bots = [b for b in BOT_NAMES if b not in ("anthropic-ai", "cohere-ai")]
    top = max(main_bots, key=lambda b: bs[b]["blocked_pct"])
    low = min(main_bots, key=lambda b: bs[b]["blocked_pct"])
    period = ""
    cfg = tr.get("configuration") or {}
    if cfg.get("startDate") and cfg.get("endDate"):
        period = ", Zeitraum %s bis %s" % (de_date(cfg["startDate"]), de_date(cfg["endDate"]))

    out = []
    out.append(p(
        "Dieser Monitor zeigt, wie die %s laut Tranco populärsten Websites mit den Endungen .de, .at und .ch "
        "KI-Crawler in ihrer robots.txt behandeln. Gemessen wird, ob Bots wie GPTBot, ClaudeBot, "
        "Google-Extended oder PerplexityBot laut robots.txt die Startseite und den Rest der Website "
        "abrufen dürfen. Stand der Messung: %s." % (de_int(s["domains_total"]), date_de)))
    out.append(p(
        "Die Domainliste stammt aus der %s, einem wissenschaftlichen Ranking der populärsten Domains "
        "(Liste %s%s). Daraus nimmt das Skript die ersten %s Domains mit .de, .at oder .ch, "
        "ruft für jede die robots.txt und die llms.txt ab und wertet die Regeln für %d Bot-Namen aus." % (
            a("https://tranco-list.eu/", "Tranco-Liste"), a(tr_url, e(tr_id)), period,
            de_int(s["domains_total"]), len(BOT_NAMES))))

    out.append(h2("Kernergebnisse"))
    sent = []
    sent.append("Von %s geprüften Domains lieferten %s eine auswertbare Antwort auf die Abfrage der robots.txt." % (
        de_int(s["domains_total"]), de_int(n_eval)))
    sent.append("%s %% davon sperren mindestens einen der untersuchten KI-Bots komplett." % de_num(s["any_ki_bot_blocked_pct"]))
    sent.append("GPTBot ist bei %s %% komplett gesperrt, ClaudeBot bei %s %%, Google-Extended bei %s %% und PerplexityBot bei %s %%." % (
        de_num(bs["GPTBot"]["blocked_pct"]), de_num(bs["ClaudeBot"]["blocked_pct"]),
        de_num(bs["Google-Extended"]["blocked_pct"]), de_num(bs["PerplexityBot"]["blocked_pct"])))
    sent.append("Am häufigsten gesperrt ist %s (%s %%), am seltensten %s (%s %%)." % (
        top, de_num(bs[top]["blocked_pct"]), low, de_num(bs[low]["blocked_pct"])))
    tr_avg, su_avg = s["avg_blocked_pct_training"], s["avg_blocked_pct_search_user"]
    if tr_avg != su_avg:
        sent.append("Crawler für KI-Training werden im Schnitt bei %s %% der Websites gesperrt, Such- und Nutzer-Bots bei %s %%." % (
            de_num(tr_avg), de_num(su_avg)))
    sent.append("Eine llms.txt liefern %s von %s erreichbaren Domains (%s %%)." % (
        de_int(s["llms_txt"]), de_int(s["llms_checked"]), de_num(s["llms_txt_pct"])))
    out.append(p(" ".join(sent)))

    out.append(h2("Anteil der Websites, die Bot X komplett sperren"))
    out.append(p(
        "Basis sind die %s Domains mit auswertbarer robots.txt. „Komplett gesperrt“ heißt: Startseite "
        "und übrige Seiten sind für den Bot verboten. „Teilweise“ heißt: Einzelne Pfade sind gesperrt "
        "oder eine Komplettsperre hat Ausnahmen. Das betrifft auch allgemeine Regeln für alle Bots, etwa für "
        "Admin-Bereiche. Die letzte Spalte zeigt, wie viele Websites den Bot mit einer eigenen Regel "
        "ansprechen." % de_int(n_eval)))
    rows = []
    for bot, vendor, purpose, _grp, _doc in sorted(BOTS, key=lambda b: -bs[b[0]]["blocked_pct"]):
        st = bs[bot]
        rows.append([e(bot), e(vendor), e(purpose),
                     "%s %% (%s)" % (de_num(st["blocked_pct"]), de_int(st["blocked"])),
                     "%s %%" % de_num(st["partial_pct"]),
                     "%s %%" % de_num(st["explicit_pct"])])
    out.append(table(["Bot", "Anbieter", "Zweck", "Komplett gesperrt", "Teilweise gesperrt", "Eigene Regel"], rows,
                     "Stand: %s, Basis: %s Domains" % (date_de, de_int(n_eval))))
    out.append(p(
        "%s %% der Websites nennen mindestens einen der Bots mit eigener Regel. %s Websites sperren "
        "alle untersuchten Bots nur über eine allgemeine Regel für alle Crawler (User-agent: *)." % (
            de_num(s["any_bot_named_explicitly_pct"]), de_int(s["all_bots_blocked_via_wildcard_only"]))))

    out.append(h2("Ergebnisse nach Ländern"))
    country = {".de": "Deutschland (.de)", ".at": "Österreich (.at)", ".ch": "Schweiz (.ch)"}
    rows = []
    for tld in TLDS:
        t = s["by_tld"][tld]
        rows.append([country[tld], de_int(t["domains"]), de_int(t["evaluable"]),
                     "%s %%" % de_num(t["any_ki_bot_blocked_pct"]),
                     "%s %%" % de_num(t["bots_blocked_pct"]["GPTBot"]),
                     "%s %%" % de_num(t["bots_blocked_pct"]["ClaudeBot"]),
                     "%s %%" % de_num(t["bots_blocked_pct"]["Google-Extended"]),
                     "%s %%" % de_num(t["bots_blocked_pct"]["CCBot"]),
                     "%s %%" % de_num(t["llms_txt_pct"])])
    out.append(table(["Land", "Domains", "Auswertbar", "Mind. 1 KI-Bot gesperrt", "GPTBot", "ClaudeBot",
                      "Google-Extended", "CCBot", "llms.txt"], rows,
                     "Anteile komplett gesperrter Bots, bezogen auf die auswertbaren Domains je Land"))
    small = [country[t] for t in TLDS if s["by_tld"][t]["evaluable"] < 100]
    if small:
        out.append(p("Hinweis: Für %s liegen weniger als 100 auswertbare Domains vor. Die Prozentwerte "
                     "schwanken dort stärker." % " und ".join(small)))

    out.append(h2("Verbreitung der llms.txt"))
    out.append(p(
        "Die llms.txt ist ein Vorschlag für eine Datei, die Sprachmodellen eine kompakte Übersicht der "
        "Website in Markdown bietet. Gezählt wird sie nur, wenn /llms.txt mit HTTP 200 als text/plain "
        "oder text/markdown ausgeliefert wird und keine HTML-Seite ist. Ergebnis: %s von %s erreichbaren "
        "Domains (%s %%) haben eine llms.txt." % (de_int(s["llms_txt"]), de_int(s["llms_checked"]),
                                                 de_num(s["llms_txt_pct"]))))
    if s["llms_txt_domains"]:
        shown = s["llms_txt_domains"][:15]
        more = len(s["llms_txt_domains"]) - len(shown)
        txt = "Domains mit llms.txt, nach Tranco-Rang: %s" % ", ".join(e(d) for d in shown)
        if more > 0:
            txt += " und %s weitere" % de_int(more)
        out.append(p(txt + "."))

    out.append(h2("Die 20 bekanntesten Domains im Detail"))
    out.append(p("Die 20 Domains mit dem besten Tranco-Rang in dieser Auswahl und ihr Status für vier "
                 "wichtige KI-Bots. ✓ erlaubt, ✗ komplett gesperrt, teilweise: einzelne Bereiche gesperrt, "
                 "k. A.: robots.txt nicht auswertbar."))
    rows = []
    for r in sorted(results, key=lambda x: x["rank"])[:20]:
        rows.append([de_int(r["rank"]), e(r["domain"])] +
                    [STATUS_SYMBOL[r["bots"][b]["status"]] for b in TOP_TABLE_BOTS] +
                    ["ja" if r["llms_txt"]["exists"] else "nein"])
    out.append(table(["Tranco-Rang", "Domain"] + TOP_TABLE_BOTS + ["llms.txt"], rows))

    out.append(h2("Veränderung zum Vormonat"))
    if comparison and comparison.get("bots"):
        out.append(p("Vergleich mit der Messung vom %s. Die Domainliste wird jeden Monat neu aus Tranco "
                     "gezogen, %s Domains sind in beiden Messungen enthalten." % (
                         de_date(comparison["previous_date"]), de_int(comparison["domains_in_both"]))))
        rows = []
        for bot in BOT_NAMES:
            d = comparison["bots"].get(bot)
            if not d:
                continue
            nb = len(comparison["newly_blocked"].get(bot, []))
            nu = len(comparison["newly_unblocked"].get(bot, []))
            sign = "+" if d["delta_pp"] > 0 else ""
            rows.append([e(bot), "%s %%" % de_num(d["old_blocked_pct"]), "%s %%" % de_num(d["new_blocked_pct"]),
                         "%s%s Prozentpunkte" % (sign, de_num(d["delta_pp"])), de_int(nb), de_int(nu)])
        out.append(table(["Bot", "Vormonat", "Aktuell", "Veränderung", "Neu gesperrt", "Nicht mehr gesperrt"], rows))
    else:
        out.append(p("Dies ist die erste Messung. Ab der nächsten Aktualisierung zeigt dieser Abschnitt, "
                     "welche Websites Bots neu gesperrt oder wieder freigegeben haben."))

    out.append(h2("Methode und Einschränkungen"))
    out.append(ul([
        "Domainliste: %s, Liste %s, gefiltert auf .de, .at und .ch. Tranco bündelt mehrere Quellen "
        "(%s) zu einem Ranking. Es enthält auch Domains ohne eigene Website, etwa CDN- oder Tracking-Domains." % (
            a("https://tranco-list.eu/", "Tranco"), a(tr_url, e(tr_id)),
            e(", ".join(cfg.get("providers") or [])) or "siehe Tranco"),
        "Abruf: https://domain/robots.txt, bei Fehlern https://www.domain/robots.txt und zuletzt "
        "http://domain/robots.txt. Weiterleitungen werden verfolgt, Timeout 15 Sekunden, höchstens 16 "
        "parallele Verbindungen, User-Agent „%s“." % e(USER_AGENT),
        "Auswertung nach %s: Gruppen mit mehreren User-agent-Zeilen, Groß- und Kleinschreibung wird "
        "ignoriert, Regeln mehrerer passender Gruppen werden zusammengeführt. Nennt die robots.txt einen "
        "Bot nicht, gilt die Gruppe für alle Crawler (User-agent: *). Bei mehreren passenden Regeln "
        "gewinnt die längste, bei Gleichstand Allow. Als komplett gesperrt zählt ein Bot, wenn / und ein "
        "beliebiger Unterpfad gesperrt sind und keine Allow-Regel Bereiche wieder öffnet." % a("https://www.rfc-editor.org/rfc/rfc9309", "RFC 9309"),
        "Fehlt die robots.txt (HTTP 404 und andere 4xx), gilt laut RFC 9309 alles als erlaubt. Liefert der "
        "Server eine HTML-Seite statt einer robots.txt, zählt sie als fehlerhaft und wird wie eine leere "
        "Datei gewertet. Antworten mit 401, 403, 429, 5xx oder ohne Verbindung fließen nicht in die Anteile ein.",
        "Status dieses Laufs: %s Domains mit robots.txt, %s ohne robots.txt (4xx), %s mit HTML statt robots.txt, "
        "%s mit verweigertem Zugriff, %s mit Serverfehler, %s nicht erreichbar." % tuple(
            de_int(s["robots_classes"].get(k, 0)) for k in
            ("ok", "missing", "html", "access_denied", "server_error", "unreachable")),
        "Die robots.txt ist freiwillig. Sie zeigt den Wunsch des Website-Betreibers, sagt aber nichts darüber, "
        "welche Bots eine Website tatsächlich abrufen oder ob sie sich an die Regeln halten. OpenAI und "
        "Perplexity schreiben selbst, dass ihre Bots für Abrufe auf Nutzeranfrage die robots.txt nicht in "
        "jedem Fall beachten.",
        "Google-Extended und Applebot-Extended sind keine eigenen Crawler, sondern Steuerungs-Token. Laut "
        "Google und Apple wirkt eine Sperre auf die KI-Nutzung, nicht auf die Suche. Manche Websites steuern KI-Bots zusätzlich "
        "über Firewall, CDN oder Meta-Tags. Das erfasst dieser Monitor nicht.",
        "Die Bot-Namen wurden im Dezember 2026 mit der Doku der Anbieter abgeglichen: %s. anthropic-ai steht nicht mehr "
        "in der Doku von Anthropic, wird aber in vielen robots.txt-Dateien noch genannt. Für Bytespider "
        "und cohere-ai gibt es keine offizielle Doku." % ", ".join(
            [a("https://developers.openai.com/api/docs/bots", "OpenAI"),
             a("https://support.claude.com/en/articles/8896518", "Anthropic"),
             a("https://developers.google.com/search/docs/crawling-indexing/google-common-crawlers", "Google"),
             a("https://support.apple.com/en-us/119829", "Apple"),
             a("https://docs.perplexity.ai/guides/bots", "Perplexity"),
             a("https://commoncrawl.org/ccbot", "Common Crawl"),
             a("https://developers.facebook.com/docs/sharing/webmasters/web-crawlers/", "Meta"),
             a("https://developer.amazon.com/amazonbot", "Amazon")]),
    ]))
    out.append(p("Wie es bei deiner eigenen Website aussieht, prüfst du mit dem %s." % a("https://www.seo-head.de/ki-bot-checker/", "KI-Bot-Checker")))
    out.append(p("Wie du einzelne KI-Bots in deiner robots.txt sperrst oder zulässt, zeigt die Anleitung %s." % a("https://www.seo-head.de/technisches-seo/ki-crawler-robots-txt/", "KI-Crawler in der robots.txt steuern")))
    out.append(p("Mehr zum Thema findest du in den Kategorien %s und %s." % (
        a("https://www.seo-head.de/category/ki/", "KI und Websites"),
        a("https://www.seo-head.de/category/technisches-seo/", "technisches SEO"))))
    out.append(p("<strong>Monatlich automatisch aktualisiert.</strong> Letzte Aktualisierung: %s." % date_de))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tranco-csv", help="vorhandene Tranco-CSV statt Download")
    ap.add_argument("--tranco-id", help="bestimmte Tranco-Listen-ID")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--date", default=dt.date.today().isoformat(), help="Datum des Laufs (YYYY-MM-DD)")
    ap.add_argument("--render-only", action="store_true", help="nur page.html aus data/<datum>.json neu erzeugen")
    args = ap.parse_args()

    os.makedirs(DATA_DIR, exist_ok=True)
    data_path = os.path.join(DATA_DIR, "%s.json" % args.date)
    summary_path = os.path.join(DATA_DIR, "summary-%s.json" % args.date)

    if args.render_only:
        with open(data_path, encoding="utf-8") as f:
            data = json.load(f)
        with open(PAGE_PATH, "w", encoding="utf-8") as f:
            f.write(render_page(data["meta"], data["summary"], data["results"], data.get("comparison")))
        print("page.html neu erzeugt aus", data_path)
        return 0

    t0 = time.monotonic()
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    csv_path, tranco_meta = get_tranco(args)
    domains = load_domains(csv_path, args.limit)
    print("Tranco %s: %d Domains (.de/.at/.ch) geladen" % (tranco_meta.get("list_id"), len(domains)), flush=True)
    with open(os.path.join(DATA_DIR, "domains-%s.csv" % args.date), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rank", "domain", "tld"])
        for d in domains:
            w.writerow([d["rank"], d["domain"], d["tld"]])

    results = []
    with cf.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = {ex.submit(check_domain, d): d for d in domains}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            try:
                results.append(fut.result())
            except Exception as exc:
                d = futs[fut]
                results.append({"domain": d["domain"], "rank": d["rank"], "tld": d["tld"],
                                "robots": {"class": "unreachable", "http_status": None, "error": repr(exc)},
                                "bots": {b: {"status": "unknown", "explicit": False} for b in BOT_NAMES},
                                "llms_txt": {"checked": False, "exists": False}})
            if i % 100 == 0:
                print("  %d/%d geprüft (%.0f s)" % (i, len(domains), time.monotonic() - t0), flush=True)
    results.sort(key=lambda r: r["rank"])

    summary = summarize(results)
    runtime = round(time.monotonic() - t0, 1)
    meta = {
        "date": args.date, "started_utc": started, "runtime_seconds": runtime,
        "user_agent": USER_AGENT, "timeout_s": TIMEOUT, "max_workers": MAX_WORKERS,
        "tranco": {k: v for k, v in tranco_meta.items() if k != "source_file"},
        "tranco_file": os.path.relpath(tranco_meta.get("source_file", csv_path), BASE_DIR),
        "tlds": list(TLDS), "limit": args.limit,
        "bots": [{"token": b[0], "vendor": b[1], "purpose": b[2], "group": b[3], "doc": b[4]} for b in BOTS],
        "status_doc": {
            "allowed": "keine wirksame Disallow-Regel fuer den Bot",
            "blocked": "'/' und ein beliebiger Unterpfad gesperrt, keine oeffnenden Allow-Regeln",
            "partial": "teilweise gesperrt (einzelne Pfade gesperrt oder Sperre mit Ausnahmen)",
            "unknown": "robots.txt nicht auswertbar (401/403/429, 5xx, keine Verbindung)",
        },
    }
    prev = find_previous(args.date)
    comparison = compare(prev, results, summary) if prev else None
    summary_out = dict(summary)
    summary_out["meta"] = {k: meta[k] for k in ("date", "started_utc", "runtime_seconds", "tranco", "limit")}
    summary_out["comparison"] = comparison

    with open(data_path, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summary, "comparison": comparison, "results": results},
                  f, ensure_ascii=False, indent=1)
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary_out, f, ensure_ascii=False, indent=2)
    with open(PAGE_PATH, "w", encoding="utf-8") as f:
        f.write(render_page(meta, summary, results, comparison))

    print("Fertig in %.1f s. Geprüft: %d, erreichbar: %d, auswertbar: %d, llms.txt: %d" % (
        runtime, summary["domains_total"], summary["reachable"], summary["evaluable"], summary["llms_txt"]))
    print("Dateien:", data_path, summary_path, PAGE_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
