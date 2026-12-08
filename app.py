import re
import time
from collections import deque

import requests
from flask import Flask, Response, request

# The site that will be shown on YOUR Wasmer URL
ROOT_DOMAIN = "quranjourney.online"
TARGET = "https://rahisachudok.quranjourney.online"
TARGET_HOST = "rahisachudok.quranjourney.online"

# Your home page ("/") shows this page from the target site
START_PATH = ""
BASE_HREF = "/"

# Other quranjourney.online subdomains are reached through this prefix, e.g. /__h/api.quranjourney.online/...
PREFIX = "/__h/"

app = Flask(__name__)

# Last requests handled (for /__log). Kept in memory only; no cookies or request bodies are stored.
LOG = deque(maxlen=80)


def log(*parts):
    LOG.append(time.strftime("%H:%M:%S") + "  " + "  ".join(str(p) for p in parts))

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]
SKIP_REQUEST_HEADERS = {"host", "accept-encoding", "content-length", "connection", "x-forwarded-for", "x-forwarded-proto", "x-real-ip", "forwarded"}
SKIP_RESPONSE_HEADERS = {
    "content-length", "content-encoding", "transfer-encoding", "connection",
    "x-frame-options", "content-security-policy", "content-security-policy-report-only",
    "strict-transport-security", "set-cookie", "access-control-allow-origin",
    "access-control-allow-credentials",
}
TEXT_TYPES = ("text/html", "text/css", "javascript", "application/json", "text/xml", "application/xml", "text/plain")
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# matches https://host, http://host, //host (and the JSON-escaped form https:\/\/host)
URL_RE = re.compile(r"(?:https?:)?(\\?/\\?/)((?:[a-z0-9-]+\.)*" + re.escape(ROOT_DOMAIN) + r")", re.I)


def host_ok(host):
    host = host.lower()
    return host == ROOT_DOMAIN or host.endswith("." + ROOT_DOMAIN)


def _sub(m):
    slashes, host = m.group(1), m.group(2).lower()
    escaped = "\\" in slashes
    if host == TARGET_HOST:
        return ""
    prefix = PREFIX.replace("/", "\\/") if escaped else PREFIX
    return prefix + host


def rewrite(text):
    # Point absolute links (to quranjourney.online and its subdomains) back at this site
    return URL_RE.sub(_sub, text)


def add_base_tag(html):
    tag = f'<base href="{BASE_HREF}">'
    if re.search(r"<head[^>]*>", html, flags=re.I):
        return re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + tag, html, count=1, flags=re.I)
    return tag + html


@app.route("/__check")
def check():
    """Open /__check on your site to see what quranjourney.online answers to your server."""
    lines = []
    try:
        r = requests.get(
            f"{TARGET}/{START_PATH}",
            headers={"User-Agent": DEFAULT_UA, "Accept": "text/html", "Accept-Encoding": "identity"},
            allow_redirects=False,
            timeout=25,
        )
        lines.append(f"Status: {r.status_code}")
        for k in ("server", "content-type", "location", "cf-mitigated", "cf-ray"):
            if k in r.headers:
                lines.append(f"{k}: {r.headers[k]}")
        lines.append("")
        lines.append(r.text[:600])
    except Exception as e:
        lines.append(f"Could not reach {TARGET}: {e}")
    return Response("\n".join(lines), mimetype="text/plain")


@app.route("/__log")
def show_log():
    """Open /__log right after clicking connect, then send the text to Claude."""
    text = "\n".join(LOG) if LOG else "(nothing logged yet - open the site, click connect, then reload /__log)"
    return Response(text, mimetype="text/plain")


@app.route("/", defaults={"path": ""}, methods=METHODS)
@app.route("/<path:path>", methods=METHODS)
def proxy(path):
    host = TARGET_HOST
    is_home = path == ""
    upstream_path = START_PATH if is_home else path

    if path.startswith("__h/"):
        parts = path.split("/", 2)
        host = parts[1].lower() if len(parts) > 1 else ""
        upstream_path = parts[2] if len(parts) > 2 else ""
        is_home = False
        if not host_ok(host):
            return Response("Not allowed", status=403)

    base = f"https://{host}"
    url = f"{base}/{upstream_path}"
    if request.query_string:
        url += "?" + request.query_string.decode("utf-8", "ignore")

    headers = {k: v for k, v in request.headers if k.lower() not in SKIP_REQUEST_HEADERS}
    headers.setdefault("User-Agent", DEFAULT_UA)
    headers["Host"] = host
    headers["Origin"] = base
    headers["Referer"] = base + "/"
    headers["Accept-Encoding"] = "identity"

    try:
        r = requests.request(
            request.method,
            url,
            headers=headers,
            data=request.get_data(),
            allow_redirects=False,
            timeout=25,
        )
    except Exception as e:
        log("ERROR", request.method, url, str(e)[:200])
        return Response(f"Could not reach {base}: {e}", status=502)

    note = ""
    if request.headers.get("Upgrade", "").lower() == "websocket":
        note = "  [browser asked for a WEBSOCKET - not supported]"
    snippet = ""
    if r.status_code >= 400 or "json" in r.headers.get("content-type", "").lower():
        snippet = "  body: " + r.text[:160].replace("\n", " ")
    log(r.status_code, request.method, f"{host}/{upstream_path}"[:110], r.headers.get("content-type", "")[:30], note, snippet)

    out_headers = []
    for k, v in r.headers.items():
        if k.lower() in SKIP_RESPONSE_HEADERS:
            continue
        if k.lower() == "location":
            v = rewrite(v) or "/"
        out_headers.append((k, v))

    # Cookies: drop the Domain attribute so they stick to this site
    try:
        cookies = r.raw.headers.getlist("Set-Cookie")
    except Exception:
        cookies = []
    for c in cookies:
        parts = [p for p in c.split(";") if not p.strip().lower().startswith("domain=")]
        out_headers.append(("Set-Cookie", ";".join(parts)))

    ctype = r.headers.get("content-type", "").lower()
    if any(t in ctype for t in TEXT_TYPES):
        text = rewrite(r.content.decode(r.encoding or "utf-8", "replace"))
        if is_home and "text/html" in ctype:
            text = add_base_tag(text)
        body = text.encode("utf-8")
    else:
        body = r.content

    return Response(body, status=r.status_code, headers=out_headers)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
