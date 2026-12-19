"""TeraTube gateway: tiny stdlib-only WSGI app that resolves TeraBox share links
with your own ndus cookie and returns the JSON shape TeraTube's External API expects."""
import gzip
import json
import os
import re
import urllib.parse
import urllib.request
import zlib

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"


def cookie_header(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    if "\t" in raw:  # Netscape cookie file
        pairs = []
        for line in raw.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            c = line.split("\t")
            if len(c) >= 7:
                pairs.append(f"{c[5].strip()}={c[6].strip()}")
        return "; ".join(pairs)
    return raw if "=" in raw else f"ndus={raw}"


def http_get(url: str, cookie: str, referer: str = "") -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": cookie,
        **({"Referer": referer} if referer else {}),
    })
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = resp.read()
        enc = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in enc:
            data = gzip.decompress(data)
        elif "deflate" in enc:
            data = zlib.decompress(data)
        return data


def normalize_surl(text: str) -> str:
    text = (text or "").strip()
    m = re.search(r"/s/([A-Za-z0-9_-]+)", text)
    if m:
        raw = m.group(1)
        return raw[1:] if raw.startswith("1") else raw
    m = re.search(r"[?&]surl=([A-Za-z0-9_-]+)", text)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{12,}", text):
        return text
    return ""


def quality_from_height(h):
    if not h:
        return "HD"
    if h >= 2160:
        return "4K"
    if h >= 1440:
        return "1440p"
    if h >= 1080:
        return "1080p"
    if h >= 720:
        return "720p"
    if h >= 480:
        return "480p"
    return "360p"


def to_int(v):
    try:
        return int(str(v).strip())
    except Exception:
        return 0


def resolve(url: str, cookie_raw: str) -> dict:
    cookie = cookie_header(cookie_raw)
    if not cookie:
        return {"status": "error", "message": "COOKIE_JSON is not configured on this deployment."}
    surl = normalize_surl(url)
    if not surl:
        return {"status": "error", "message": "Invalid TeraBox share URL."}
    page = http_get(f"https://dm.terabox.app/sharing/link?surl={urllib.parse.quote(surl)}", cookie, "https://www.terabox.app/").decode("utf-8", "ignore")
    m = re.search(r'fn%28%22([A-Za-z0-9_\-]+)%22%29', page)
    if not m:
        return {"status": "error", "message": "TeraBox did not return a session token. Refresh your cookie."}
    tok = m.group(1)
    q = urllib.parse.urlencode({"app_id": "250528", "jsToken": tok, "site_referer": "https://www.terabox.app/", "shorturl": surl, "root": "1"})
    api = http_get(f"https://dm.terabox.app/share/list?{q}", cookie, f"https://dm.terabox.app/sharing/link?surl={surl}&clearCache=1").decode("utf-8", "ignore")
    data = json.loads(api)
    if data.get("errno") not in (0, None):
        return {"status": "error", "message": f"TeraBox errno {data.get('errno')} (link may be expired or password protected)."}
    out = []
    for e in data.get("list") or []:
        if str(e.get("isdir", "0")) == "1":
            continue
        name = e.get("server_filename") or "file"
        cat = str(e.get("category", "4"))
        is_video = cat == "1" or name.lower().endswith((".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"))
        thumbs = e.get("thumbs") or {}
        thumb = thumbs.get("url3") or thumbs.get("url2") or thumbs.get("url1") if isinstance(thumbs, dict) else ""
        dlink = e.get("dlink") or ""
        item = {
            "name": name,
            "server_filename": name,
            "size": to_int(e.get("size")),
            "fs_id": str(e.get("fs_id", "")),
            "type": "video" if is_video else "file",
            "is_dir": "0",
            "path": e.get("path") or ("/" + name),
            "file_path": e.get("path") or ("/" + name),
            "quality": quality_from_height(to_int(e.get("height"))),
            "duration": to_int(e.get("duration")),
            "width": to_int(e.get("width")),
            "height": to_int(e.get("height")),
            "thumbnail": thumb,
            "stream_url": dlink if is_video else "",
            "download_url": dlink,
            "fast_dlink": dlink,
            "normal_dlink": dlink,
        }
        out.append(item)
    if not out:
        return {"status": "error", "message": "No files in this share."}
    return {"status": "success", "total_files": len(out), "total_folders": "0", "list": out}


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    qs = urllib.parse.parse_qs(environ.get("QUERY_STRING", ""))

    def respond(code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        start_response(f"{code} OK", [("Content-Type", "application/json; charset=utf-8"), ("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")])
        return [body]

    if method == "OPTIONS":
        start_response("204 No Content", [("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"), ("Access-Control-Allow-Headers", "Content-Type")])
        return [b""]
    if path == "/proxy":
        try:
            u = (qs.get("u") or [""])[0]
            a = int((qs.get("a") or ["0"])[0])
            b = int((qs.get("b") or [str(a + 262143)])[0])
            cookie = cookie_header(os.environ.get("COOKIE_JSON", ""))
            if not u.startswith("http"):
                start_response("400 Bad Request", [("Content-Type", "text/plain"), ("Access-Control-Allow-Origin", "*")])
                return [b"bad url"]
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Cookie": cookie, "Referer": "https://dm.terabox.app/", "Range": f"bytes={a}-{b}", "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = resp.read(4600000)
                code = resp.status
                cr = resp.headers.get("Content-Range") or f"bytes {a}-{a + len(data) - 1}/*"
                ct = resp.headers.get("Content-Type") or "video/mp4"
            start_response(f"{code} OK", [("Content-Type", ct), ("Content-Range", cr), ("Content-Length", str(len(data))), ("Accept-Ranges", "bytes"), ("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")])
            return [data]
        except Exception as exc:
            msg = f"proxy error: {type(exc).__name__}: {str(exc)[:140]}".encode()
            start_response("502 Bad Gateway", [("Content-Type", "text/plain"), ("Access-Control-Allow-Origin", "*")])
            return [msg]
    if path == "/health":
        return respond(200, {"status": "healthy"})
    if path in ("/", "/api"):
        target = (qs.get("url") or [""])[0]
        if not target and qs.get("resolve"):
            surl = (qs.get("surl") or [""])[0]
            target = "https://terabox.com/s/" + surl
        if method == "POST":
            try:
                length = int(environ.get("CONTENT_LENGTH") or 0)
                raw = environ["wsgi.input"].read(length)
                j = json.loads(raw.decode("utf-8") or "{}")
                target = j.get("url") or j.get("surl") or target
            except Exception:
                pass
        if not target:
            return respond(400, {"status": "error", "message": "Pass ?url=... or POST {\"url\":\"...\"}."})
        try:
            result = resolve(target, os.environ.get("COOKIE_JSON", ""))
        except Exception as exc:
            result = {"status": "error", "message": f"Gateway error: {type(exc).__name__}: {str(exc)[:160]}"}
        return respond(200 if result.get("status") == "success" else 400, result)
    return respond(404, {"status": "error", "message": "Not found"})


if __name__ == "__main__":
    from wsgiref.simple_server import make_server
    make_server("127.0.0.1", int(os.environ.get("PORT", "5000")), app).serve_forever()
