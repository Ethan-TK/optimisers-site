"""Serves index.html on the local network and stores the shared default colours.

Run:  python server.py [port]
"""
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(ROOT, "index.html")
STORE = os.path.join(ROOT, "default.json")
TOKEN = "/*__BOOT__*/ null"
NTFY_URL = "https://ntfy.sh/optimisers-8313a9dab52d9564"
ADMIN_FILE = os.path.join(ROOT, "admin_token.txt")

COLOUR_KEYS = ["main", "accent", "card", "heading", "body", "muted", "glow", "vig", "photoInk", "btnInk"]
INT_RANGES = {"vigA": (0, 100), "r": (0, 28), "pr": (0, 40), "ghost": (0, 100)}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

lock = threading.Lock()


def admin_token():
    try:
        with open(ADMIN_FILE, encoding="utf-8") as f:
            t = f.read().strip()
        if t:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(18)
    with open(ADMIN_FILE, "w", encoding="utf-8") as f:
        f.write(t)
    return t


ADMIN = admin_token()


def clean(raw):
    """Return a validated copy of a colour state, or None if it is malformed."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k in COLOUR_KEYS:
        v = raw.get(k)
        if v is None and k not in ("main", "accent"):
            out[k] = None
        elif isinstance(v, str) and HEX.match(v):
            out[k] = v.lower()
        else:
            return None
    for k, (lo, hi) in INT_RANGES.items():
        v = raw.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            return None
        out[k] = int(v)
    return out


def load():
    try:
        with open(STORE, encoding="utf-8") as f:
            d = json.load(f)
        return {"state": d.get("state"), "v": int(d.get("v", 0))}
    except (OSError, ValueError):
        return {"state": None, "v": 0}


def save(state):
    with lock:
        d = load()
        d = {"state": state, "v": d["v"] + 1}
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, STORE)
        return d


publish_lock = threading.Lock()


def publish():
    """Commit and push default.json so the GitHub Pages site picks up the new default."""
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        return

    def run(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=60)

    with publish_lock:
        try:
            run("add", "default.json")
            if run("diff", "--cached", "--quiet", "--", "default.json").returncode == 0:
                return
            c = run("commit", "-m", "Update default colours", "--", "default.json")
            p = run("push")
            ok = c.returncode == 0 and p.returncode == 0
            print("  published to GitHub" if ok else "  GitHub publish failed: " + (p.stderr or c.stderr).strip(), flush=True)
            if ok:
                # announce the commit so open pages fetch it straight away instead of waiting for GitHub Pages to rebuild
                sha = run("rev-parse", "HEAD").stdout.strip()
                urllib.request.urlopen(urllib.request.Request(NTFY_URL, data=sha.encode(), method="POST"), timeout=15).read()
                print("  announced %s" % sha[:7], flush=True)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            print("  GitHub publish failed: %s" % e, flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "Optimisers"
    timeout = 10

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        pages = {"/": INDEX, "/index.html": INDEX, "/homepage.html": os.path.join(ROOT, "homepage.html")}
        if path in pages:
            with open(pages[path], encoding="utf-8") as f:
                html = f.read()
            boot = json.dumps(load()).replace("</", "<\\/")
            self._send(200, html.replace(TOKEN, boot).encode("utf-8"), "text/html; charset=utf-8")
        elif re.fullmatch(r"/css/[0-9]{2}\.css", path):
            with open(os.path.join(ROOT, path.lstrip("/")), "rb") as f:
                self._send(200, f.read(), "text/css; charset=utf-8")
        elif path == "/api/default":
            self._json(200, load())
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/default":
            return self._json(404, {"error": "not found"})
        sent = self.headers.get("X-Admin-Token", "")
        if not hmac.compare_digest(sent.encode(), ADMIN.encode()):
            return self._json(403, {"error": "owner only"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 4096:
                raise ValueError
            state = clean(json.loads(self.rfile.read(n)))
        except ValueError:
            state = None
        if state is None:
            return self._json(400, {"error": "invalid colours"})
        d = save(state)
        print("  default updated by %s (v%d)" % (self.client_address[0], d["v"]), flush=True)
        threading.Thread(target=publish, daemon=True).start()
        self._json(200, d)

    def log_message(self, *args):
        pass


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("0.0.0.0", p), Handler)
            break
        except OSError:
            continue
    else:
        sys.exit("no free port found")
    print("Serving on port %d" % p)
    print("  this laptop:  http://localhost:%d" % p)
    for ip in lan_ips():
        print("  on the wifi:  http://%s:%d" % (ip, p))
    print("  owner link (lets you set the shared default with `): http://localhost:%d/?admin=%s" % (p, ADMIN))
    sys.stdout.flush()
    httpd.serve_forever()


if __name__ == "__main__":
    main()
