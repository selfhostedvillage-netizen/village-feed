#!/usr/bin/env python3
"""Self Hosted Village daily news digest -> Discord.

Fetches the last ~24h of items from free, no-login sources, dedupes against
seen.json, scores/filters them, groups into sections and builds a Discord
webhook payload (embeds). Nothing is posted unless --post is given.

Usage:
  python3 digest.py --dry-run            # print only, no state written
  python3 digest.py --dry-run --json     # also print the webhook JSON
  python3 digest.py --post               # post to Discord, then update seen.json
  python3 digest.py --post --force       # post even if already posted today
Webhook URL: env DISCORD_WEBHOOK_URL or file .webhook (same folder as this script).
After a successful --post, last_posted.json is written with today's date in
America/Los_Angeles. A later --post the same day exits 0 without posting,
unless --force is given. This stops GitHub Actions and the homelab timer
from both posting on the same day.
Summaries are taken from each source's own title/description text only.
"""
import argparse, html, json, math, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "seen.json")
WEBHOOK_FILE = os.path.join(HERE, ".webhook")
LAST_POSTED_FILE = os.path.join(HERE, "last_posted.json")
PT = ZoneInfo("America/Los_Angeles")
UA = "linux:shv-news-digest:1.0 (by /u/selfhostedvillage; Self Hosted Village nonprofit)"
NOW = datetime.now(timezone.utc)

SECTIONS = ["New apps", "Homelab projects", "Security", "Stack news"]
EMOJI = {"New apps": "🆕", "Homelab projects": "🛠️", "Security": "🔒", "Stack news": "📰"}
PER_SECTION = 5
TOTAL_MAX = 15
SUMMARY_MAX = 170
EMBED_DESC_MAX = 3800      # Discord hard limit 4096; stay under
EMBED_TOTAL_MAX = 5500     # Discord hard limit 6000 across all embeds
CONTENT_MAX = 1900         # Discord hard limit 2000

REDDIT_SUBS = ["selfhosted", "homelab", "homeassistant", "HomeNetworking", "netsec", "sysadmin"]
LEMMY = [  # (instance, community)
    ("lemmy.world", "selfhosted"), ("sh.itjust.works", "selfhosted"),
    ("lemmy.world", "homelab"), ("lemmy.world", "homeassistant"),
    ("lemmy.world", "netsec"), ("lemmy.world", "sysadmin"),
]
HN_QUERIES = ["self-hosted", "selfhosted", "homelab", "open source alternative", "self-hosting"]
GH_TOPICS = ["self-hosted", "selfhosted", "homelab"]
RELEASE_REPOS = [
    "jellyfin/jellyfin", "immich-app/immich", "home-assistant/core", "nextcloud/server",
    "opnsense/core", "traefik/traefik", "goauthentik/authentik", "paperless-ngx/paperless-ngx",
    "Kareadita/Kavita", "advplyr/audiobookshelf", "dani-garcia/vaultwarden", "AdguardTeam/AdGuardHome",
    "pi-hole/pi-hole", "portainer/portainer", "louislam/uptime-kuma", "caddyserver/caddy",
    "sonarr/Sonarr", "Radarr/Radarr", "Prowlarr/Prowlarr", "seerr-team/seerr", "ollama/ollama",
    "open-webui/open-webui", "tailscale/tailscale", "wg-easy/wg-easy", "grafana/grafana",
    "go-gitea/gitea", "hoarder-app/hoarder"
]
STACK_KW = [
    "proxmox", "truenas", "jellyfin", "plex", "nextcloud", "home assistant", "homeassistant", "pfsense",
    "opnsense", "docker", "traefik", "authentik", "immich", "sonarr", "radarr", "prowlarr", "jellyseerr",
    "overseerr", "unraid", "wireguard", "tailscale", "caddy", "nginx", "vaultwarden", "bitwarden",
    "pi-hole", "pihole", "adguard", "portainer", "grafana", "ollama", "open webui", "qbittorrent",
    "synology", "qnap", "ubiquiti", "unifi", "mikrotik", "esxi", "vmware", "ceph", "zfs", "kubernetes",
    "k3s", "gitea", "forgejo", "paperless", "searxng", "keycloak", "openwrt", "openssh", "openssl",
    "nas", "reverse proxy", "self-hosted", "selfhosted", "self hosted", "homelab", "home lab",
    "audiobookshelf", "kavita", "navidrome", "mealie", "n8n", "uptime kuma", "crowdsec", "fail2ban",
    "wi-fi", "wifi", "access point", "10gbe", "poe", "vlan", "zigbee", "z-wave", "matter", "esphome",
    "linux", "debian", "ubuntu", "podman", "lxc", "kvm", "qemu", "smb", "samba", "nfs", "redis",
    "postgres", "mariadb", "mysql", "sqlite", "git", "ssh", "tls", "letsencrypt", "cloudflare",
]
# Matching uses word boundaries so e.g. "git" does not match "digital".
SECURITY_KW = ["cve-", "vulnerab", "exploit", "zero-day", "0-day", "rce", "remote code execution",
               "ransomware", "backdoor", "malware", "breach", "authentication bypass", "privilege escalation",
               "security advisory", "security update", "security patch", "supply chain", "actively exploited"]
