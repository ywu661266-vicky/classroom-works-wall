#!/usr/bin/env python3
"""课堂作品墙 · 在线版单端口服务（零第三方依赖）

大屏: GET /
学员上传页: GET /u
状态: GET /api/state
上传文件: POST /api/put?g=&c=&n=&fn=&mime=  (body 为原始文件字节)
提交链接/文字: POST /api/submit
删除作品: POST /api/del
评分: POST /api/score
配置: POST /api/config
清空: POST /api/reset
打包下载: GET /api/export
皮肤与背景: GET /api/bg, GET /bg, POST /api/bg, POST /api/bg/del, GET /assets/<name>
"""

import io
import json
import mimetypes
import os
import re
import threading
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
UPLOAD_DIR = os.path.join(ROOT, "uploads")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
ASSETS_DIR = os.path.join(ROOT, "assets")
ASSETS_WHITELIST = {"sanya-bg.jpg"}
BG_META = os.path.join(DATA_DIR, "bg.json")
PORT = int(os.environ.get("PORT", "8848"))
MAX_BYTES = 200 * 1024 * 1024  # 单个作品 200 MB
MAX_BG_BYTES = 10 * 1024 * 1024  # 自定义背景 10 MB
SKINS = {"ocean", "sanya", "redgold", "she"}
LOCK = threading.RLock()

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(ASSETS_DIR, exist_ok=True)

DEFAULT_STATE = {
    "title": "实训营 · 作品墙",
    "subtitle": "每组每个环节上传 1 个作品，手机扫码即可提交",
    "groups": [{"id": f"g{i}", "name": f"第{i}组"} for i in range(1, 7)],
    "challenges": [{"id": f"c{i}", "name": f"挑战{'一二三四五六'[i-1]}"} for i in range(1, 4)],
    "works": {},
    "scores": {},
    "skin": "ocean",
    "updated": 1,
}


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                s = json.load(f)
            for k in ("title", "subtitle", "groups", "challenges", "works", "scores", "skin", "updated"):
                s.setdefault(k, DEFAULT_STATE[k])
            if s.get("skin") not in SKINS:
                s["skin"] = "ocean"
            return s
        except Exception:
            pass
    s = json.loads(json.dumps(DEFAULT_STATE))
    save_state(s)
    return s


def save_state(s):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def bump(s):
    s["updated"] = int(s.get("updated", 1)) + 1
    save_state(s)
    return s