NEWAPP_KW = ["i built", "i made", "i created", "we built", "released", "release:", "launch", "introducing",
             "announcing", "show hn", "open source", "open-source", "alternative to", "new app", "v1.0", "1.0",
             "beta", "self-hosted", "selfhosted", "i wrote", "just open", "open sourced"]
HOMELAB_KW = ["homelab", "home lab", "rack", "my setup", "build", "mini pc", "nuc", "raspberry pi", "nas build",
              "cluster", "power usage", "10gbe", "proxmox", "diy", "project", "upgrade"]


# ---------------------------------------------------------------- helpers
def log(*a):
    print(*a, file=sys.stderr)


def http_get(url, timeout=25, headers=None, retries=1):
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 404, 400):
                break
            time.sleep(2)
        except Exception as e:  # noqa
            last = e
            time.sleep(2)
    raise RuntimeError(str(last))


def strip_html(s):
    s = s or ""
    s = re.sub(r"(?is)<(script|style|pre)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def one_line(text, n=SUMMARY_MAX):
    text = strip_html(text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—|")
    if not text:
        return ""
    m = re.match(r"(.{40,%d}?[.!?])(\s|$)" % n, text)
    if m:
        return m.group(1)
    if len(text) <= n:
        return text
    return text[: n - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def parse_dt(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def has_kw(text, kws):
    t = text.lower()
    for k in kws:
        if re.search(r"(?<![a-z0-9])" + re.escape(k) + (r"" if k.endswith(("-", ":")) else r"(?![a-z0-9])"), t):
            return True
    return False


def parse_feed(xml_text):
    """Return list of dict(title, link, desc, date) from RSS or Atom."""
    xml_text = re.sub(r'\sxmlns(:\w+)?="[^"]+"', "", xml_text, count=0)
    xml_text = re.sub(r"<(/?)(\w+):(\w+)", r"<\1\2_\3", xml_text)
    root = ET.fromstring(xml_text.encode("utf-8"))
    out = []
    for it in list(root.iter("item")) + list(root.iter("entry")):
        def g(tag):
            e = it.find(tag)
            return (e.text or "").strip() if e is not None and e.text else ""
        link = g("link")
        if not link:
            le = it.find("link")
            if le is not None:
                link = le.get("href", "")
        desc = g("description") or g("summary") or g("content") or g("content_encoded")
        date = parse_dt(g("pubDate") or g("published") or g("updated") or g("dc_date"))
        out.append({"title": html.unescape(strip_html(g("title"))), "link": link, "desc": desc, "date": date,
                    "guid": g("guid") or g("id") or link})
    return out


# ---------------------------------------------------------------- item model
def make_item(source, section, title, url, summary, ts, score, uid=None):
    return {"source": source, "section": section, "title": re.sub(r"\s+", " ", title).strip(),
            "url": url, "summary": summary, "ts": ts, "score": score, "id": uid or url}


def classify_post(title, text, default):
    blob = f"{title} {text[:400]}"
    if has_kw(blob, SECURITY_KW):
        return "Security"
    return default


def eng_score(points, comments=0):
    return math.log1p(max(points, 0)) * 2 + math.log1p(max(comments, 0))


# ---------------------------------------------------------------- sources
def src_reddit(since):
    """Reddit blocks many datacenter IPs (403/429). Try .json then .rss per sub; stop early if blocked."""
    items, errs = [], []
    for sub in REDDIT_SUBS:
        try:
            data = json.loads(http_get(f"https://www.reddit.com/r/{sub}/top.json?t=day&limit=15&raw_json=1", retries=0))
            for c in data["data"]["children"]:
                d = c["data"]
                if d.get("stickied") or d.get("over_18"):
                    continue
                ts = datetime.fromtimestamp(d["created_utc"], timezone.utc)
                if ts < since:
                    continue
                items.append(reddit_item(sub, d["title"], "https://www.reddit.com" + d["permalink"],
                                         d.get("selftext", "") or "", ts, d.get("score", 0), d.get("num_comments", 0)))
        except Exception as e:
            err1 = str(e)
            try:
                feed = parse_feed(http_get(f"https://www.reddit.com/r/{sub}/top/.rss?t=day", retries=0))
                for rank, f in enumerate(feed[:8]):
                    if f["date"] and f["date"] < since:
                        continue
                    # RSS has no score; use rank in the day's top list as an engagement proxy
                    items.append(reddit_item(sub, f["title"], f["link"], f["desc"], f["date"] or NOW,
                                             max(40 - rank * 5, 5), 0))
            except Exception as e2:
                errs.append(f"r/{sub}: json={err1}; rss={e2}")
                if "403" in err1 or "429" in str(e2):
                    errs.append("looks like this IP is blocked/rate-limited by Reddit; skipping remaining subs")
                    break
        time.sleep(2)
    if errs:
        if not items:
            raise RuntimeError(" | ".join(errs))
        log("  (reddit partial failures:", " | ".join(errs) + ")")
    return items


def reddit_item(sub, title, url, text, ts, score, comments):
    default = {"selfhosted": "Stack news", "homelab": "Homelab projects", "homeassistant": "Stack news",
               "HomeNetworking": "Homelab projects", "netsec": "Security", "sysadmin": "Stack news"}[sub]
    if sub == "selfhosted" and has_kw(title, NEWAPP_KW):
        default = "New apps"
    if sub == "sysadmin" and not (has_kw(title, SECURITY_KW) or has_kw(title, STACK_KW[:60])):
        return None
    sec = classify_post(title, text, default)
    summ = one_line(text) if text else ""
    if not summ:
        summ = f"Top post on r/{sub} today ({score} points, {comments} comments)." if comments else f"Top post on r/{sub} today."
    return make_item(f"r/{sub}", sec, title, url, summ, ts, eng_score(score, comments) + 2)


def src_lemmy(since):
    items, errs = [], []
    for inst, comm in LEMMY:
        try:
            feed = parse_feed(http_get(f"https://{inst}/feeds/c/{comm}.xml?sort=New"))
        except Exception as e:
            errs.append(f"{comm}@{inst}: {e}")
            continue
        for f in feed:
            if not f["date"] or f["date"] < since:
                continue
            pts = cm = 0
            m = re.search(r"(-?\d+) points", f["desc"])
            if m:
                pts = int(m.group(1))
            m = re.search(r"(\d+) comments", f["desc"])
            if m:
                cm = int(m.group(1))
            body = re.sub(r"(?is)^.*?\d+ comments</a>(<br\s*/?>)?", "", f["desc"], count=1)
            body = re.sub(r"(?is)<a href=[^>]*>https?://[^<]*</a>", "", body, count=1)
            default = {"selfhosted": "Stack news", "homelab": "Homelab projects", "homeassistant": "Stack news",
                       "netsec": "Security", "sysadmin": "Stack news"}[comm]
            if comm == "selfhosted" and has_kw(f["title"], NEWAPP_KW):
                default = "New apps"
            if comm == "sysadmin" and not (has_kw(f["title"], SECURITY_KW) or has_kw(f["title"], STACK_KW[:60])):
                continue
            if pts < 3 and default != "New apps":
                continue
            sec = classify_post(f["title"], body, default)
            summ = one_line(body) or f"Posted to c/{comm} on {inst} ({pts} points, {cm} comments)."
            items.append(make_item(f"Lemmy c/{comm}", sec, f["title"], f["link"], summ, f["date"],
                                   eng_score(pts, cm) + 1.5))
    if errs and not items:
        raise RuntimeError("; ".join(errs))
    if errs:
        log("  (lemmy partial failures:", "; ".join(errs) + ")")
    return items


def src_hn(since):
    items, seen = [], set()
    ts_min = int(since.timestamp())
    for q in HN_QUERIES:
        url = ("https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=40&query="
               + urllib.parse.quote(q) + "&numericFilters=" + urllib.parse.quote(f"created_at_i>{ts_min},points>=3"))
        data = json.loads(http_get(url))
        for h in data["hits"]:
            oid = h["objectID"]
            if oid in seen:
                continue
            seen.add(oid)
            title = h.get("title") or ""
            text = (h.get("story_text") or "")
            blob = title + " " + text[:300]
            if not has_kw(blob, STACK_KW):
                continue
            link = f"https://news.ycombinator.com/item?id={oid}"
            ts = datetime.fromtimestamp(h["created_at_i"], timezone.utc)
            default = "New apps" if has_kw(title, ["show hn"] + NEWAPP_KW) else "Stack news"
            sec = classify_post(title, text, default)
            if sec == "Stack news" and has_kw(title, ["homelab", "home lab", "rack", "my setup", "nas"]):
                sec = "Homelab projects"
            summ = one_line(text) or f"Hacker News story ({h.get('points', 0)} points, {h.get('num_comments', 0)} comments)"
            if h.get("url"):
                summ = summ if text else summ + f"; links to {urllib.parse.urlparse(h['url']).netloc}."
            items.append(make_item("Hacker News", sec, title, link, summ, ts,
                                   eng_score(h.get("points", 0), h.get("num_comments", 0)) + 1))
    return items


def src_github_new(since):
    items, seen = [], set()
    d = (NOW - timedelta(days=7)).strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    for t in GH_TOPICS:
        q = f"topic:{t} created:>{d} stars:>=25"
        url = "https://api.github.com/search/repositories?per_page=15&sort=stars&q=" + urllib.parse.quote(q)
        data = json.loads(http_get(url, headers=headers))
        for r in data["items"]:
            if r["id"] in seen or r.get("fork") or r.get("archived"):
                continue
            seen.add(r["id"])
            desc = r.get("description") or ""
            if not desc:
                continue
            ts = parse_dt(r["created_at"])
            lang = r.get("language")
            summ = one_line(desc)
            if lang:
                summ += f" ({lang}, ★{r['stargazers_count']})"
            else:
                summ += f" (★{r['stargazers_count']})"
            items.append(make_item("GitHub", "Homelab projects" if t == "homelab" else "New apps",
                                   r["full_name"], r["html_url"], summ, ts, eng_score(r["stargazers_count"]) + 0.5))
    return items


def src_awesome(since):
    feed = parse_feed(http_get("https://github.com/awesome-selfhosted/awesome-selfhosted-data/commits/master.atom"))
    items = []
    for f in feed:
        if not f["date"] or f["date"] < since:
            continue
        m = re.match(r"\s*(Add|Added)\s+(.+?)(\s*\(#\d+\))?\s*$", f["title"].splitlines()[0] if f["title"] else "", re.I)
        if not m:
            continue
        name = m.group(2)
        items.append(make_item("awesome-selfhosted", "New apps", f"{name} added to awesome-selfhosted", f["link"],
                               f"Newly added to the awesome-selfhosted list (commit: “{one_line(f['title'], 100)}”).",
                               f["date"], 9))
    return items


def src_feed(name, url, default, since, keyword_filter=False, base=3.0):
    items = []
    for f in parse_feed(http_get(url)):
        if not f["date"] or f["date"] < since:
            continue
        blob = f["title"] + " " + strip_html(f["desc"])[:400]
        if keyword_filter and not (has_kw(blob, STACK_KW) or has_kw(blob, SECURITY_KW)):
            continue
        sec = classify_post(f["title"], strip_html(f["desc"]), default)
        summ = one_line(f["desc"])
        if "paid subscriber" in summ.lower():
            summ = ""
        items.append(make_item(name, sec, f["title"], f["link"], summ or f"New from {name}.", f["date"], base))
    return items


def src_selfhst(since):
    # weekly newsletter drops on Fridays; accept the last 7 days (dedupe prevents repeats)
    return src_feed("selfh.st", "https://selfh.st/rss/", "Stack news", NOW - timedelta(days=7), base=8)


def src_noted(since):
    return src_feed("Noted", "https://noted.lol/rss/", "Stack news", since, base=4)


def src_sth(since):
    return src_feed("ServeTheHome", "https://www.servethehome.com/feed/", "Homelab projects", since, keyword_filter=True, base=3)


def src_bleeping(since):
    items = src_feed("BleepingComputer", "https://www.bleepingcomputer.com/feed/", "Security", since, keyword_filter=True, base=4)
    return [i for i in items if has_kw(i["title"] + " " + i["summary"], STACK_KW)]


def src_kev(since):
    data = json.loads(http_get("https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json", timeout=60))
    since_k = NOW - timedelta(days=7)
    items = []
    for v in data["vulnerabilities"]:
        d = parse_dt(v["dateAdded"] + "T00:00:00+00:00")
        if not d or d < since_k:
            continue
        blob = f"{v['vendorProject']} {v['product']}"
        if not has_kw(blob, STACK_KW):
            continue
        cve = v["cveID"]
        items.append(make_item("CISA KEV", "Security", f"{cve}: {v['vendorProject']} {v['product']} exploited in the wild",
                               f"https://nvd.nist.gov/vuln/detail/{cve}",
                               one_line(v.get("shortDescription", "") or v.get("vulnerabilityName", "")) +
                               " (added to CISA Known Exploited Vulnerabilities)", d, 14, uid=cve))
    return items


def src_ghsa(since):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    d = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    data = []
    for sev in ("critical", "high"):
        url = (f"https://api.github.com/advisories?type=reviewed&per_page=100&severity={sev}&published="
               + urllib.parse.quote(d + ".." + (NOW + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), safe=""))
        data += json.loads(http_get(url, headers=headers))
    items = []
    for a in data:
        pk = " ".join((v.get("package") or {}).get("name", "") for v in (a.get("vulnerabilities") or []))
        blob = f"{a.get('summary', '')} {pk} {a.get('source_code_location') or ''}"
        if not has_kw(blob, STACK_KW[:62]):
            continue
        ts = parse_dt(a["published_at"])
        items.append(make_item("GitHub Advisory", "Security", f"{a['ghsa_id']}: {a['summary']}", a["html_url"],
                               f"{a['severity'].capitalize()} severity advisory" +
                               (f" ({a['cve_id']})" if a.get("cve_id") else "") + f" affecting {one_line(pk, 60) or 'a GitHub project'}.",
                               ts, 12 if a["severity"] == "critical" else 10, uid=a["ghsa_id"]))
    return items


def src_releases(since):
    """Uses each repo's public releases.atom (no API rate limit). Only stable-looking minor/major releases,
    or releases whose notes mention a security fix."""
    items, errs = [], []
    for repo in RELEASE_REPOS:
        try:
            feed = parse_feed(http_get(f"https://github.com/{repo}/releases.atom", timeout=40))
        except Exception as e:
            errs.append(f"{repo}: {e}")
            continue
        for f in feed[:5]:
            if not f["date"] or f["date"] < since:
                continue
            tag = urllib.parse.unquote(f["link"].rsplit("/", 1)[-1])
            if has_kw(tag, ["rc", "beta", "alpha", "nightly", "dev", "preview", "pre"]):
                continue
            body = strip_html(f["desc"])
            sec_note = has_kw(body[:1500], ["cve-", "security fix", "security fixes", "security update", "security advisory", "vulnerability"])
            t = tag.lstrip("vV")
            if re.search(r"\d(a|b|rc)\d*$", t):
                continue
            minor = bool(re.fullmatch(r"\d+(\.\d+)?(\.0)?", t))
            if not (minor or sec_note):
                continue
            first = one_line(body, 140)
            summ = ("Release notes reference a security fix/CVE. " if sec_note else "") + (first or f"New release {tag} on GitHub.")
            items.append(make_item("GitHub Releases", "Security" if sec_note else "Stack news",
                                   f"{repo.split('/')[1]} {tag} released", f["link"], summ.strip(), f["date"],
                                   6 + (3 if sec_note else 0)))
        time.sleep(0.3)
    if errs:
        log("  (release feeds failed:", "; ".join(errs[:5]) + ")")
    if errs and not items and len(errs) == len(RELEASE_REPOS):
        raise RuntimeError("; ".join(errs[:3]))
    return items


SOURCES = [
    ("Reddit (json/rss)", src_reddit), ("Lemmy", src_lemmy), ("Hacker News (Algolia)", src_hn),
    ("GitHub new repos", src_github_new), ("awesome-selfhosted commits", src_awesome),
    ("selfh.st", src_selfhst), ("Noted.lol", src_noted), ("ServeTheHome", src_sth),
    ("BleepingComputer", src_bleeping), ("CISA KEV", src_kev), ("GitHub Advisories", src_ghsa),
    ("GitHub Releases", src_releases),
]


# ---------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    cutoff = (NOW - timedelta(days=30)).timestamp()
    state = {k: v for k, v in state.items() if v >= cutoff}
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=0, sort_keys=True)
    os.replace(tmp, STATE_FILE)


def today_pt():
    return datetime.now(PT).strftime("%Y-%m-%d")


def already_posted_today():
    try:
        with open(LAST_POSTED_FILE) as f:
            data = json.load(f)
        return str(data.get("date", "")) == today_pt()
    except Exception:
        return False


def save_last_posted():
    tmp = LAST_POSTED_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"date": today_pt()}, f, indent=0)
        f.write("\n")
    os.replace(tmp, LAST_POSTED_FILE)


def norm_url(u):
    u = re.sub(r"^https?://(www\.|old\.)?", "", u.strip().lower())
    return u.split("#")[0].rstrip("/")


# ---------------------------------------------------------------- select
def select(items, seen):
    uniq, keys = [], set()
    for it in items:
        if it is None or not it["title"] or not it["url"]:
            continue
        k = norm_url(it["id"])
        tk = re.sub(r"\W+", "", it["title"].lower())[:60]
        if k in seen or k in keys or ("t:" + tk) in keys or ("t:" + tk) in seen:
            continue
        keys.update([k, "t:" + tk])
        uniq.append(it)
    # recency nudge: newer items rank a little higher
    for it in uniq:
        age_h = max((NOW - it["ts"]).total_seconds() / 3600, 0)
        it["rank"] = it["score"] + max(0, 2 - age_h / 12)
    by = {s: sorted([i for i in uniq if i["section"] == s], key=lambda x: -x["rank"])[:PER_SECTION] for s in SECTIONS}
    chosen = [i for s in SECTIONS for i in by[s]]
    while len(chosen) > TOTAL_MAX:
        # drop the lowest-ranked item from the largest section (keeps every section represented)
        biggest = max(SECTIONS, key=lambda s: (len(by[s]), -min([i["rank"] for i in by[s]] or [0])))
        low = min(by[biggest], key=lambda x: x["rank"])
        by[biggest].remove(low)
        chosen.remove(low)
    return by


# ---------------------------------------------------------------- render
def fmt_item(it):
    title = it["title"].replace("[", "(").replace("]", ")")
    if len(title) > 110:
        title = title[:109].rstrip() + "…"
    summ = it["summary"]
    line = f"• **[{title}]({it['url']})**"
    if summ:
        line += f"\n  {summ} *({it['source']})*"
    else:
        line += f" *({it['source']})*"
    return line


MEMBERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "members.json")
INVITE_CODE = "PVztm7aaf7"


def member_stats():
    """Return (count, delta_or_None, prev_date) using the public invite endpoint. Never raises."""
    try:
        d = json.loads(http_get(f"https://discord.com/api/v10/invites/{INVITE_CODE}?with_counts=true"))
        count = int(d["approximate_member_count"])
    except Exception as e:
        log(f"[FAIL] member count: {str(e)[:150]}")
        return None, None, None
    prev = None
    if os.path.exists(MEMBERS_FILE):
        try:
            prev = json.load(open(MEMBERS_FILE))
        except Exception:
            prev = None
    delta = count - int(prev["count"]) if prev and "count" in prev else None
    return count, delta, (prev or {}).get("date")


def save_members(count):
    if count is not None:
        json.dump({"count": count, "date": today_pt()}, open(MEMBERS_FILE, "w"))


def members_line(count, delta):
    if count is None:
        return ""
    if delta is None:
        return f"\n👋 The Village has **{count}** members."
    if delta > 0:
        return f"\n👋 **+{delta}** new member{'s' if delta != 1 else ''} since yesterday. The Village is now **{count}** strong. Welcome!"
    if delta == 0:
        return f"\n👋 The Village is **{count}** members strong."
    return f"\n👋 The Village is **{count}** members strong ({delta} since yesterday)."


def build_payload(by, mline=""):
    total = sum(len(v) for v in by.values())
    today = datetime.now(PT).strftime("%A, %b %d")
    counts = ", ".join(f"{len(by[s])} {s.lower()}" for s in SECTIONS if by[s])
    content = f"📡 **Village Feed — {today}**{mline}\nToday's pick: {total} items ({counts}). Click a title for details."
    embeds, used = [], 0
    colors = {"New apps": 0x57F287, "Homelab projects": 0xFEE75C, "Security": 0xED4245, "Stack news": 0x5865F2}
    for s in SECTIONS:
        if not by[s]:
            continue
        lines, desc = [], ""
        for it in by[s]:
            cand = fmt_item(it)
            if len(desc) + len(cand) + 1 > EMBED_DESC_MAX or used + len(desc) + len(cand) > EMBED_TOTAL_MAX:
                break
            desc += ("\n" if desc else "") + cand
        used += len(desc) + len(s) + 2
        embeds.append({"title": f"{EMOJI[s]} {s}", "description": desc, "color": colors[s]})
    footer = {"text": "Auto-generated from public sources. Titles and summaries are taken from the originals — always check the link."}
    if embeds:
        embeds[-1]["footer"] = footer
    payload = {"username": "Village Feed", "content": content[:CONTENT_MAX], "embeds": embeds[:10],
               "allowed_mentions": {"parse": []}}
    # sanity checks against Discord limits
    assert len(payload["content"]) <= 2000
    assert len(payload["embeds"]) <= 10
    for e in payload["embeds"]:
        assert len(e["description"]) <= 4096 and len(e["title"]) <= 256
    assert sum(len(e["title"]) + len(e["description"]) + len(e.get("footer", {}).get("text", "")) for e in payload["embeds"]) <= 6000
    return payload