def safe_name(name):
    """保留安全扩展名，丢弃路径信息"""
    name = os.path.basename(str(name or ""))
    ext = os.path.splitext(name)[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
        ext = ""
    return ext


def origin_of(handler):
    host = handler.headers.get("Host", "")
    return "http://" + host if host else ""


def valid_gc(s, g, c):
    return any(x["id"] == g for x in s["groups"]) and any(x["id"] == c for x in s["challenges"])


def remove_upload(url):
    if isinstance(url, str) and url.startswith("/files/"):
        fn = os.path.basename(url[len("/files/"):])
        p = os.path.join(UPLOAD_DIR, fn)
        if os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "ClassroomWall/1.0"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args), flush=True)

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _file(self, relpath, ctype):
        p = os.path.join(ROOT, relpath)
        if not os.path.isfile(p):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        with open(p, "rb") as f:
            data = f.read()
        return self._send(200, data, ctype)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 4 * 1024 * 1024:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    # ---------------- GET ----------------
    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        with LOCK:
            s = load_state()
            if path in ("/", "/index.html"):
                return self._file("index.html", "text/html; charset=utf-8")
            if path in ("/u", "/u/", "/upload.html"):
                return self._file("upload.html", "text/html; charset=utf-8")
            if path == "/api/state":
                out = dict(s)
                out["lan_url"] = origin_of(self)  # 兼容旧字段；前端优先使用 location.origin
                return self._send(200, out)
            if path == "/api/export":
                return self.export_zip(s)
            if path == "/api/bg":
                return self._send(200, self.bg_info())
            if path == "/bg":
                return self.serve_bg()
            if path.startswith("/assets/"):
                return self.serve_asset(path[len("/assets/"):])
            if path.startswith("/files/"):
                return self.serve_file(path[len("/files/"):])
            if path == "/favicon.ico":
                return self._send(204, b"")
            return self._send(404, {"error": "not found"})

    def serve_file(self, name):
        name = os.path.basename(unquote(name))
        p = os.path.join(UPLOAD_DIR, name)
        if not name or not os.path.isfile(p):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        size = os.path.getsize(p)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng and rng.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                a, b = m.group(1), m.group(2)
                if a:
                    start = int(a)
                    end = int(b) if b else size - 1
                elif b:
                    start = max(0, size - int(b))
                start = max(0, min(start, size - 1))
                end = max(start, min(end, size - 1))
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "public, max-age=3600")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start)
            rem = length
            while rem > 0:
                chunk = f.read(min(65536, rem))
                if not chunk:
                    break
                self.wfile.write(chunk)
                rem -= len(chunk)

    def bg_info(self):
        if not os.path.exists(BG_META):
            return {"url": ""}
        try:
            with open(BG_META, "r", encoding="utf-8") as f:
                m = json.load(f)
            fn = os.path.basename(m.get("file", ""))
            p = os.path.join(DATA_DIR, fn)
            if not fn or not os.path.isfile(p):
                return {"url": ""}
            return {"url": "/bg?v=" + str(int(os.path.getmtime(p)))}
        except Exception:
            return {"url": ""}

    def serve_bg(self):
        if not self.bg_info()["url"]:
            return self._send(404, "not found", "text/plain; charset=utf-8")
        with open(BG_META, "r", encoding="utf-8") as f:
            m = json.load(f)
        p = os.path.join(DATA_DIR, os.path.basename(m["file"]))
        with open(p, "rb") as f:
            data = f.read()
        return self._send(200, data, m.get("mime") or "image/jpeg",
                          {"Cache-Control": "public, max-age=86400"})

    def serve_asset(self, name):
        name = os.path.basename(unquote(name))
        if name not in ASSETS_WHITELIST:
            return self._send(404, "not found", "text/plain; charset=utf-8")
        p = os.path.join(ASSETS_DIR, name)
        if not os.path.isfile(p):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        with open(p, "rb") as f:
            data = f.read()
        return self._send(200, data, mimetypes.guess_type(name)[0] or "image/jpeg",
                          {"Cache-Control": "public, max-age=86400"})

    def api_bg(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BG_BYTES:
            return self._send(400, {"error": "背景图需小于 10 MB"})
        data = self.rfile.read(n)
        if data.startswith(b"\xff\xd8\xff"):
            ext, mime = "jpg", "image/jpeg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext, mime = "png", "image/png"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            ext, mime = "webp", "image/webp"
        else:
            return self._send(400, {"error": "只支持 JPG / PNG / WebP 图片"})
        self.api_bg_del(silent=True)
        fn = "bg_" + uuid.uuid4().hex[:10] + "." + ext
        p = os.path.join(DATA_DIR, fn)
        with open(p, "wb") as f:
            f.write(data)
        with open(BG_META, "w", encoding="utf-8") as f:
            json.dump({"file": fn, "mime": mime}, f)
        return self._send(200, {"ok": True, "url": "/bg?v=" + str(int(os.path.getmtime(p)))})

    def api_bg_del(self, silent=False):
        if os.path.exists(BG_META):
            try:
                with open(BG_META, "r", encoding="utf-8") as f:
                    fn = os.path.basename(json.load(f).get("file", ""))
                p = os.path.join(DATA_DIR, fn)
                if fn and os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass
            try:
                os.remove(BG_META)
            except OSError:
                pass
        if not silent:
            return self._send(200, {"ok": True})

    def export_zip(self, s):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("state.json", json.dumps(s, ensure_ascii=False, indent=2))
            for fn in sorted(os.listdir(UPLOAD_DIR)):
                p = os.path.join(UPLOAD_DIR, fn)
                if os.path.isfile(p):
                    z.write(p, "uploads/" + fn)
        body = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="classroom-works.zip"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------------- POST ----------------
    def do_POST(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        with LOCK:
            s = load_state()
            try:
                if path == "/api/put":
                    return self.api_put(s, qs)
                if path == "/api/submit":
                    return self.api_submit(s, self._json_body())
                if path == "/api/del":
                    return self.api_del(s, self._json_body())
                if path == "/api/score":
                    return self.api_score(s, self._json_body())
                if path == "/api/config":
                    return self.api_config(s, self._json_body())
                if path == "/api/skin":
                    return self.api_skin(s, self._json_body())
                if path == "/api/bg":
                    return self.api_bg()
                if path == "/api/bg/del":
                    return self.api_bg_del()
                if path == "/api/reset":
                    return self.api_reset(s)
                return self._send(404, {"error": "not found"})
            except Exception as e:
                return self._send(400, {"error": str(e)})

    def api_put(self, s, qs):
        g = (qs.get("g") or [""])[0]
        c = (qs.get("c") or [""])[0]
        if not valid_gc(s, g, c):
            return self._send(400, {"error": "无效的组别或环节"})
        total = int(self.headers.get("Content-Length") or 0)
        if total <= 0:
            return self._send(400, {"error": "空文件"})
        if total > MAX_BYTES:
            return self._send(413, {"error": "文件超过 200 MB"})
        fn = (qs.get("fn") or [""])[0]
        name = (qs.get("n") or [""])[0] or os.path.splitext(fn)[0] or "作品"
        mime = (qs.get("mime") or [""])[0] or mimetypes.guess_type(fn)[0] or "application/octet-stream"
        disk = uuid.uuid4().hex + safe_name(fn)
        out = os.path.join(UPLOAD_DIR, disk)
        rem = total
        with open(out, "wb") as f:
            while rem > 0:
                chunk = self.rfile.read(min(262144, rem))
                if not chunk:
                    break
                f.write(chunk)
                rem -= len(chunk)
        key = g + "|" + c
        old = s["works"].get(key)
        if old:
            remove_upload(old.get("url"))
        s["works"][key] = {
            "g": g, "c": c, "kind": "file",
            "url": "/files/" + disk,
            "name": name[:200],
            "mime": mime,
            "filename": os.path.basename(fn)[:200],
            "size": total,
            "ts": int(s["updated"]) + 1,
        }
        bump(s)
        return self._send(200, {"ok": True, "key": key})

    def api_submit(self, s, b):
        g, c = b.get("g"), b.get("c")
        if not valid_gc(s, g, c):
            return self._send(400, {"error": "无效的组别或环节"})
        kind = b.get("kind") or "link"
        key = g + "|" + c
        old = s["works"].get(key)
        if old:
            remove_upload(old.get("url"))
        w = {
            "g": g, "c": c, "kind": kind,
            "name": str(b.get("name") or "")[:200],
            "ts": int(s["updated"]) + 1,
        }
        if kind == "link":
            url = str(b.get("url") or "").strip()
            if not re.match(r"^https?://", url, re.I):
                return self._send(400, {"error": "请填写以 http:// 或 https:// 开头的链接"})
            w["url"] = url[:2000]
            w["note"] = str(b.get("note") or "")[:500]
        elif kind == "text":
            w["body"] = str(b.get("body") or "")[:20000]
        else:
            return self._send(400, {"error": "不支持的类型"})
        s["works"][key] = w
        bump(s)
        return self._send(200, {"ok": True, "key": key})

    def api_del(self, s, b):
        key = str(b.get("g")) + "|" + str(b.get("c"))
        old = s["works"].pop(key, None)
        if old:
            remove_upload(old.get("url"))
        s["scores"].pop(key, None)
        bump(s)
        return self._send(200, {"ok": True})

    def api_score(self, s, b):
        key = str(b.get("g")) + "|" + str(b.get("c"))
        v = b.get("v")
        if v:
            s["scores"][key] = max(0, min(100, float(v)))
        else:
            s["scores"].pop(key, None)
        bump(s)
        return self._send(200, {"ok": True})

    def api_config(self, s, b):
        groups = [str(x).strip() for x in (b.get("groups") or []) if str(x).strip()]
        chals = [str(x).strip() for x in (b.get("challenges") or []) if str(x).strip()]
        if not groups or not chals:
            return self._send(400, {"error": "小组和环节都不能为空"})
        old_g = [x["id"] for x in s["groups"]]
        old_c = [x["id"] for x in s["challenges"]]
        new_g = [{"id": f"g{i+1}", "name": n[:60]} for i, n in enumerate(groups)]
        new_c = [{"id": f"c{i+1}", "name": n[:60]} for i, n in enumerate(chals)]
        works, scores = {}, {}
        for k, w in s["works"].items():
            gg, cc = (k.split("|") + ["", ""])[:2]
            if gg in old_g and cc in old_c:
                ni, ci = old_g.index(gg), old_c.index(cc)
                if ni < len(new_g) and ci < len(new_c):
                    nk = new_g[ni]["id"] + "|" + new_c[ci]["id"]
                    w["g"], w["c"] = new_g[ni]["id"], new_c[ci]["id"]
                    works[nk] = w
        for k, v in s["scores"].items():
            gg, cc = (k.split("|") + ["", ""])[:2]
            if gg in old_g and cc in old_c:
                ni, ci = old_g.index(gg), old_c.index(cc)
                if ni < len(new_g) and ci < len(new_c):
                    scores[new_g[ni]["id"] + "|" + new_c[ci]["id"]] = v
        s["title"] = str(b.get("title") or "作品墙")[:100]
        s["subtitle"] = str(b.get("subtitle") or "")[:200]
        skin = str(b.get("skin") or s.get("skin") or "ocean")
        s["skin"] = skin if skin in SKINS else "ocean"
        s["groups"], s["challenges"], s["works"], s["scores"] = new_g, new_c, works, scores
        bump(s)
        return self._send(200, {"ok": True})

    def api_skin(self, s, b):
        skin = str(b.get("skin") or "ocean")
        if skin not in SKINS:
            return self._send(400, {"error": "未知皮肤"})
        if s.get("skin") != skin:
            s["skin"] = skin
            bump(s)
        return self._send(200, {"ok": True, "skin": skin})

    def api_reset(self, s):
        s["works"], s["scores"] = {}, {}
        for fn in os.listdir(UPLOAD_DIR):
            p = os.path.join(UPLOAD_DIR, fn)
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        bump(s)
        return self._send(200, {"ok": True})


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"课堂作品墙已启动: http://0.0.0.0:{PORT}", flush=True)
    srv.serve_forever()