def to_markdown(payload):
    out = [payload["content"], ""]
    for e in payload["embeds"]:
        out += [f"### {e['title']}", e["description"], ""]
        if e.get("footer"):
            out.append(f"_{e['footer']['text']}_")
    return "\n".join(out)


def post(payload):
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not url and os.path.exists(WEBHOOK_FILE):
        url = open(WEBHOOK_FILE).read().strip()
    if not url:
        sys.exit("No webhook: set DISCORD_WEBHOOK_URL or create .webhook next to digest.py")
    if not re.match(r"^https://(discord|discordapp)\.com/api/webhooks/", url):
        sys.exit("Webhook URL does not look like a Discord webhook URL")
    data = json.dumps(payload).encode()
    for attempt in range(3):
        req = urllib.request.Request(url + "?wait=true", data=data,
                                     headers={"Content-Type": "application/json", "User-Agent": UA}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(json.loads(e.read().decode() or "{}").get("retry_after", 2)) + 0.5)
                continue
            sys.exit(f"Discord rejected the post: HTTP {e.code} {e.read().decode()[:300]}")
    sys.exit("Discord rate-limited the post 3 times")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="print only (default); does not write seen.json")
    g.add_argument("--post", action="store_true", help="post to Discord webhook and update seen.json")
    ap.add_argument("--hours", type=float, default=24, help="lookback window in hours (default 24)")
    ap.add_argument("--json", action="store_true", help="also print the webhook JSON")
    ap.add_argument("--only", help="comma-separated substrings of source names to run (testing)")
    ap.add_argument("--ignore-seen", action="store_true", help="do not filter against seen.json")
    ap.add_argument("--mark-seen", action="store_true", help="with --dry-run: record shown items in seen.json")
    ap.add_argument("--force", action="store_true", help="with --post: post even if last_posted.json is already today (PT)")
    a = ap.parse_args()

    if a.post and not a.force and already_posted_today():
        log(f"Already posted today ({today_pt()} Pacific). Skipping. Use --force to post anyway.")
        return

    since = NOW - timedelta(hours=a.hours)
    seen = {} if a.ignore_seen else load_state()
    items, health = [], []
    for name, fn in SOURCES:
        if a.only and not any(x.lower() in name.lower() for x in a.only.split(",")):
            continue
        try:
            got = [i for i in fn(since) if i]
            items += got
            health.append((name, "ok", len(got)))
            log(f"[ok]   {name}: {len(got)} candidate items")
        except Exception as e:
            health.append((name, "FAIL", str(e)[:150]))
            log(f"[FAIL] {name}: {str(e)[:200]}")
    by = select(items, seen)
    total = sum(len(v) for v in by.values())
    mcount, mdelta, _ = member_stats()
    mline = members_line(mcount, mdelta)
    if total == 0:
        log("Nothing new to report.")
        print("(no new items)")
        if a.post and mcount is not None and mdelta:
            post({"username": "Village Feed", "content": f"📡 **Village Feed — {datetime.now(PT).strftime('%A, %b %d')}**{mline}\nNo new headlines today.", "allowed_mentions": {"parse": []}})
            save_members(mcount)
            save_last_posted()
        return
    payload = build_payload(by, mline)
    print(to_markdown(payload))
    if a.json:
        print("\n--- webhook JSON ---\n" + json.dumps(payload, indent=2, ensure_ascii=False))
    log(f"\n{total} items; content {len(payload['content'])} chars; {len(payload['embeds'])} embeds; "
        f"largest embed {max(len(e['description']) for e in payload['embeds'])} chars")
    if a.post:
        status = post(payload)
        log(f"Posted to Discord (HTTP {status}).")
        save_members(mcount)
        save_last_posted()
        state = load_state()
        for s in SECTIONS:
            for it in by[s]:
                state[norm_url(it["id"])] = NOW.timestamp()
                state["t:" + re.sub(r"\W+", "", it["title"].lower())[:60]] = NOW.timestamp()
        save_state(state)
    else:
        log("DRY RUN — nothing posted." + (" Recorded as seen." if a.mark_seen else ""))
        if a.mark_seen:
            state = load_state()
            for s in SECTIONS:
                for it in by[s]:
                    state[norm_url(it["id"])] = NOW.timestamp()
            save_state(state)


if __name__ == "__main__":
    main()
