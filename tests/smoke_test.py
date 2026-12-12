#!/usr/bin/env python3
# SPDX-License-Identifier: MIT  (see LICENSE)
"""
Smoke test for Hearthvault. Run:  python tests/smoke_test.py

Starts a fake AI backend (OpenAI-compatible, plus Ollama's /api/tags, /api/ps, /api/pull and /api/delete) and the app
on free ports, then checks the API end to end: chats, streaming, thinking, stats, Stop,
Regenerate, errors, search, export, backends, API keys and the security checks.
Also runs tests/markdown_test.js when Node.js is installed.
"""

import base64
import http.client
import json
import os
import re
import sqlite3
import urllib.parse
import zlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import hearthvault as app  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
from native_adapter import NativeWriter, to_openai  # noqa: E402

FAILS = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ------------------------------------------------------------------------------- fake backend

SECRET = "sk-test-123"


class FakeAI(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    seen = []
    pulled = []          # models "downloaded" through /api/pull
    update_files = {}    # "GitHub" files for Check for updates

    def log_message(self, *a):
        pass

    def send_json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/updates/"):          # stands in for raw.githubusercontent.com in update checks
            body = FakeAI.update_files.get(self.path[len("/updates/"):])
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/secure/") and self.headers.get("Authorization") != "Bearer " + SECRET:
            return self.send_json({"error": {"message": "bad key"}}, 401)
        if self.path.endswith("/v1/models"):
            return self.send_json({"data": [{"id": "tiny"}, {"id": "slow"}, {"id": "broken"}]})
        if self.path == "/api/tags":
            return self.send_json({"models": [{"name": "tiny:1b", "size": 1_300_000_000,
                                               "details": {"parameter_size": "1B", "quantization_level": "Q4_K_M"}}]
                                   + [{"name": n, "size": 2_000_000, "details": {"parameter_size": "2B"}} for n in FakeAI.pulled]})
        if self.path == "/api/ps":
            return self.send_json({"models": [{"name": "tiny:1b", "size": 100, "size_vram": 100},
                                              {"name": "bigprompt", "size": 100, "size_vram": 100, "context_length": 4096}]})
        port = self.server.server_address[1]
        if self.path.startswith("/searx/search?"):          # a SearXNG server
            q = urllib.parse.parse_qs(self.path.split("?", 1)[1])
            if q.get("format") != ["json"]:
                return self.send_json({"error": "format"}, 403)
            return self.send_json({"query": q["q"][0], "unresponsive_engines": [], "results": [
                {"title": "Maine <b>Coon</b> care", "url": f"http://127.0.0.1:{port}/page.html", "content": "Brush often"},
                {"title": "Other", "url": f"http://127.0.0.1:{port}/file.pdf", "content": "A PDF"},
                {"title": "Not a web address", "url": "javascript:alert(1)", "content": "x"}]})
        if self.path.startswith("/deadsearx/search?"):
            return self.send_json({"results": [], "unresponsive_engines": [["duckduckgo", "timeout"]]})
        if self.path == "/gzip.html":
            import gzip as _gz
            FakeAI.seen_headers = dict(self.headers)
            body = _gz.compress(b"<html><head><title>Packed</title></head><body><p>This page arrived compressed with gzip, "
                                b"and the reader unpacked it correctly.</p></body></html>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            return self.wfile.write(body)
        if self.path == "/page.html":
            html = ("<html><head><title>Coon Care Guide</title><script>var secret=1;</script><style>p{}</style></head>"
                    "<body><nav>Menu Home About</nav><h1>Caring for Maine Coons</h1><p>Brush them twice a week.</p>"
                    "<ul><li>Big food bowl</li></ul><footer>Copyright</footer></body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            return self.wfile.write(html)
        if self.path == "/empty.html":          # like a JavaScript-only page
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            return self.wfile.write(b"<html><head><script>render()</script></head><body><div id=app></div></body></html>")
        if self.path == "/forbidden":
            return self.send_json({"error": "bots not allowed"}, 403)
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{port}/page.html")
            self.end_headers()
            return
        if self.path in ("/file.pdf", "/scanned.pdf", "/report"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream" if self.path == "/report" else "application/pdf")
            self.end_headers()
            return self.wfile.write(make_pdf([]) if self.path == "/scanned.pdf" else make_pdf(
                ["Harbor Bridge inspection", "The welds on span 3 are cracked.", "Repairs take about eight months."],
                compress=True))
        if self.path == "/file.zip":
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.end_headers()
            return self.wfile.write(b"PK\x03\x04")
        self.send_json({"error": "nope"}, 404)

    def do_DELETE(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/delete" and body.get("model") in FakeAI.pulled:
            FakeAI.pulled.remove(body["model"])
            return self.send_json({})
        self.send_json({"error": f"model '{body.get('model')}' not found"}, 404)

    def pull(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()

        def line(obj):
            self.wfile.write((json.dumps(obj) + "\n").encode())
            self.wfile.flush()
        line({"status": "pulling manifest"})
        if body["model"] == "nosuch:1b":
            return line({"error": "pull model manifest: file does not exist"})
        for done in (0, 1_000_000, 2_000_000):
            line({"status": "pulling abc", "digest": "sha256:abc", "total": 2_000_000, "completed": done})
            time.sleep(0.05)
        line({"status": "pulling def", "digest": "sha256:def", "total": 500, "completed": 500})
        FakeAI.pulled.append(body["model"])
        line({"status": "success"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/pull":
            return self.pull(body)
        if self.path == "/api/show":            # Ollama: what a model can do, and its shape (for the context that fits)
            info = {"general.architecture": "qwen3", "qwen3.block_count": 36, "qwen3.attention.head_count": 32,
                    "qwen3.attention.head_count_kv": 8, "qwen3.attention.key_length": 128,
                    "qwen3.attention.value_length": 128, "qwen3.context_length": 40960}
            return self.send_json({"capabilities": ["completion", "vision"] if body["model"].startswith("seer")
                                   else ["completion"], "model_info": info if body["model"] == "tiny:1b" else {}})
        native = self.path == "/api/chat"        # Ollama's own chat, as Hearthvault uses it for Ollama backends
        if native:
            body = to_openai(body)
        notes = []                               # the date and time Hearthvault puts before the newest question
        for m in body.get("messages") or []:
            if m["role"] == "user" and isinstance(m["content"], str) and m["content"].startswith("(Sent on "):
                note, _, m["content"] = m["content"].partition(".)\n\n")
                notes.append(note + ".)")
            elif m["role"] == "user" and isinstance(m["content"], list):
                for part in m["content"]:
                    if part.get("type") == "text" and part["text"].startswith("(Sent on "):
                        note, _, part["text"] = part["text"].partition(".)\n\n")
                        notes.append(note + ".)")
        body["time_notes"] = notes
        FakeAI.seen.append(body)
        model = body.get("model")
        def fail(message, code):
            return self.send_json({"error": message} if native else {"error": {"message": message}}, code)

        if model == "broken":
            return fail("model 'broken' not found", 404)
        if model == "notools" and body.get("tools"):
            return fail("registry.ollama.ai/library/notools does not support tools", 400)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson" if native else "text/event-stream")
        self.end_headers()
        writer = NativeWriter(self.wfile, model) if native else None

        def chunk(obj):
            if writer:
                return writer.chunk(obj)
            self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())
            self.wfile.flush()

        def finish():
            if writer:
                return writer.done()
            self.wfile.write(b"data: [DONE]\n\n")

        try:
            names = [t["function"]["name"] for t in body.get("tools") or []]
            if body["messages"][0]["content"].startswith("You check a chat"):     # the export's private details check
                said = body["messages"][-1]["content"]
                hits = [w for w in ("Ben has asthma", "invented words") if w in said or w == "invented words"]
                chunk({"choices": [{"delta": {"content": "\n".join(json.dumps({"text": h, "kind": "health"}) for h in hits)}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}})
                finish()
                return
            if model == "claimer":                 # says it saved something, without saving anything
                chunk({"choices": [{"delta": {"content": "Okay, I\u2019ve saved that to your household memory."}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}})
                finish()
                return
            if model == "rememberer" and "save_memory" in names:
                tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
                if not tool_msgs:            # suggest one memory per sentence after "remember that"
                    said = body["messages"][-1]["content"].split("emember that", 1)[-1]
                    facts = [f.strip() + "." for f in said.split(".") if f.strip()]
                    for i, fact in enumerate(facts):
                        chunk({"choices": [{"delta": {"tool_calls": [{"index": i, "id": f"m{i}", "type": "function",
                                                                      "function": {"name": "save_memory",
                                                                                   "arguments": json.dumps({"text": fact})}}]}}]})
                else:
                    chunk({"choices": [{"delta": {"content": "Noted: " + " / ".join(m["content"] for m in tool_msgs)}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3}})
                finish()
                return
            if model == "searcher" and body.get("tools"):
                tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
                if not tool_msgs:            # 1: search, with the arguments sent in two pieces
                    chunk({"choices": [{"delta": {"content": "Let me look that up."}}]})
                    query = body["messages"][-1]["content"]
                    args = json.dumps({"query": query})
                    chunk({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_a", "type": "function",
                                                                  "function": {"name": "web_search", "arguments": args[:9]}}]}}]})
                    chunk({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[9:]}}]}}]})
                elif len(tool_msgs) == 1 and "http" in tool_msgs[0]["content"]:   # 2: read the first result
                    url = re.search(r"https?://\S+", tool_msgs[0]["content"]).group(0)
                    chunk({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_b", "type": "function",
                                                                  "function": {"name": "read_page", "arguments": {"url": url}}}]}}]})
                else:                        # 3: answer from what came back
                    chunk({"choices": [{"delta": {"content": "ANSWER from: " + tool_msgs[-1]["content"][:300]}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 5}})
            elif model in ("repeater", "asker") and body.get("tools"):
                n = sum(1 for m in body["messages"] if m["role"] == "tool")
                plan = ["Same Words", "same  words"] if model == "repeater" else ["first thing", "second thing"]
                if n < len(plan):
                    chunk({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": f"q{n}", "function": {
                        "name": "web_search", "arguments": json.dumps({"query": plan[n]})}}]}}]})
                else:
                    chunk({"choices": [{"delta": {"content": "Answer after searching."}}]})
            elif model == "reader" and body.get("tools"):
                n = sum(1 for m in body["messages"] if m["role"] == "tool")
                port = self.server.server_address[1]
                plan = ["/page.html", "/page.html", "/empty.html", "/empty.html"]
                if n < len(plan):
                    chunk({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": f"r{n}", "function": {
                        "name": "read_page", "arguments": json.dumps({"url": f"http://127.0.0.1:{port}{plan[n]}"})}}]}}]})
                else:
                    chunk({"choices": [{"delta": {"content": "Done reading."}}]})
            elif model in ("thinkonly", "cutoff"):      # ran out of room: before answering, or part way
                chunk({"choices": [{"delta": {"reasoning": "Thinking about it and"}}]})
                if model == "cutoff":
                    chunk({"choices": [{"delta": {"content": "Half an ans"}}]})
                chunk({"choices": [{"delta": {}, "finish_reason": "length"}]})
            elif model == "slow":
                for i in range(200):
                    chunk({"choices": [{"delta": {"content": f"word{i} "}}]})
                    time.sleep(0.03)
            elif model == "bigprompt":
                chunk({"choices": [{"delta": {"content": "That was a lot to read."}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 4096, "completion_tokens": 6}})
            else:
                last = body["messages"][-1]["content"]
                if isinstance(last, list):        # a message with pictures
                    pictures = sum(1 for p in last if p.get("type") == "image_url")
                    last = "".join(p.get("text", "") for p in last) + f" [{pictures} picture(s)]"
                chunk({"choices": [{"delta": {"reasoning": "Let me think. "}}]})
                chunk({"choices": [{"delta": {"content": "You said: "}}]})
                chunk({"choices": [{"delta": {"content": last}}]})
                chunk({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7}})
            finish()
        except (BrokenPipeError, ConnectionResetError):
            pass


# ---------------------------------------------------------------------------------- helpers

def png_rows(png):
    """The rows of a 1-bit PNG Hearthvault wrote (filter 0 on every row), packed, without the filter bytes."""
    import struct
    i, idat, width, height = 8, b"", 0, 0
    while i < len(png):
        n, kind = struct.unpack(">I", png[i:i + 4])[0], png[i + 4:i + 8]
        if kind == b"IHDR":
            width, height = struct.unpack(">II", png[i + 8:i + 16])
        elif kind == b"IDAT":
            idat += png[i + 8:i + 8 + n]
        i += 12 + n
    raw, stride = zlib.decompress(idat), (width + 7) // 8
    return b"".join(raw[r * (stride + 1) + 1:(r + 1) * (stride + 1)] for r in range(height))


def make_pdf(lines, compress=False, encrypt=False):
    """A small PDF with one page of text in Helvetica (no lines: a page with no text, like a scan)."""
    import zlib
    ops = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(
        "(%s) Tj T*" % l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for l in lines) + " ET"
    stream = ops.encode("latin-1")
    extra = b""
    if compress:
        stream, extra = zlib.compress(stream), b" /Filter /FlateDecode"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Length %d%s >>\nstream\n" % (len(stream), extra) + stream + b"\nendstream"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R%s >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1, b" /Encrypt 9 0 R /ID [<ab><ab>]" if encrypt else b"", xref)
    return bytes(out)


def make_raw_pdf(content, fonts):
    """A one-page PDF from a content stream and font objects ({"F1": b"<< ... >>", ...}; a font may use
    "STREAM:" + bytes for a ToUnicode map, given as (dict, cmap bytes))."""
    objs, names = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", None], {}
    for name, font in fonts.items():
        if isinstance(font, tuple):        # (font dict with %d for its map, ToUnicode map)
            objs.append(b"<< /Length %d >>\nstream\n" % len(font[1]) + font[1] + b"\nendstream")
            objs.append(font[0] % (len(objs)))
        else:
            objs.append(font)
        names[name] = len(objs)
    objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    fonts_ref = b" ".join(b"/%s %d 0 R" % (n.encode(), i) for n, i in names.items())
    objs[2] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << %s >> >> /Contents %d 0 R >>"
               % (fonts_ref, len(objs)))
    out = bytearray(b"%PDF-1.4\n")
    for i, o in enumerate(objs, 1):
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n%%%%EOF\n" % (len(objs) + 1)
    return bytes(out)


def make_docx(paragraphs):
    import io
    import zipfile
    body = "".join(f"<w:p><w:r><w:t xml:space=\"preserve\">{t}</w:t></w:r></w:p>" for t in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c63f8cf"
                    "c0f01f0005000201a5d8b2c90000000049454e44ae426082")

class Client:
    def __init__(self, port):
        self.port = port

    def req(self, method, path, body=None, headers=None, raw=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        text = r.read().decode("utf-8", "replace")
        c.close()
        if raw:
            return r, text
        try:
            return r.status, json.loads(text)
        except ValueError:
            return r.status, text

    def stream(self, chat_id, body):
        r, text = self.req("POST", f"/api/chats/{chat_id}/send", body, raw=True)
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
        return r.status, events


def main():
    tmp = Path(tempfile.mkdtemp(prefix="lac_test_"))
    try:
        run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    node = shutil.which("node")
    if node:
        print("\nMarkdown renderer")
        r = subprocess.run([node, str(ROOT / "tests" / "markdown_test.js")], capture_output=True, text=True)
        print("  " + (r.stdout.strip() or r.stderr.strip()).replace("\n", "\n  "))
        check(r.returncode == 0, "markdown_test.js passes")
    else:
        print("\n(Node.js not found: skipped tests/markdown_test.js)")
    print("\nPage in a browser")
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "ui_test.py")], capture_output=True, text=True)
    out = "\n".join(l for l in r.stdout.splitlines() if l.startswith("  "))
    print(out or r.stderr.strip()[-2000:])
    check(r.returncode == 0, "ui_test.py passes")
    print()
    if FAILS:
        print(f"{len(FAILS)} check(s) FAILED")
        sys.exit(1)
    print("All checks passed.")


def run(tmp):
    print("Helpers")
    check(app.where_is("http://127.0.0.1:11434/v1") == "local", "127.0.0.1 is this PC")
    check(app.where_is("http://localhost:1234/v1") == "local", "localhost is this PC")
    check(app.where_is("http://192.168.1.20:11434/v1") == "network", "192.168.x is your network")
    check(app.where_is("http://gpu-box:11434/v1") == "network", "a bare host name is your network")
    check(app.where_is("https://api.example.com/v1") == "internet", "a public name is the internet")
    check(app.where_is("http://8.8.8.8/v1") == "internet", "a public IP is the internet")
    check(app.normalise_url(" 127.0.0.1:1234/v1/ ") == "http://127.0.0.1:1234/v1", "addresses are tidied")
    check(app.safe_filename('a/b:c*?"<>|  d_e') == "abc d e", "file names keep only safe characters")

    fake_port = free_port()
    fake = ThreadingHTTPServer(("127.0.0.1", fake_port), FakeAI)
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    port = free_port()
    holder = {}
    ready = threading.Event()
    t = threading.Thread(target=app.serve, kwargs=dict(port=port, data_dir=tmp, open_browser=False,
                                                       ready=lambda h: (holder.update(h=h), ready.set())), daemon=True)
    t.start()
    check(ready.wait(10), "the app starts")
    c = Client(port)

    print("\nPage and security")
    r, html = c.req("GET", "/", raw=True)
    check(r.status == 200 and "Hearthvault" in html, "the page loads")
    check("connect-src 'self'" in (r.getheader("Content-Security-Policy") or ""), "the page may only contact this app (CSP)")
    for p in ("/app.js", "/style.css", "/logo.svg"):
        check(c.req("GET", p, raw=True)[0].status == 200, f"{p} loads")
    check(c.req("GET", "/../hearthvault.py", raw=True)[0].status == 404, "files outside web/ can't be read")
    check(c.req("GET", "/%2e%2e/hearthvault.py", raw=True)[0].status == 404, "encoded ../ can't escape web/")
    check(c.req("GET", "/api/state", headers={"Host": "evil.example:80"})[0] == 403, "other host names are refused (DNS rebinding)")
    check(c.req("POST", "/api/chats", {}, headers={"Origin": "http://evil.example"})[0] == 403, "other sites' pages are refused")
    r, _ = c.req("POST", "/api/chats", None, headers={"Content-Type": "text/plain"}, raw=True)
    check(r.status == 403, "form-style posts are refused")
    check(c.req("OPTIONS", "/api/chats")[0] == 405, "no CORS pre-flight")
    check(c.req("POST", "/api/websearch/stop", {})[0] == 200, "a button POST with an empty JSON body is accepted")
    check(app.already_running(port), "a second start finds the running app")

    print("\nBackends")
    st, state = c.req("GET", "/api/state")
    check(st == 200 and len(state["backends"]) == 1 and state["backends"][0]["kind"] == "ollama", "Ollama is set up by default")
    check(state["settings"]["default_backend_id"] == str(state["backends"][0]["id"]), "it is the default backend")
    st, r = c.req("PUT", f"/api/backends/{state['backends'][0]['id']}",
                  {"name": "Fake Ollama", "base_url": f"127.0.0.1:{fake_port}/v1", "kind": "ollama"})
    ollama_id = r["id"]
    check(st == 200, "a backend can be edited")
    st, m = c.req("GET", f"/api/backends/{ollama_id}/models")
    check(st == 200 and m["models"][0]["id"] == "tiny:1b" and m["models"][0]["params"] == "1B", "Ollama models come with sizes")
    st, r = c.req("POST", "/api/backends", {"name": "Plain", "base_url": f"http://127.0.0.1:{fake_port}/v1", "kind": "openai"})
    plain_id = r["id"]

    print("\nModels")
    st, r = c.req("POST", f"/api/backends/{ollama_id}/pull", {"model": "new-model:2b"})
    check(st == 202 and r["started"], "a model download starts in the background")
    st, r = c.req("POST", f"/api/backends/{ollama_id}/pull", {"model": "new-model:2b"})
    check(st == 202 and not r["started"], "...and isn't started twice")
    for _ in range(100):
        st, d = c.req("GET", "/api/downloads")
        job = next(j for j in d["downloads"] if j["model"] == "new-model:2b")
        if job["state"] != "downloading":
            break
        time.sleep(0.05)
    check(job["state"] == "done" and job["percent"] == 100 and job["total"] == 2_000_500,
          "progress adds up every layer and finishes at 100%")
    st, m = c.req("GET", f"/api/backends/{ollama_id}/models")
    check("new-model:2b" in [x["id"] for x in m["models"]], "the downloaded model is listed")
    c.req("POST", f"/api/backends/{ollama_id}/pull", {"model": "nosuch:1b"})
    for _ in range(100):
        job = next(j for j in c.req("GET", "/api/downloads")[1]["downloads"] if j["model"] == "nosuch:1b")
        if job["state"] != "downloading":
            break
        time.sleep(0.05)
    check(job["state"] == "error" and "no model called 'nosuch:1b'" in job["error"], "an unknown model name is explained")
    real_hw = app.detect_hardware()
    check(real_hw["ram"] > 0, "this PC's RAM can be read")
    app._hardware.clear()
    app._hardware.update({"gpus": [{"name": "Test GPU", "memory": 11 * app.GB}], "ram": 32 * app.GB, "unified": False})
    st, r = c.req("GET", f"/api/backends/{ollama_id}/suggestions")
    fits = {m["name"]: m["fit"] for m in r["models"]}
    check(st == 200 and r["local"] and r["hardware"]["gpus"][0]["name"] == "Test GPU", "the hardware of this PC is shown")
    check(fits["qwen3.5:9b"] == "gpu" and fits["gpt-oss:20b"] == "partly" and r["models"][0]["fit"] == "gpu",
          "suggested models are marked by how well they fit, best fits first")
    check(app.model_fit(120, app._hardware) == "too_big" and app.model_fit(5, {"gpus": [], "ram": 0}) == "unknown",
          "...including too big and unknown")
    app._hardware.clear()
    st, r = c.req("POST", "/api/backends", {"name": "Far away", "base_url": "http://192.168.1.40:11434/v1", "kind": "ollama"})
    st, r = c.req("GET", f"/api/backends/{r['id']}/suggestions")
    check(st == 200 and not r["local"] and all(m["fit"] == "unknown" for m in r["models"]),
          "another PC's hardware isn't guessed from this one")
    st, r = c.req("POST", f"/api/backends/{ollama_id}/pull", {"model": "bad name; rm"})
    check(st == 400, "odd model names are refused")
    st, r = c.req("POST", f"/api/backends/{plain_id}/pull", {"model": "x:1b"})
    check(st == 400 and "Ollama" in r["error"], "downloads are for Ollama backends only")
    st, r = c.req("POST", f"/api/backends/{ollama_id}/delete-model", {"model": "new-model:2b"})
    check(st == 200 and "new-model:2b" not in [x["id"] for x in r["models"]], "a model can be deleted")
    st, r = c.req("POST", f"/api/backends/{ollama_id}/delete-model", {"model": "new-model:2b"})
    check(st == 502, "deleting a model that isn't there is reported")
    st, log = c.req("GET", "/api/requests")
    rows = log if isinstance(log, list) else log.get("requests", [])
    check(any(x.get("kind") == "model" and x.get("target") == "new-model:2b" and x.get("status") == "ok" for x in rows),
          "downloads are in the outbound log")
    st, m = c.req("GET", f"/api/backends/{plain_id}/models")
    check([x["id"] for x in m["models"]] == ["broken", "slow", "tiny"], "OpenAI-compatible model list works")
    st, r = c.req("POST", "/api/backends", {"name": "Secure", "base_url": f"http://127.0.0.1:{fake_port}/secure/v1",
                                            "kind": "openai", "api_key": SECRET})
    secure_id = r["id"]
    check(st == 201, "a backend with an API key can be added")
    st, state = c.req("GET", "/api/state")
    check(SECRET not in json.dumps(state), "API keys are never sent to the page")
    check(any(b["has_key"] for b in state["backends"]), "the page knows a key is saved")
    check(c.req("GET", f"/api/backends/{secure_id}/models")[0] == 200, "the key is used for requests")
    c.req("PUT", f"/api/backends/{secure_id}", {"name": "Secure", "base_url": f"http://127.0.0.1:{fake_port}/secure/v1",
                                                "kind": "openai", "api_key": ""})
    check(c.req("GET", f"/api/backends/{secure_id}/models")[0] == 200, "leaving the key blank keeps it")
    c.req("PUT", f"/api/backends/{secure_id}", {"name": "Secure", "base_url": f"http://127.0.0.1:{fake_port}/secure/v1",
                                                "kind": "openai", "clear_key": True})
    st, err = c.req("GET", f"/api/backends/{secure_id}/models")
    check(st == 502 and "API key" in err["error"], "clearing the key works and a 401 is explained")
    check(c.req("POST", "/api/backends", {"name": "", "base_url": ""})[0] == 400, "a backend needs a name and address")
    dead = free_port()
    st, r = c.req("POST", "/api/backends", {"name": "Dead", "base_url": f"http://127.0.0.1:{dead}/v1", "kind": "openai"})
    st, err = c.req("GET", f"/api/backends/{r['id']}/models")
    check(st == 502 and "running" in err["error"], "an unreachable backend gets a helpful message")

    print("\nChatting")
    st, chat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b", "system_prompt": "Be brief."})
    check(st == 201 and chat["title"] == "New chat", "a chat is created")
    st, ev = c.stream(chat["id"], {"content": "Hello there"})
    kinds = [e["type"] for e in ev]
    check(st == 200 and kinds[0] == "start" and kinds[-1] == "done", "the reply streams from start to done")
    check("thinking" in kinds, "thinking is streamed separately")
    done = ev[-1]["message"]
    check(done["content"] == "You said: Hello there", "the reply text is complete")
    sent = FakeAI.seen[-1]
    saved = c.req("GET", f"/api/chats/{chat['id']}")[1]["messages"][0]["content"]
    check(len(sent["time_notes"]) == 1 and bool(re.match(r"\(Sent on \w+day, \w+ \d+, 20\d\d at \d+:\d\d [AP]M",
                                                         sent["time_notes"][0]))
          and sent["messages"][-1]["content"] == "Hello there" and saved == "Hello there"
          and "date and time" in sent["messages"][0]["content"],
          "the newest question is sent with today's date and time (not saved, and the system message stays the same)")
    check(done["thinking"] == "Let me think. ", "the thinking text is saved")
    check(done["completion_tokens"] == 7 and done["prompt_tokens"] == 12 and not done["tokens_estimated"], "token counts come from the backend")
    check(done["gpu_percent"] == 100, "the GPU share is read from Ollama")
    check(done["duration_ms"] is not None and done["first_token_ms"] is not None, "timings are saved")
    sent = FakeAI.seen[-1]
    check(sent["messages"][0]["role"] == "system" and sent["messages"][0]["content"].endswith("Be brief.")
          and app.CHAT_PROMPT_INTRO in sent["messages"][0]["content"], "the chat's prompt is sent first, as standing instructions")
    check(sent["stream"] is True and sent.get("native"), "an Ollama backend is asked through Ollama's own chat, streaming")
    check(sent["options"].get("num_ctx") in app.CONTEXT_CHOICES,
          f"...with the context length that fits this PC ({sent['options'].get('num_ctx')})")
    fake_ollama = app.Store(tmp / "chats.db").backend(ollama_id)
    laptop = {"gpus": [{"name": "RTX 4050 Laptop", "memory": 6 * app.GB}], "ram": 16 * app.GB, "unified": False}
    hub = {"gpus": [{"name": "GTX 1080 Ti", "memory": 11 * app.GB}], "ram": 32 * app.GB, "unified": False}
    nogpu = {"gpus": [], "ram": 16 * app.GB, "unified": False}
    big = {"gpus": [{"name": "RTX 4090", "memory": 24 * app.GB}], "ram": 64 * app.GB, "unified": False}
    check(app.fit_context(fake_ollama, "tiny:1b", int(2.5 * app.GB), laptop) == 8192
          and app.fit_context(fake_ollama, "tiny:1b", int(6.6 * app.GB), hub) == 8192
          and app.fit_context(fake_ollama, "tiny:1b", int(6.6 * app.GB), big) == 32768
          and app.fit_context(fake_ollama, "tiny:1b", int(5.5 * app.GB), laptop) == 8192
          and app.fit_context(fake_ollama, "tiny:1b", int(2.5 * app.GB), nogpu) == 8192,
          "the context that fits follows the model's size and the graphics memory, leaving room for the screen (6 GB laptop: 8k)")
    one = [{"name": "tiny:1b", "size_vram": 5}]
    two = one + [{"name": "other", "size_vram": 5}]
    check(app.step_down_context(app.Store(tmp / "chats.db"), fake_ollama, "tiny:1b", 16384, two) is None
          and app.step_down_context(app.Store(tmp / "chats.db"), fake_ollama, "tiny:1b", 16384, one) == 8192
          and app.chosen_context(app.Store(tmp / "chats.db"), fake_ollama, "tiny:1b") <= 8192,
          "a model that spilled onto the processor gets a smaller context next time (not when two models share the card)")
    c.req("PUT", "/api/settings", {"ollama_context_learned": "{}"})
    days = app.message_days([{"messages": [{"created": "2026-12-08T13:35:00-06:00"}]}])
    check([h for h in ("Central Standard Time", "December 8", "Tuesday, December 8, 2026 at 1:35 PM", "Dec 20–27", "Emma")
           if app.keep_model_finding(h, [], "", days)] == ["Dec 20–27", "Emma"],
          "the check leaves out the chat's own dates and time zones (the model repeats the time note)")
    c.req("PUT", "/api/settings", {"ollama_context": "8192"})
    st, ctx_chat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    c.stream(ctx_chat["id"], {"content": "Again"})
    check(FakeAI.seen[-1]["options"].get("num_ctx") == 8192, "a context length picked in Settings → Models is used instead")
    c.req("DELETE", f"/api/chats/{ctx_chat['id']}")
    c.req("PUT", "/api/settings", {"ollama_context": "auto"})
    check("ollama_context" in app.LOCAL_SETTINGS, "...and it's a setting of this PC (not copied to others)")
    st, full = c.req("GET", f"/api/chats/{chat['id']}")
    check(full["title"] == "Hello there", "the first message names the chat")
    check([m["role"] for m in full["messages"]] == ["user", "assistant"], "both messages are saved")

    c.stream(chat["id"], {"content": "Second question"})
    sent = FakeAI.seen[-1]
    check([m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"], "earlier messages are sent as history")
    check("thinking" not in json.dumps(sent["messages"][2]) and sent["messages"][2]["content"].startswith("You said"),
          "only answers (not thinking) go back as history")

    st, ev = c.stream(chat["id"], {"regenerate": True})
    st, full = c.req("GET", f"/api/chats/{chat['id']}")
    check(len(full["messages"]) == 4 and full["messages"][-1]["content"] == "You said: Second question", "Regenerate replaces the last answer")
    check(c.req("POST", f"/api/chats/{chat['id']}/send", {"content": "  "})[0] == 400, "empty messages are refused")

    print("\nErrors and Stop")
    print("\nStart fresh")
    st, fc = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b", "system_prompt": "Weather reports."})
    c.stream(fc["id"], {"content": "Weather in Austin?"})
    c.stream(fc["id"], {"content": "And tomorrow?"})
    st, r = c.req("POST", f"/api/chats/{fc['id']}/fresh", {"on": True})
    check(st == 200 and r["fresh_from"] == r["messages"][-1]["id"] and len(r["messages"]) == 4,
          "Start fresh keeps the messages and marks where the fresh start is")
    c.stream(fc["id"], {"content": "Weather in Paris?"})
    sent = [m["content"] for m in FakeAI.seen[-1]["messages"]]
    check(sent[-1] == "Weather in Paris?" and not any("Austin" in x or "tomorrow" in x for x in sent)
          and "Weather reports." in sent[0], "after a fresh start only the system prompt and the new question are sent")
    c.stream(fc["id"], {"content": "And tomorrow there?"})
    sent = [m["content"] for m in FakeAI.seen[-1]["messages"]]
    check("Weather in Paris?" in sent and not any("Austin" in x for x in sent), "...and follow-up questions still see the new topic")
    r, text = c.req("GET", f"/api/export?ids={fc['id']}&format=md", raw=True)
    check(text.index("Austin") < text.index("Fresh start") < text.index("Paris"), "exports keep everything and show where the fresh start was")
    c.req("POST", f"/api/chats/{fc['id']}/fresh", {"on": True})
    c.stream(fc["id"], {"regenerate": True})
    sent = [m["content"] for m in FakeAI.seen[-1]["messages"]]
    check(sent[-1] == "And tomorrow there?", "Regenerate right after a fresh start still answers the last question")
    c.req("POST", f"/api/chats/{fc['id']}/fresh", {"on": False})
    c.stream(fc["id"], {"content": "Compare them all"})
    sent = " ".join(m["content"] for m in FakeAI.seen[-1]["messages"])
    check("Austin" in sent and "Paris" in sent, "the fresh start can be undone")
    c.req("POST", f"/api/chats/{fc['id']}/fresh", {"on": True})
    st, r = c.req("POST", f"/api/chats/{fc['id']}/delete-earlier", {})
    check(st == 200 and r["deleted"] == 10 and r["messages"] == [] and r["fresh_from"] == 0 and r["system_prompt"] == "Weather reports.",
          "the earlier messages can be deleted, keeping the chat and its settings")
    c.req("DELETE", f"/api/chats/{fc['id']}")
    ids = [c.req("POST", "/api/chats", {"title": f"Bulk {i}"})[1]["id"] for i in range(3)]
    st, r = c.req("POST", "/api/chats/delete", {"ids": ids[:2]})
    left = {x["id"] for x in c.req("GET", "/api/chats")[1]}
    check(st == 200 and r["deleted"] == 2 and ids[2] in left and not (set(ids[:2]) & left), "several chats can be deleted at once")
    check(c.req("POST", "/api/chats/delete", {"ids": []})[0] == 400 and c.req("POST", "/api/chats/delete", {"ids": ["1; x"]})[0] == 400,
          "...and an empty or odd list is refused")
    c.req("DELETE", f"/api/chats/{ids[2]}")

    st, bad = c.req("POST", "/api/chats", {"backend_id": plain_id, "model": "broken"})
    st, ev = c.stream(bad["id"], {"content": "hi"})
    check(ev[-1]["message"]["status"] == "error" and "not found" in ev[-1]["message"]["error"], "backend errors are saved and shown")
    c.req("PATCH", f"/api/chats/{bad['id']}", {"model": "tiny"})
    c.stream(bad["id"], {"content": "again"})
    check([m["role"] for m in FakeAI.seen[-1]["messages"]] == ["system", "user", "user"], "failed replies are left out of the history")
    first = FakeAI.seen[-1]["messages"][0]["content"]
    check(first == app.APP_NOTE and "Don't claim that anything was saved" in first and "Remember that" in first
          and "Saved." not in first,
          "every chat's one system message starts by saying what the model can't do (save, store, send)")
    st, nomodel = c.req("POST", "/api/chats", {"backend_id": plain_id, "model": ""})
    check(c.req("POST", f"/api/chats/{nomodel['id']}/send", {"content": "x"})[0] == 400, "a chat without a model asks for one")

    st, slow = c.req("POST", "/api/chats", {"backend_id": plain_id, "model": "slow"})
    body = json.dumps({"content": "go"}).encode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    sock.sendall(f"POST /api/chats/{slow['id']}/send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                 f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
    got = b""
    while b"word2" not in got:
        got += sock.recv(4096)
    sock.shutdown(socket.SHUT_RDWR)   # like the Stop button: the browser drops the connection
    sock.close()
    check(b"word0" in got, "a slow reply starts streaming")
    status = None
    for _ in range(40):
        time.sleep(0.15)
        msgs = c.req("GET", f"/api/chats/{slow['id']}")[1]["messages"]
        if len(msgs) == 2:
            status = msgs[1]["status"]
            break
    check(status == "stopped", "Stop keeps the partial answer, marked as stopped")
    check(0 < len(msgs[1]["content"].split()) < 200 if status else False, "the partial answer has the words so far")

    print("\nSearch, export, chat list")
    st, res = c.req("GET", "/api/search?q=second%20question")
    check(st == 200 and res["results"] and res["results"][0]["chat_title"] == "Hello there", "search finds messages (all words)")
    check(c.req("GET", "/api/search?q=100%25")[1]["results"] == [], "% in a search is literal")
    r, text = c.req("GET", f"/api/chats/{chat['id']}/export?format=md", raw=True)
    cd = r.getheader("Content-Disposition") or ""
    check(r.status == 200 and "attachment" in cd and "Chat - Hello there - " in cd and cd.count(".md") >= 1, "Markdown export downloads with a safe name")
    check("# Hello there" in text and "### You" in text and "**System prompt (this chat):**" in text and "7 tokens" in text, "Markdown export has the conversation and stats")
    check("<summary>Thinking</summary>" in text and "Let me think" in text, "Markdown export includes thinking by default")
    r, text = c.req("GET", f"/api/chats/{chat['id']}/export?format=md&include=web,prompts", raw=True)
    check("Let me think" not in text and "tokens/s" not in text and "### You\n" in text and "### You ·" not in text
          and "Left out of this export: the model's thinking, speed and token counts, dates and times, stopped and failed replies" in text,
          "export options leave out what's unticked, and say so")
    r, text = c.req("GET", f"/api/chats/{chat['id']}/export?format=json&include=prompts", raw=True)
    m0 = json.loads(text)["chats"][0]["messages"][1]
    check("thinking" not in m0 and "tools" not in m0 and "tokens_per_sec" not in m0 and "created" not in m0,
          "JSON export leaves out the same parts")
    r, text = c.req("GET", f"/api/chats/{chat['id']}/export?format=json", raw=True)
    data = json.loads(text)
    check(data["app"] == "hearthvault" and data["chats"][0]["backend"]["name"] == "Fake Ollama", "JSON export has the chat and backend")
    r, text = c.req("GET", "/api/export", raw=True)
    check(SECRET not in text and len(json.loads(text)["chats"]) == 4, "Export all has every chat and no API keys")
    r, text = c.req("GET", f"/api/export?ids={chat['id']},{bad['id']}&format=md", raw=True)
    check(r.status == 200 and text.count("\n# ") == 2 and "2 chats" in (r.getheader("Content-Disposition") or ""),
          "a selection of chats exports as one Markdown file")
    r, text = c.req("GET", f"/api/export?ids={bad['id']}&format=json&include=prompts", raw=True)
    check(all(m["status"] not in ("error", "stopped") for m in json.loads(text)["chats"][0]["messages"]),
          "failed replies can be left out")
    check(c.req("GET", "/api/export?ids=99999")[0] == 400, "exporting a selection of nothing is explained")

    # models used and date ranges
    c.req("PATCH", f"/api/chats/{chat['id']}", {"model": "other:2b"})
    c.stream(chat["id"], {"content": "Same question again"})
    st, chats = c.req("GET", "/api/chats")
    row = next(x for x in chats if x["id"] == chat["id"])
    check(set((row["models_used"] or "").split(",")) == {"tiny:1b", "other:2b"}, "the chats list shows every model that answered")
    r, text = c.req("GET", f"/api/export?ids={chat['id']}&format=md", raw=True)
    check("Models that answered in this chat: tiny:1b, other:2b" in text and "Assistant (tiny:1b)" in text
          and "Assistant (other:2b)" in text,
          "the Markdown export lists the models used, and each answer its model")
    r, text = c.req("GET", f"/api/export?ids={chat['id']}&format=json", raw=True)
    check(json.loads(text)["chats"][0]["models_used"] == ["tiny:1b", "other:2b"], "...and so does the JSON export")
    with app.Store(tmp / "chats.db").connect() as db:
        db.execute("UPDATE messages SET created='2026-01-01T10:00:00+00:00' WHERE chat_id=? AND id IN "
                   "(SELECT id FROM messages WHERE chat_id=? ORDER BY id LIMIT 2)", (chat["id"], chat["id"]))
    q = urllib.parse.quote
    r, text = c.req("GET", f"/api/export?ids={chat['id']}&format=json&from={q('2026-01-01T09:00:00Z')}&to={q('2026-01-01T11:00:00Z')}", raw=True)
    data = json.loads(text)["chats"][0]
    check(len(data["messages"]) == 2 and data["period"]["from"].startswith("2026-01-01T09:00"),
          "only messages in the period are exported")
    r, text = c.req("GET", f"/api/export?ids={chat['id']}&format=md&from={q('2026-01-02T00:00:00Z')}", raw=True)
    check(r.status == 200 and "You said: Hello there" not in text and "Same question again" in text
          and "Messages from 2026-01-0" in text,
          "a From time alone works and is shown in the export")
    st, r = c.req("GET", f"/api/export?ids={chat['id']}&to={q('2025-01-01T00:00:00Z')}")
    check(st == 400 and "period" in r["error"], "a period with no messages is explained")
    st, r = c.req("GET", f"/api/export?ids={chat['id']}&from={q('2026-02-01T00:00:00Z')}&to={q('2026-01-01T00:00:00Z')}")
    check(st == 400 and "before" in r["error"], "To before From is explained")
    st, r = c.req("GET", f"/api/export?ids={chat['id']}&from=yesterday")
    check(st == 400, "a bad time is refused")
    c.req("PATCH", f"/api/chats/{slow['id']}", {"pinned": True, "title": "Pinned one"})
    st, chats = c.req("GET", "/api/chats")
    check(chats[0]["title"] == "Pinned one" and chats[0]["pinned"] == 1, "pinned chats come first")
    c.req("DELETE", f"/api/chats/{slow['id']}")
    check(c.req("GET", f"/api/chats/{slow['id']}")[0] == 404, "a chat can be deleted")
    with app.Store(tmp / "chats.db").connect() as db:
        left = db.execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (slow["id"],)).fetchone()[0]
    check(left == 0, "its messages are deleted with it")
    st, s = c.req("PUT", "/api/settings", {"theme": "dark", "default_model": "tiny:1b", "bogus": "x"})
    check(s["theme"] == "dark" and "bogus" not in s, "settings save (unknown ones are ignored)")
    c.req("DELETE", f"/api/backends/{plain_id}")
    st, full = c.req("GET", f"/api/chats/{bad['id']}")
    check(full["backend_id"] is None, "deleting a backend leaves its chats readable")
    check(c.req("POST", f"/api/chats/{bad['id']}/send", {"content": "x"})[0] == 400, "...and asks for a new backend")

    print("\nWeb search (v2)")
    app.ALLOW_PRIVATE_PAGES = False
    blocked = None
    for target in (f"http://127.0.0.1:{fake_port}/page.html", "http://192.168.1.1/admin", "http://localhost/"):
        try:
            app.check_public(target)
        except app.WebError:
            continue
        blocked = target
    check(blocked is None, "pages on this PC or your network can't be read (blocks 127.0.0.1, 192.168.x, localhost)")
    try:
        app.check_public("file:///etc/passwd")
        check(False, "only http(s) pages can be read")
    except app.WebError:
        check(True, "only http(s) pages can be read")
    app.ALLOW_PRIVATE_PAGES = True       # the fake web site below runs on this PC

    page = app.read_page(f"http://127.0.0.1:{fake_port}/page.html")
    check(page["title"] == "Coon Care Guide" and "Brush them twice a week." in page["text"], "a page becomes plain text with its title")
    check("secret" not in page["text"] and "Menu Home" not in page["text"] and "Copyright" not in page["text"],
          "scripts, menus and footers are left out")
    check("# Caring for Maine Coons" in page["text"] and "- Big food bowl" in page["text"], "headings and lists keep their shape")
    try:
        app.read_page(f"http://127.0.0.1:{fake_port}/file.zip")
        check(False, "files that aren't web pages or PDFs are refused")
    except app.WebError as e:
        check("not a web page" in str(e), "files that aren't web pages or PDFs are refused")

    st, ws = c.req("GET", "/api/websearch")
    check(st == 200 and ws["provider"] == "searxng" and ws["managed"]["state"] == "not_installed",
          "private search starts out not set up")
    st, err = c.req("GET", "/api/websearch/test?q=cats")
    check(st == 502 and "Set up" in err["error"], "searching before setup explains what to do")
    c.req("PUT", "/api/settings", {"web_provider": "searxng_url", "web_searxng_url": f"127.0.0.1:{fake_port}/searx"})
    st, res = c.req("GET", "/api/websearch/test?q=maine%20coon")
    check(st == 200 and res["results"][0]["title"] == "Maine Coon care", "a SearXNG server can be used (tags stripped)")
    check(all(r["url"].startswith("http") for r in res["results"]), "only web addresses are kept from results")
    c.req("PUT", "/api/settings", {"web_searxng_url": f"127.0.0.1:{fake_port}/deadsearx"})
    st, err = c.req("GET", "/api/websearch/test?q=x")
    check(st == 502 and "didn't answer" in err["error"], "engines not answering is explained")
    c.req("PUT", "/api/settings", {"web_provider": "wikipedia"})       # an option that was removed
    st, ws = c.req("GET", "/api/websearch")
    check(ws["provider"] == "searxng" and "wikipedia" not in ws["providers"], "a removed search choice falls back to private search")
    c.req("PUT", "/api/settings", {"web_provider": "searxng_url", "web_searxng_url": f"http://127.0.0.1:{fake_port}/searx"})

    def run_with_approvals(chat_id, body, decide, stop_at_request=False):
        """Streams a reply; answers each tool_request with decide(tool) (True/False/None = don't answer)."""
        data = json.dumps(body).encode()
        sock = socket.create_connection(("127.0.0.1", port), timeout=30)
        sock.sendall(f"POST /api/chats/{chat_id}/send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data)
        f = sock.makefile("rb")
        while f.readline().strip():       # headers
            pass
        events = []
        for raw in f:
            if not raw.strip():
                continue
            ev = json.loads(raw)
            events.append(ev)
            if ev["type"] == "tool_request" and not ev.get("auto"):
                if stop_at_request:
                    sock.shutdown(socket.SHUT_RDWR)
                    sock.close()
                    return events
                answer = decide(ev["tool"])
                if isinstance(answer, dict):     # e.g. {"allow": True, "memory": {...edits}}
                    c.req("POST", f"/api/approvals/{ev['approval_id']}", answer)
                elif answer is not None:
                    c.req("POST", f"/api/approvals/{ev['approval_id']}", {"allow": answer})
            if ev["type"] == "done":
                break
        sock.close()
        return events

    st, wchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    check(wchat["web"] == 1, "a chat can start with web search on")
    asked = []
    events = run_with_approvals(wchat["id"], {"content": "maine coon care"}, lambda t: asked.append(t) or True)
    kinds = [e["type"] for e in events]
    check([t["name"] for t in asked] == ["web_search", "read_page"], "the model asks to search, then to read a page")
    check(asked[0].get("query") == "maine coon care", "tool arguments sent in pieces are put back together")
    check(asked[1].get("url", "").endswith("/page.html"), "the page address is shown before it is read")
    check("tool_status" in kinds and kinds[-1] == "done", "progress is streamed while tools run")
    msg = events[-1]["message"]
    tools = json.loads(msg["tools"])
    check([t["status"] for t in tools] == ["done", "done"], "both approved tools ran")
    check(tools[0]["results"][0]["title"] == "Maine Coon care" and tools[1]["title"] == "Coon Care Guide",
          "results and page titles are saved with the answer")
    check(msg["content"].startswith("Let me look that up.") and "Brush them twice a week" in msg["content"],
          "the answer uses the page text")
    final = FakeAI.seen[-1]["messages"]
    check(any(m["role"] == "system" and "web_search" in m["content"] and "Today is" in m["content"] for m in final),
          "the model is told about the tools and today's date")
    check(any("untrusted" in m.get("content", "") for m in final if m["role"] == "tool"), "web text is marked as untrusted data")
    check(sum(1 for m in final if m["role"] == "tool") == 2 and any(m.get("tool_calls") for m in final),
          "tool calls and results go back to the model")
    st, log = c.req("GET", "/api/requests")
    mine = [r for r in log if r["chat_id"] == wchat["id"]]
    check({r["kind"] for r in mine} == {"search", "page"} and all(r["status"] == "ok" for r in mine),
          "every outbound request is logged with its chat")
    check(any(r["kind"] == "search" and r["chat_title"] for r in log), "the log shows the chat's title")
    r, text = c.req("GET", f"/api/chats/{wchat['id']}/export?format=md", raw=True)
    check("Web activity:" in text and 'Searched the web for "maine coon care"' in text and "/page.html" in text,
          "the Markdown export lists the web activity")
    c.req("PATCH", f"/api/chats/{wchat['id']}", {"web": False})
    c.stream(wchat["id"], {"content": "thanks"})
    check(not any(m["role"] == "tool" for m in FakeAI.seen[-1]["messages"]), "later turns send only the answers")

    st, dchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    events = run_with_approvals(dchat["id"], {"content": "secret plans"}, lambda t: False)
    tools = json.loads(events[-1]["message"]["tools"])
    check(tools[0]["status"] == "denied" and "declined" in FakeAI.seen[-1]["messages"][-1]["content"],
          "Deny means nothing is sent and the model is told")
    st, log = c.req("GET", "/api/requests")
    check(any(r["chat_id"] == dchat["id"] and r["status"] == "declined" for r in log), "declined requests are logged as not sent")

    st, schat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    run_with_approvals(schat["id"], {"content": "stop me"}, None, stop_at_request=True)
    saved = None
    for _ in range(30):
        time.sleep(0.2)
        msgs = c.req("GET", f"/api/chats/{schat['id']}")[1]["messages"]
        if len(msgs) == 2:
            saved = msgs[1]
            break
    check(saved is not None and saved["status"] == "stopped", "closing the page while a request waits stops the reply")
    check(saved is not None and json.loads(saved["tools"])[0]["status"] == "denied", "...and the waiting request is not run")
    check(c.req("POST", "/api/approvals/a0123456789abcdef", {"allow": True})[0] == 404, "an unknown approval is refused")

    st, nchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "notools", "web": True})
    st, ev = c.stream(nchat["id"], {"content": "hi"})
    check(ev[-1]["message"]["status"] == "ok" and "can't use web tools" in ev[-1]["message"]["content"],
          "a model without tool support answers without the web, and says so")

    st, tchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny", "think": "off"})
    c.stream(tchat["id"], {"content": "quick"})
    check(FakeAI.seen[-1].get("reasoning_effort") == "none", "Thinking off is sent to Ollama")
    st, tchat2 = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny"})
    c.stream(tchat2["id"], {"content": "normal"})
    check("reasoning_effort" not in FakeAI.seen[-1] and "tools" not in FakeAI.seen[-1],
          "by default nothing extra is sent (no thinking switch, no tools)")
    st, x = c.req("PATCH", f"/api/chats/{tchat2['id']}", {"web": True, "think": "off"})
    check(x["web"] == 1 and x["think"] == "off", "web and thinking can be changed on a chat")

    log = tmp / "searxng.log"
    log.write_text("old run\nHEARTHVAULT-ERROR\nold\n" if False else "earlier run output\n", "utf-8")
    start = log.stat().st_size
    with open(log, "a", encoding="utf-8") as f:
        f.write("starting\nHEARTHVAULT-ERROR\nTraceback (most recent call last):\n"
                '  File "C:\\x\\searx\\webapp.py", line 10, in <module>\n    import thing\n'
                "ModuleNotFoundError: No module named 'thing'\nFatal Python error: noise at shutdown\n")
    msg = app.startup_error(log, start)
    check(msg.startswith("ModuleNotFoundError: No module named 'thing'") and "webapp.py" in msg and "Fatal" not in msg,
          "a failed private-search start shows the real error, not shutdown noise")

    print("\nTrusted sites and page reading fixes")
    norm = app.normalise_domain
    check(norm("https://www.IMDb.com/list/ls1/?x=1") == "imdb.com", "a pasted address becomes its site name (www. dropped)")
    check(norm("news.bbc.co.uk") == "news.bbc.co.uk", "subdomains can be trusted on their own")
    for bad, why in (("co.uk", "too broad"), ("printer.local", "own network"), ("localhost2", "doesn't look"), ("", "Type a site")):
        try:
            norm(bad)
            check(False, f"'{bad}' is refused")
        except ValueError as e:
            check(why in str(e), f"'{bad}' is refused ({why})")
    app.ALLOW_PRIVATE_PAGES = False
    try:
        norm("192.168.1.1")
        check(False, "number addresses are refused")
    except ValueError:
        check(True, "number addresses are refused")
    app.ALLOW_PRIVATE_PAGES = True
    try:
        app.read_page(f"http://127.0.0.1:{fake_port}/empty.html")
        check(False, "a page with no readable text is a clear failure")
    except app.WebError as e:
        check("no readable text" in str(e), "a page with no readable text is a clear failure (not 'Read 0 characters')")
    try:
        app.read_page(f"http://127.0.0.1:{fake_port}/redirect", stay_on="127.0.0.1")
        check(False, "a trusted page can't redirect to an untrusted site")
    except app.WebError as e:
        check("isn't a trusted site" in str(e), "a page read without asking can't redirect to an untrusted site")
    check(app.read_page(f"http://127.0.0.1:{fake_port}/redirect")["title"] == "Coon Care Guide", "an approved page may redirect")

    st, sites = c.req("POST", "/api/sites/trusted", {"domain": "https://www.Example.com/a"})
    check(st == 201 and sites[0]["domain"] == "example.com", "a trusted site can be added")
    check(c.req("POST", "/api/sites/trusted", {"domain": "example.com"})[0] == 400, "the same site can't be added twice")
    st, sites = c.req("PUT", f"/api/sites/trusted/{sites[0]['id']}", {"domain": "example.org"})
    check(st == 200 and sites[0]["domain"] == "example.org", "a trusted site can be changed")
    st, sites = c.req("DELETE", f"/api/sites/trusted/{sites[0]['id']}")
    check(st == 200 and sites == [], "a trusted site can be deleted")
    check(c.req("POST", "/api/sites/trusted", {"domain": "co.uk"})[0] == 400, "a too-broad site is refused by the API")

    st, sites = c.req("POST", "/api/sites/trusted", {"domain": "127.0.0.1"})
    st, rchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "reader", "web": True})
    asked = []
    events = run_with_approvals(rchat["id"], {"content": "read things"}, lambda t: asked.append(t) or False)
    tools = json.loads(events[-1]["message"]["tools"])
    check(asked == [], "pages on a trusted site are read without asking")
    check(any(e["type"] == "tool_request" and e.get("auto") == "127.0.0.1" for e in events), "the page is told it was a trusted site")
    check([t["status"] for t in tools] == ["done", "done", "error", "error"], "read, reused, failed, not retried")
    check(tools[1].get("repeat") and tools[3].get("repeat"), "repeated requests for a page are marked as repeats")
    st, log = c.req("GET", "/api/requests")
    pages = [r for r in log if r["chat_id"] == rchat["id"]]
    check(len(pages) == 2, "a repeated page is not fetched again (one read, one failed attempt)")
    check(any("trusted site 127.0.0.1" in r["detail"] for r in pages), "the log says the page was read without asking")
    check(tools[2].get("auto_blocked") == "127.0.0.1", "a site with no readable text is put on the do-not-use list automatically")
    st, blocked = c.req("GET", "/api/sites/blocked")
    check([b["domain"] for b in blocked] == ["127.0.0.1"] and blocked[0]["auto"] == 1 and "no readable text" in blocked[0]["reason"]
          and not blocked[0]["reason"].endswith(".."),
          "the do-not-use list says it was added automatically, and why")
    check(c.req("GET", "/api/sites/trusted")[1] == [], "...and it is taken off the trusted list")

    print("\nDo-not-use sites")
    st, b1 = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "reader", "web": True})
    asked = []
    events = run_with_approvals(b1["id"], {"content": "read again"}, lambda t: asked.append(t) or True)
    tools = json.loads(events[-1]["message"]["tools"])
    check(asked == [] and tools[0]["status"] == "blocked", "a page on a do-not-use site is skipped without asking")
    check("do-not-use" in FakeAI.seen[-1]["messages"][-1]["content"] or any(
        "do-not-use" in m.get("content", "") for m in FakeAI.seen[-1]["messages"] if m["role"] == "tool"),
          "the model is told the site is on the do-not-use list")
    st, log = c.req("GET", "/api/requests")
    check(any(r["chat_id"] == b1["id"] and r["status"] == "skipped" for r in log), "skipped pages are logged as not sent")
    st, b2 = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    events = run_with_approvals(b2["id"], {"content": "find coons"}, lambda t: True)
    tools = json.loads(events[-1]["message"]["tools"])
    check(tools[0]["left_out"] == 2 and "left out" in tools[0]["summary"], "search results from do-not-use sites are left out")
    blocked_id = c.req("GET", "/api/sites/blocked")[1][0]["id"]
    c.req("DELETE", f"/api/sites/blocked/{blocked_id}")
    try:
        app.read_page(f"http://127.0.0.1:{fake_port}/forbidden")
        check(False, "a 403 from a site counts as blocking readers")
    except app.SiteBlocksReaders:
        check(True, "a site that answers 403 counts as blocking automated readers")
    st, b3 = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    data = json.dumps({"content": "never"}).encode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    sock.sendall(f"POST /api/chats/{b3['id']}/send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                 f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data)
    f = sock.makefile("rb")
    while f.readline().strip():
        pass
    never = None
    for raw in f:
        if not raw.strip():
            continue
        ev = json.loads(raw)
        if ev["type"] == "tool_request" and not ev.get("auto"):
            page_req = ev["tool"]["name"] == "read_page"
            st, r = c.req("POST", f"/api/approvals/{ev['approval_id']}", {"allow": not page_req, "block_site": page_req})
            if page_req:
                never = r.get("blocked")
        if ev["type"] == "done":
            break
    sock.close()
    st, blocked = c.req("GET", "/api/sites/blocked")
    check(never == "127.0.0.1" and blocked[0]["reason"] == "Added by you from a chat" and blocked[0]["auto"] == 0,
          "'Never use' puts the site on the do-not-use list, marked as added by you")
    c.req("POST", "/api/sites/trusted", {"domain": "127.0.0.1"})
    check(c.req("GET", "/api/sites/blocked")[1] == [], "trusting a site takes it off the do-not-use list (latest choice wins)")
    st, bl = c.req("POST", "/api/sites/blocked", {"domain": "example.net"})
    st, bl = c.req("PUT", f"/api/sites/blocked/{bl[0]['id']}", {"domain": "example.org"})
    check(st == 200 and bl[0]["domain"] == "example.org" and bl[0]["reason"] == "Added by you", "do-not-use sites can be added and edited")
    c.req("DELETE", f"/api/sites/blocked/{bl[0]['id']}")
    st, sites = c.req("GET", "/api/sites/trusted")
    check(sites[0]["pages_read"] >= 1, "Settings counts the pages read from each trusted site")
    c.req("DELETE", f"/api/sites/trusted/{sites[0]['id']}")
    check(app.describe_tool({"name": "web_search", "query": '"Star Wars" films', "status": "done"})
          .startswith('Searched the web for "Star Wars" films'), "search words that already have quotes aren't quoted twice")

    st, achat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True})
    trusted_answers = []

    def allow_and_trust(t):
        if t["name"] == "read_page":
            trusted_answers.append(t.get("domain"))
        return True
    data = json.dumps({"content": "trust me"}).encode()
    sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    sock.sendall(f"POST /api/chats/{achat['id']}/send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                 f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data)
    f = sock.makefile("rb")
    while f.readline().strip():
        pass
    for raw in f:
        if not raw.strip():
            continue
        ev = json.loads(raw)
        if ev["type"] == "tool_request":
            trust = ev["tool"]["name"] == "read_page"
            if trust:
                trusted_answers.append(ev["tool"].get("domain"))
            st, r = c.req("POST", f"/api/approvals/{ev['approval_id']}", {"allow": True, "trust_site": trust})
            if trust:
                check(r.get("trusted") == "127.0.0.1", "'Always allow' adds the page's site to the trusted list")
        if ev["type"] == "done":
            break
    sock.close()
    check(trusted_answers == ["127.0.0.1"], "page requests show which site 'Always allow' would trust")
    st, sites = c.req("GET", "/api/sites/trusted")
    check([x["domain"] for x in sites] == ["127.0.0.1"], "the trusted list shows the new site")
    c.req("DELETE", f"/api/sites/trusted/{sites[0]['id']}")
    app.ALLOW_PRIVATE_PAGES = False

    print("\nSystem prompt for all chats")
    c.req("PUT", "/api/settings", {"global_system_prompt": "You are a home assistant."})
    st, gchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny", "system_prompt": "Talk about cats."})
    check(gchat["use_global"] == 1, "new chats use the prompt for all chats")
    c.stream(gchat["id"], {"content": "hi"})
    sys_msgs = [m["content"] for m in FakeAI.seen[-1]["messages"] if m["role"] == "system"]
    check(len(sys_msgs) == 1, "all instructions go in ONE system message (some models only read the first)")
    check(sys_msgs[0].startswith(app.APP_NOTE + "\n\nYou are a home assistant.") and sys_msgs[0].endswith("Talk about cats.")
          and app.CHAT_PROMPT_INTRO in sys_msgs[0], "the all-chats prompt comes first, then the chat's own as standing instructions")
    r, text = c.req("GET", f"/api/chats/{gchat['id']}/export?format=md", raw=True)
    check("**System prompt (all chats):**" in text and "**System prompt (this chat):**" in text, "the export shows both prompts")
    r, text = c.req("GET", f"/api/chats/{gchat['id']}/export?format=json", raw=True)
    check([p["for"] for p in json.loads(text)["chats"][0]["system_prompts_used"]] == ["all chats", "this chat"],
          "the JSON export lists the prompts used")
    st, x = c.req("PATCH", f"/api/chats/{gchat['id']}", {"use_global": 0})
    c.stream(gchat["id"], {"content": "again"})
    sys_msgs = [m["content"] for m in FakeAI.seen[-1]["messages"] if m["role"] == "system"]
    check(x["use_global"] == 0 and len(sys_msgs) == 1 and "home assistant" not in sys_msgs[0] and sys_msgs[0].endswith("Talk about cats."),
          "a chat can leave out the all-chats prompt")
    c.req("PATCH", f"/api/chats/{gchat['id']}", {"web": True, "use_global": 1})
    st, x = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "searcher", "web": True, "system_prompt": "Report as a table."})
    run_with_approvals(x["id"], {"content": "weather"}, lambda t: False)
    sys_all = [m for m in FakeAI.seen[-1]["messages"] if m["role"] == "system"]
    check(len(sys_all) == 1 and "web_search" in sys_all[0]["content"] and "Report as a table." in sys_all[0]["content"]
          and "follow them" in sys_all[0]["content"], "with Web on, the web note joins the same single message and points to the chat's instructions")
    print("\nUpdates (only when the user clicks)")
    _html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    _sects = re.findall(r'<details class="sect"[^>]*data-sect="([^"]+)"', _html)
    _toc = re.search(r'<nav class="toc".*?</nav>', _html, re.S).group(0)
    _missing = [s for s in _sects if f'href="#/settings/{s}"' not in _toc]
    check(bool(_sects) and not _missing, f"every Settings section has a link at the top of Settings {_missing or ''}")
    root = Path(app.__file__).resolve().parent
    files = {f: (root / f).read_bytes() for f in app.UPDATE_FILES + ("CHANGELOG.md",)}
    app.UPDATE_RAW = f"http://127.0.0.1:{fake_port}/updates"
    FakeAI.update_files = dict(files)
    st, u = c.req("POST", "/api/update/check", {})
    check(st == 200 and not u["newer_version"] and u["changed"] == [] and u["news"] == [],
          "Check for updates: the same files are 'the latest' (line endings don't matter)")
    newer = files["hearthvault.py"].replace(f'VERSION = "{app.VERSION}"'.encode(), b'VERSION = "99.0.0"')
    FakeAI.update_files = dict(files, **{"hearthvault.py": newer.replace(b"\n", b"\r\n"),
                                        "CHANGELOG.md": files["CHANGELOG.md"].replace(
                                            b"## Unreleased\n", b"## Unreleased\n\n- **A brand new thing** for testing.\n", 1)})
    st, u = c.req("POST", "/api/update/check", {})
    check(st == 200 and u["newer_version"] and u["latest_version"] == "99.0.0" and u["changed"] == ["hearthvault.py"]
          and u["news"] == ["**A brand new thing** for testing."], "...a newer version is found, with what's new in it")
    FakeAI.update_files = dict(files, **{"web/app.js": files["web/app.js"] + b"\n// newer\n"})
    st, u = c.req("POST", "/api/update/check", {})
    check(st == 200 and not u["newer_version"] and u["changed"] == ["web/app.js"],
          "...and newer changes that aren't a numbered release yet")
    st, reqs = c.req("GET", "/api/requests")
    logged = [r for r in (reqs["requests"] if isinstance(reqs, dict) else reqs) if r["kind"] == "update"]
    check(len(logged) >= 3 and all(r["provider"] == "GitHub" for r in logged), "...each check is listed under Outbound requests")
    FakeAI.update_files = {}
    st, err = c.req("POST", "/api/update/check", {})
    check(st == 502 and "Couldn't check for updates" in err["error"], "...and a failed check says so")
    marker = tmp / "installer-ran.txt"
    app.UPDATE_COMMAND = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"]
    st, r = c.req("POST", "/api/update/run", {})
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.1)
    check(st == 200 and r["started"] and marker.exists(), "Update now starts the installer")
    check({"update_check", "update_run"} <= app.REMOTE_DENIED, "...and paired devices can't check or update")
    app.UPDATE_COMMAND = None

    print("\nHearthvault's own instructions off (an exact prompt for models that need one)")
    exact = "You are a professional English (en) to French (fr) translator. Please translate the following text:"
    st, pc = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny", "system_prompt": exact, "web": True,
                                          "memory": 1, "app_prompts": 0})
    check(pc["app_prompts"] == 0 and pc["prompt_place"] == "", "a chat can turn off Hearthvault's own instructions")
    c.stream(pc["id"], {"content": "Where shall we dine? Remember that"})
    sent = FakeAI.seen[-1]
    sys_msgs = [m["content"] for m in sent["messages"] if m["role"] == "system"]
    check(sys_msgs == [exact] and not sent["time_notes"] and not sent.get("tools")
          and sent["messages"][-1]["content"] == "Where shall we dine? Remember that",
          "...then only the chat's prompt is sent, exactly: no app note, all-chats prompt, date, memories, web or memory tools")
    spaced = "  " + exact + "\n\n\n"           # the user's own spacing, kept exactly
    st, x = c.req("PATCH", f"/api/chats/{pc['id']}", {"prompt_place": "message", "system_prompt": spaced})
    c.stream(pc["id"], {"content": "Good night."})
    sent = FakeAI.seen[-1]
    check(x["prompt_place"] == "message" and not any(m["role"] == "system" for m in sent["messages"])
          and sent["messages"][-1]["content"] == spaced + "Good night." and not sent["time_notes"],
          "...or directly in front of the question, unchanged (the user types the blank lines the model asks for)")
    st, x = c.req("PATCH", f"/api/chats/{pc['id']}", {"prompt_place": ""})
    c.stream(pc["id"], {"content": "Good morning."})
    check([m["content"] for m in FakeAI.seen[-1]["messages"] if m["role"] == "system"] == [spaced],
          "...and as the system message it is unchanged too")
    r, text = c.req("GET", f"/api/chats/{pc['id']}/export?format=md", raw=True)
    check("Hearthvault's own instructions: off" in text and "**System prompt (all chats):**" not in text
          and "**System prompt (this chat):**" in text, "...and the export says so and shows only the chat's prompt")
    c.req("DELETE", f"/api/chats/{pc['id']}")
    c.req("PUT", "/api/settings", {"global_system_prompt": ""})

    print("\nFixes from the first week of use")
    app.ALLOW_PRIVATE_PAGES = False
    try:
        app.check_public("http://localhost/x")
        check(False, "a private-address refusal says which address")
    except app.WebError as e:
        check("looked up as" in str(e) and ("127.0.0.1" in str(e) or "::1" in str(e)), "a private-address refusal says which address the name became")
    app.ALLOW_PRIVATE_PAGES = True
    page = app.read_page(f"http://127.0.0.1:{fake_port}/gzip.html")
    check(page["title"] == "Packed" and "unpacked it correctly" in page["text"], "compressed (gzip) pages are unpacked")
    check("Chrome" in FakeAI.seen_headers.get("User-Agent", "") and "gzip" in FakeAI.seen_headers.get("Accept-Encoding", ""),
          "pages are requested the way an ordinary browser asks for them")
    st, rchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "repeater", "web": True})
    asked = []
    events = run_with_approvals(rchat["id"], {"content": "go"}, lambda t: asked.append(t) or True)
    tools = json.loads(events[-1]["message"]["tools"])
    check(len(asked) == 1 and tools[1].get("repeat") and tools[1]["status"] == "done",
          "the same search asked twice in one answer is done once (no second prompt)")
    real_timeout = app.APPROVAL_TIMEOUT
    app.APPROVAL_TIMEOUT = 2
    st, achat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "asker", "web": True})
    asked = []
    events = run_with_approvals(achat["id"], {"content": "go"}, lambda t: asked.append(t) and None)
    app.APPROVAL_TIMEOUT = real_timeout
    tools = json.loads(events[-1]["message"]["tools"])
    check(len(asked) == 1 and [t["status"] for t in tools] == ["timeout"] and events[-1]["message"]["content"],
          "after one request goes unanswered, it doesn't ask again in that answer, and still answers")
    st, b = c.req("POST", "/api/sites/blocked", {"domain": "old-blocked.example"})
    with app.Store(tmp / "chats.db").connect() as db:
        db.execute("UPDATE blocked_sites SET auto=1, created='2020-01-01T00:00:00-06:00' WHERE domain='old-blocked.example'")
    st, b = c.req("GET", "/api/sites/blocked")
    check(all(x["domain"] != "old-blocked.example" for x in b), "sites added automatically come off the do-not-use list after 30 days")
    app.ALLOW_PRIVATE_PAGES = False

    d = app.demote_headings("# Big title\n## Part\ntext\n```\n# not a heading (code)\n```\n###### deep")
    check(d.split("\n")[0] == "#### Big title" and d.split("\n")[1] == "##### Part" and "\n# not a heading (code)" in d
          and d.endswith("###### deep"), "headings in answers are pushed down in exports (code blocks untouched)")

    print("\nBulk deletion")
    for d in ("one.example", "two.example", "three.example"):
        c.req("POST", "/api/sites/blocked", {"domain": d})
    ids = [x["id"] for x in c.req("GET", "/api/sites/blocked")[1] if x["domain"] in ("one.example", "two.example")]
    st, left = c.req("POST", "/api/sites/blocked/delete", {"ids": ids})
    check(st == 200 and [x["domain"] for x in left] == ["three.example"], "several do-not-use sites can be deleted at once")
    c.req("POST", "/api/sites/blocked/delete", {"ids": [x["id"] for x in left]})
    check(c.req("POST", "/api/sites/trusted/delete", {"ids": "all"})[0] == 400, "bulk deletion needs a list of ids")
    st, log = c.req("GET", "/api/requests")
    st, after = c.req("POST", "/api/requests/delete", {"ids": [r["id"] for r in log[:3]]})
    check(st == 200 and len(after) == len(log) - 3, "outbound log entries can be deleted in bulk")

    print("\nDatabase upgrade")
    old = tmp / "old" / "chats.db"
    old.parent.mkdir()
    with sqlite3.connect(str(old)) as db:
        db.executescript("CREATE TABLE chats(id INTEGER PRIMARY KEY, title TEXT, backend_id INTEGER, model TEXT, "
                         "system_prompt TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0, created TEXT, updated TEXT);"
                         "CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id INTEGER, role TEXT, content TEXT, "
                         "thinking TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', backend TEXT NOT NULL DEFAULT '', "
                         "created TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, tokens_estimated INTEGER NOT NULL DEFAULT 0, "
                         "first_token_ms INTEGER, duration_ms INTEGER, tokens_per_sec REAL, gpu_percent INTEGER, "
                         "status TEXT NOT NULL DEFAULT 'ok', error TEXT NOT NULL DEFAULT '');"
                         "INSERT INTO chats(title, model) VALUES('Old chat', 'tiny');"
                         "INSERT INTO chats(title, model, system_prompt) VALUES('Copied', 'tiny', 'Be kind.');"
                         "INSERT INTO chats(title, model, system_prompt) VALUES('Own', 'tiny', 'Be brief.');"
                         "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);"
                         "INSERT INTO settings VALUES('default_system_prompt', 'Be kind.');")
    up = app.Store(old)
    chat_old = up.chat(1)
    check(chat_old["title"] == "Old chat" and chat_old["web"] == 0 and chat_old["think"] == "", "a version 1 database is upgraded in place")
    with up.connect() as db:
        check("tools" in {r["name"] for r in db.execute("PRAGMA table_info(messages)")}, "messages get the tools column")
    st_old = up.settings()
    check(st_old["global_system_prompt"] == "Be kind." and st_old["default_system_prompt"] == "",
          "the old default system prompt becomes the prompt for all chats")
    check(up.chat(2)["system_prompt"] == "" and up.chat(3)["system_prompt"] == "Be brief.",
          "copies of it are removed from chats (no doubles); other chat prompts stay")
    app.Store(old)
    check(app.Store(old).settings()["global_system_prompt"] == "Be kind.", "the move happens only once")
    app.ALLOW_PRIVATE_PAGES = False

    log = tmp / "searx-test.log"
    log.write_text("HEARTHVAULT-ERROR\nTraceback (most recent call last):\n  File \"src/lxml/etree.pyx\", line 75, in init lxml.etree\n"
                   "ImportError: DLL load failed while importing _elementpath: An Application Control policy has blocked this file.\n")
    msg = app.startup_error(log)
    check("Smart App Control" in msg and "Windows said: ImportError" in msg,
          "a private-search start blocked by Windows app control is explained in plain words")

    print("\nMemories")
    me = app.machine_name(app.Store(tmp / "chats.db"))
    st, m1 = c.req("POST", "/api/memories", {"text": "The household is in  Springfield.", "always": True})
    check(st == 201 and m1["text"] == "The household is in Springfield." and m1["created_on"] == me and m1["source"] == "you",
          "a memory can be added; it records this machine")
    st, m2 = c.req("POST", "/api/memories", {"text": "Biscuit the cat takes a joint supplement every morning.", "scope": "person",
                                             "about": "Biscuit"})
    st, m3 = c.req("POST", "/api/memories", {"text": "The gate code changes every month.", "scope": "household"})
    st, m4 = c.req("POST", "/api/memories", {"text": "It has a 16 GB graphics card.", "scope": "machine",
                                             "about": "OTHERPC"})
    st, m5 = c.req("POST", "/api/memories", {"text": "It has 64 GB of RAM.", "scope": "machine"})
    check(m5["about"] == me, "a machine memory is about this machine unless another is named")
    check(c.req("POST", "/api/memories", {"text": "Likes tea", "scope": "person"})[0] == 400, "a person memory needs a name")
    check(c.req("POST", "/api/memories", {"text": "  "})[0] == 400, "an empty memory is refused")
    st, mm = c.req("GET", "/api/memories")
    check(len(mm["memories"]) == 5 and "OTHERPC" in mm["machines"] and mm["people"] == ["Biscuit"], "memories are listed")
    st, mchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    check(mchat["memory"] == 1, "chats use memory by default")
    st, ev = c.stream(mchat["id"], {"content": "What medication does Biscuit take?"})
    sys_text = FakeAI.seen[-1]["messages"][0]["content"]
    check("Springfield" in sys_text and "joint supplement" in sys_text and "gate code" not in sys_text and "16 GB graphics" not in sys_text,
          "relevant memories and 'always' ones are sent; others are not")
    check("64 GB" not in sys_text and f"This computer is called {me}" in sys_text, "...and the model knows which computer it is on")
    check("tools" not in FakeAI.seen[-1], "an ordinary question offers no tools")
    used = json.loads(ev[-1]["message"]["memories"])
    check(sorted(u["id"] for u in used) == sorted([m1["id"], m2["id"]]), "the reply records which memories it used")
    c.stream(mchat["id"], {"content": "How much RAM does this PC have?"})
    check("64 GB" in FakeAI.seen[-1]["messages"][0]["content"], "this machine's own memories are used")
    c.stream(mchat["id"], {"content": "What graphics card does OTHERPC have?"})
    check("16 GB graphics" in FakeAI.seen[-1]["messages"][0]["content"], "another machine's memories are used when it is named")
    st, r = c.req("PATCH", f"/api/memories/{m3['id']}", {"text": "The gate code changes every two months."})
    check(st == 200 and r["text"].endswith("two months.") and r["updated_on"] == me, "a memory can be changed")
    c.req("PATCH", f"/api/chats/{mchat['id']}", {"memory": False})
    st, ev = c.stream(mchat["id"], {"content": "What medication does Biscuit take?"})
    check(not any("joint supplement" in m["content"] for m in FakeAI.seen[-1]["messages"] if m["role"] == "system")
          and not ev[-1]["message"]["memories"], "with Memory off nothing is sent")
    r, text = c.req("GET", f"/api/chats/{mchat['id']}/export?format=md", raw=True)
    check("Memories used:" in text and "joint supplement" in text, "chat exports list the memories each answer used")

    # the model suggests memories; the user approves, edits or skips each one
    st, rchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "rememberer"})
    asked = []

    def answer(t):
        asked.append(t)
        time.sleep(1.2)                     # the user takes a moment over each card
        if "dog" in t["memory"]["text"]:
            return {"allow": True, "memory": {"text": "Our dog is a three-year-old Labrador.", "scope": "household", "always": 1}}
        return False
    events = run_with_approvals(rchat["id"], {"content": "Please remember that our dog is a Labrador. I like jazz"}, answer)
    check("save_memory" in [t["function"]["name"] for t in FakeAI.seen[0 - 2]["tools"]] if len(FakeAI.seen) > 1 else False,
          "asking to remember offers the save tool")
    check(len(asked) == 2 and asked[0]["memory"]["text"] == "our dog is a Labrador.", "each suggested memory waits for you")
    st, mm = c.req("GET", "/api/memories")
    dog = [m for m in mm["memories"] if "Labrador" in m["text"]]
    check(len(dog) == 1 and dog[0]["text"] == "Our dog is a three-year-old Labrador." and dog[0]["always"] == 1
          and dog[0]["source"] == "chat" and dog[0]["chat_id"] == rchat["id"], "an approved memory is saved as you edited it")
    check(not any("jazz" in m["text"] for m in mm["memories"]), "a skipped memory is not saved")
    saved = json.loads(events[-1]["message"]["tools"])
    check([t["status"] for t in saved] == ["done", "denied"] and "now in the household memory" in events[-1]["message"]["content"],
          "the model is told what was saved and what wasn't")
    check("Nothing was saved" not in events[-1]["message"]["content"], "...and a real save gets no 'nothing was saved' note")
    st, rfull = c.req("GET", f"/api/chats/{rchat['id']}")
    last_reply = [m for m in rfull["messages"] if m["role"] == "assistant"][-1]
    check(last_reply["first_token_ms"] is not None and last_reply["first_token_ms"] < 1000,
          "time spent on a Save card doesn't count as waiting for the model's first word")
    st, cchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "claimer"})
    st, ev = c.stream(cchat["id"], {"content": "Please save the contractor's email address"})
    check("save_memory" in [t["function"]["name"] for t in (FakeAI.seen[-1].get("tools") or [])],
          "'Please save the…' counts as asking to remember (the save tool is offered)")
    check(ev[-1]["message"]["content"].startswith("*Nothing was saved: the model can't save by itself."),
          "a model that claims it saved something, when nothing was saved, gets a note saying so")
    c.stream(cchat["id"], {"content": "Thanks"})
    check(not any("Nothing was saved" in str(m["content"]) for m in FakeAI.seen[-1]["messages"] if m["role"] == "assistant"),
          "...a note the model never sees again")
    check(not app.claims_save("Those weren\u2019t saved unless you click Save.") and not app.claims_save(
          "The file was saved in your Downloads folder.") and app.claims_save("This has been saved to your memories."),
          "...and only real claims of a save count, not advice about saving")
    c.req("DELETE", f"/api/chats/{cchat['id']}")
    r, text = c.req("GET", f"/api/chats/{rchat['id']}/export?format=md", raw=True)
    check("Memories suggested:" in text and "Saved: Our dog" in text and "Web activity" not in text,
          "chat exports list suggested memories")
    st, bad = c.req("POST", "/api/approvals/a0123456789abcdef", {"allow": True, "memory": {"text": ""}})
    check(st == 400, "an emptied memory can't be approved")

    # export and import (to move memories to another PC)
    r, text = c.req("GET", "/api/memories/export?format=json", raw=True)
    exported_mem = json.loads(text)
    check(r.status == 200 and exported_mem["kind"] == "hearthvault-memories" and len(exported_mem["memories"]) == 6
          and all(m.get("uid") and m.get("created_on") for m in exported_mem["memories"]), "memories export with their machine and id")
    r, text = c.req("GET", f"/api/memories/export?format=md&ids={m1['id']},{m2['id']}", raw=True)
    check("# Household memories" in text and "## Household" in text and "## About Biscuit" in text and "gate" not in text,
          "a selection exports as readable Markdown, grouped")
    other = app.Store(tmp / "pc2.db")
    got = other.import_memories(exported_mem["memories"], "PC2")
    check(got["added"] == 6 and {m["created_on"] for m in other.memories()} == {me}, "importing on another PC keeps where they came from")
    again = other.import_memories(exported_mem["memories"], "PC2")
    check(again["added"] == 0 and again["unchanged"] == 6 and len(other.memories()) == 6, "importing twice adds nothing twice")
    newer = [dict(exported_mem["memories"][0], text="The household is in Springfield, 12345.", updated="2099-01-01T00:00:00+00:00")]
    check(other.import_memories(newer, "PC2")["updated"] == 1 and any("12345" in m["text"] for m in other.memories()),
          "a newer copy replaces an older one")
    st, r = c.req("POST", "/api/memories/import", {"kind": "something-else", "memories": []})
    check(st == 400, "a file that isn't a memories export is refused")
    st, r = c.req("POST", "/api/memories/import", exported_mem)
    check(st == 200 and r["unchanged"] == 6, "the page can import a memories file")
    st, r = c.req("POST", "/api/memories/delete", {"ids": [m3["id"], m4["id"]]})
    check(st == 200 and r["deleted"] == 2 and len(c.req("GET", "/api/memories")[1]["memories"]) == 4, "memories can be deleted")

    st, ping = c.req("GET", "/api/ping")
    check(st == 200 and len(ping["build"]) == 12 and ping["restart_needed"] is False, "ping says which build is running")
    cutter = socket.socket()
    cutter.bind(("127.0.0.1", 0))
    cutter.listen(5)

    def cut_off():                 # like a site whose security filter drops automated readers mid-handshake
        while True:
            conn, _ = cutter.accept()
            conn.recv(4096)
            conn.shutdown(socket.SHUT_WR)
            time.sleep(0.3)
            conn.close()
    threading.Thread(target=cut_off, daemon=True).start()
    app.ALLOW_PRIVATE_PAGES = True        # the test site runs on this PC
    try:
        app.read_page(f"https://127.0.0.1:{cutter.getsockname()[1]}/")
        cut = None
    except app.WebError as e:
        cut = e
    app.ALLOW_PRIVATE_PAGES = False
    check(isinstance(cut, app.SiteBlocksReaders) and "closed the secure connection" in str(cut),
          "a site that cuts the secure connection is treated like one that refuses readers (do-not-use list)")

    print("\nHome hub")
    check(app.home_address("192.168.1.5") and app.home_address("100.101.2.3") and app.home_address("::ffff:10.0.0.2")
          and not app.home_address("8.8.8.8") and not app.home_address("2001:4860::1"), "home-network addresses are told apart")
    hub_port = free_port()
    check(app.pick_home_addresses({"10.5.0.2", "192.168.4.38", "127.0.0.1"}) == ["192.168.4.38"]
          and app.pick_home_addresses({"10.0.0.7"}) == ["10.0.0.7"], "VPN addresses are left out when a home address exists")

    def hreq(method, path, body=None, headers=None, form=False):
        h = {"Host": f"127.0.0.1:{hub_port}", **(headers or {})}
        data = None
        if body is not None:
            data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
            h.setdefault("Content-Type", "application/x-www-form-urlencoded" if form else "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", hub_port, timeout=10)
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        text = r.read().decode("utf-8", "replace")
        conn.close()
        return r, text
    st, h = c.req("GET", "/api/hub")
    check(st == 200 and not h["enabled"] and not h["running"], "the home hub is off by default")
    try:
        hreq("GET", "/")
        reached = True
    except OSError:
        reached = False
    check(not reached, "...so nothing listens on the home network")
    st, h = c.req("PUT", "/api/hub", {"enabled": True, "port": hub_port})
    check(h["addresses"][0] == f"http://{socket.gethostname().lower()}:{hub_port}",
          "the hub's address list starts with the PC's name (it outlasts a changed IP address)")
    check(st == 200 and h["running"] and h["port"] == hub_port and all(a.endswith(f":{hub_port}") for a in h["addresses"]),
          "turning it on listens on the home network and shows the addresses to open")
    r, text = hreq("GET", "/")
    check(r.status == 200 and "Pair this device" in text and "form-action 'self'" in (r.getheader("Content-Security-Policy") or ""),
          "an unpaired device gets the pairing page")
    r, text = hreq("GET", "/api/chats")
    check(r.status == 401, "...and nothing else")
    r, text = hreq("GET", "/", headers={"Host": f"evil.example.com:{hub_port}"})
    check(r.status == 403, "another domain name is refused (DNS rebinding)")
    origin = {"Origin": f"http://127.0.0.1:{hub_port}"}
    r, text = hreq("POST", "/api/pair", {"name": "Laptop", "code": "ABCD-EFGH"}, origin, form=True)
    check(r.status == 400 and "no pairing code waiting" in text, "pairing needs a code made on the hub")
    st, h = c.req("POST", "/api/hub/code", {})
    code = h["code"]["code"]
    check(re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code) is not None and h["code"]["seconds"] > 500, "the hub makes a one-time code")
    r, text = hreq("POST", "/api/pair", {"name": "Laptop", "code": "WXYZ-2345"}, origin, form=True)
    check(r.status == 400 and "Check it on the hub PC" in text, "a wrong code is refused")
    r, text = hreq("POST", "/api/pair", {"name": "Laptop", "code": code}, {"Origin": "http://evil.example.com"}, form=True)
    check(r.status == 403, "another site can't submit the pairing form")
    r, text = hreq("POST", "/api/pair", {"name": "Laptop", "code": code.lower().replace("-", " ")}, origin, form=True)
    cookie = (r.getheader("Set-Cookie") or "").split(";")[0]
    check(r.status == 303 and cookie.startswith("hv_device=") and "HttpOnly" in r.getheader("Set-Cookie")
          and "SameSite=Strict" in r.getheader("Set-Cookie"), "the right code pairs the device (case and dashes don't matter)")
    r, text = hreq("POST", "/api/pair", {"name": "Other", "code": code}, origin, form=True)
    check(r.status == 400, "a code works only once")
    dev = {"Cookie": cookie}
    r, text = hreq("GET", "/api/state", headers=dev)
    state = json.loads(text)
    check(r.status == 200 and state["remote"]["device"] == "Laptop", "the paired device can use Hearthvault and knows it is remote")
    check(hreq("GET", "/api/chats", headers=dev)[0].status == 200, "...including chats")
    for method, path, body in (("POST", "/api/shutdown", {}), ("PUT", "/api/settings", {"theme": "dark"}),
                               ("POST", "/api/backends", {"name": "x", "base_url": "http://1.2.3.4/v1"}), ("GET", "/api/hub", None),
                               ("POST", "/api/hub/code", {}), ("POST", "/api/websearch/remove", {})):
        r, text = hreq(method, path, body, {**dev, **origin})
        check(r.status == 403, f"a paired device can't {method} {path}")
    r, text = hreq("POST", "/api/memories", {"text": "Runs on battery most of the day.", "scope": "machine"}, {**dev, **origin})
    mem = json.loads(text)
    check(r.status == 201 and mem["about"] == "Laptop" and mem["created_on"] == "Laptop",
          "memories from a paired device record that device as the computer")
    c.req("POST", "/api/hub/code", {})
    for _ in range(5):
        r, text = hreq("POST", "/api/pair", {"name": "Guess", "code": "AAAA-AAAA"}, origin, form=True)
    check("Too many wrong codes" in text and c.req("GET", "/api/hub")[1]["code"] is None, "five wrong codes cancel the code")
    st, h = c.req("GET", "/api/hub")
    laptop = next(d for d in h["devices"] if d["name"] == "Laptop")
    check(laptop["last_ip"] == "127.0.0.1" and "token_hash" not in laptop, "the hub lists paired devices (without their secrets)")
    c.req("POST", "/api/hub/devices/delete", {"ids": [laptop["id"]]})
    check(hreq("GET", "/api/chats", headers=dev)[0].status == 401, "a removed device can't use it any more")

    print("\nFinding the hub, and asking to join it")
    check(not app.discover_hubs(wait=1.0, targets=["127.0.0.1"]), "a hub doesn't list itself when it looks for hubs")
    st, err = c.req("POST", "/api/link/join", {"url": f"127.0.0.1:{hub_port}"})
    check(st == 502 and "hub itself" in err["error"], "...and can't ask to join itself")
    st, code = c.req("POST", "/api/hub/code", {})
    st, err = c.req("POST", "/api/link", {"url": f"127.0.0.1:{hub_port}", "code": code["code"]["code"]})
    check(st == 502 and "hub itself" in err["error"] and c.req("GET", "/api/hub")[1]["code"], "...or link to itself with a code")
    app.ALLOW_SELF_LINK = True      # from here on this one program plays both the PC and the hub
    found = app.discover_hubs(wait=1.0, targets=["127.0.0.1"])
    check(any(f["url"].endswith(f":{hub_port}") and f["version"] == app.VERSION for f in found),
          "the hub answers PCs that look for it on the home network")
    r, text = hreq("POST", "/api/join", {"name": "Kitchen tablet"}, origin, form=True)
    join_cookie = (r.getheader("Set-Cookie") or "").split(";")[0]
    check(r.status == 303 and join_cookie.startswith("hv_join=") and "HttpOnly" in r.getheader("Set-Cookie"),
          "a browser can ask to join without a code")
    r, page_html = hreq("GET", "/", headers={"Cookie": join_cookie})
    number = re.search(r'class="joinnumber">(\d{4})<', page_html).group(1)
    check("Waiting to join" in page_html and 'http-equiv="refresh"' in page_html, "...and waits on a page that shows its number")
    r, css = hreq("GET", "/style.css", headers={"Cookie": join_cookie})
    r2, logo = hreq("GET", "/logo.svg", headers={"Cookie": join_cookie})
    check("text/css" in r.getheader("Content-Type") and "<svg" in logo, "...with its style and logo (not the page again)")
    check(hreq("GET", "/api/chats", headers={"Cookie": join_cookie})[0].status == 401, "...without any access while it waits")
    st, h = c.req("GET", "/api/hub")
    req1 = next(j for j in h["joins"] if j["name"] == "Kitchen tablet")
    check(req1["number"] == number and req1["kind"] == "browser" and "secret" not in req1 and "token" not in req1,
          "the hub lists the request with the same number (and nothing secret)")
    st, h = c.req("POST", f"/api/hub/joins/{req1['id']}", {"approve": True})
    check(st == 200 and not h["joins"] and any(d["name"] == "Kitchen tablet" for d in h["devices"]), "approving it pairs the device")
    r, _ = hreq("GET", "/", headers={"Cookie": join_cookie})
    tablet = {"Cookie": (r.getheader("Set-Cookie") or "")}
    cookies = r.msg.get_all("Set-Cookie")
    dev_cookie = next(x.split(";")[0] for x in cookies if x.startswith("hv_device="))
    check(r.status == 303 and hreq("GET", "/api/chats", headers={"Cookie": dev_cookie})[0].status == 200,
          "...and the waiting page opens Hearthvault on its next check")
    check(hreq("GET", "/", headers={"Cookie": join_cookie})[1].count("Ask to join") >= 1, "the approval is handed out only once")
    r, _ = hreq("POST", "/api/join", {"name": "Stranger"}, origin, form=True)
    strange = (r.getheader("Set-Cookie") or "").split(";")[0]
    sid = next(j for j in c.req("GET", "/api/hub")[1]["joins"] if j["name"] == "Stranger")["id"]
    check(hreq("POST", f"/api/hub/joins/{sid}", {"approve": True}, {"Cookie": dev_cookie, **origin})[0].status == 403,
          "a paired device can't approve requests (only someone at the hub PC)")
    c.req("POST", f"/api/hub/joins/{sid}", {"approve": False})
    check("denied" in hreq("GET", "/", headers={"Cookie": strange})[1], "a denied device is told so")
    for i in range(4):
        r, text = hreq("POST", "/api/join", {"name": f"Flood {i}"}, origin, form=True)
    check(r.status == 400 and "Too many" in text, "one address can't flood the hub with requests")
    for j in c.req("GET", "/api/hub")[1]["joins"]:
        c.req("POST", f"/api/hub/joins/{j['id']}", {"approve": False})

    st, ln = c.req("POST", "/api/link/join", {"url": f"127.0.0.1:{hub_port}"})
    check(st == 200 and ln["pending"] and len(ln["pending"]["number"]) == 4 and "secret" not in ln["pending"],
          "a PC's own Hearthvault asks to join (its secret stays out of the page)")
    st, ln2 = c.req("POST", "/api/link/join/check", {})
    check(ln2["state"] == "waiting" and ln2["link"] is None, "...and waits")
    pcreq = next(j for j in c.req("GET", "/api/hub")[1]["joins"] if j["kind"] == "pc")
    check(pcreq["number"] == ln["pending"]["number"] and pcreq["name"] == ln["computer"], "the hub shows the PC's request and number")
    c.req("POST", f"/api/hub/joins/{pcreq['id']}", {"approve": True})
    st, ln3 = c.req("POST", "/api/link/join/check", {})
    check(ln3["state"] == "approved" and ln3["link"] and ln3["pending"] is None, "once approved, the PC is linked")
    st, sent = c.req("POST", "/api/link/details", {})
    check(st == 200 and sent["added"] + sent["updated"] + sent["unchanged"] >= 2, "...and can send its details")
    c.req("DELETE", "/api/link")
    for d in c.req("GET", "/api/hub")[1]["devices"]:
        if d["name"] == "Kitchen tablet":
            c.req("POST", "/api/hub/devices/delete", {"ids": [d["id"]]})
    with sqlite3.connect(str(Path(tmp) / "chats.db")) as db:
        db.execute("DELETE FROM memories WHERE uid LIKE 'pc-%'")

    print("\nLink a PC's own Hearthvault to the hub")
    # (this app links to its own hub listener: the PC side and the hub side are the same program)
    st, ln = c.req("GET", "/api/link")
    check(st == 200 and ln["link"] is None, "a PC starts unlinked")
    for bad in ("", "https://office-pc:8780", "8.8.8.8:8780", "http://user:pw@127.0.0.1:1"):
        st, err = c.req("POST", "/api/link", {"url": bad, "code": "AAAA-AAAA"})
        check(st == 400, f"a hub address that isn't plain http on the home network is refused ({bad or 'empty'})")
    hub_url = f"127.0.0.1:{hub_port}"
    st, err = c.req("POST", "/api/link", {"url": hub_url, "code": "AAAA-AAAA"})
    check(st == 502 and ("no pairing code waiting" in err["error"] or "isn't right" in err["error"]),
          "linking needs a code from the hub's Add a device")
    st, code = c.req("POST", "/api/hub/code", {})
    st, ln = c.req("POST", "/api/link", {"url": hub_url, "code": code["code"]["code"]})
    check(st == 200 and ln["link"]["url"] == f"http://127.0.0.1:{hub_port}" and ln["link"]["hub_name"] and "token" not in ln["link"],
          "a PC links with the hub's code (and its key never reaches the page)")
    st, h = c.req("GET", "/api/hub")
    pc = next(d for d in h["devices"] if d["kind"] == "pc")
    check(pc["name"] == ln["computer"] and pc["version"] == app.VERSION, "the hub lists the PC by its computer name and version")
    with sqlite3.connect(str(Path(tmp) / "chats.db")) as db:
        token = db.execute("SELECT token FROM hub_link").fetchone()[0]
    bearer = {"Authorization": "Bearer " + token}
    check(hreq("GET", "/api/chats", headers=bearer)[0].status == 200, "the linked PC is a paired device on the hub")
    check(hreq("GET", "/api/link", headers=bearer)[0].status == 403 and hreq("POST", "/api/link/details", {}, bearer)[0].status == 403,
          "a linked PC can't use the hub's own link settings")
    st, sent = c.req("POST", "/api/link/details", {})
    check(st == 200 and sent["added"] >= 2 and sent["link"]["last_sent"], "Send this PC's details puts them in the hub's memories")
    st, mems = c.req("GET", "/api/memories")
    pcmems = [m for m in mems["memories"] if m["uid"].startswith("pc-") and m["about"] == ln["computer"]]
    check(len(pcmems) == sent["added"] and all(m["created_on"] == ln["computer"] and m["source"] == "system" for m in pcmems),
          "...as memories about that PC, recorded as coming from it")
    st, sent = c.req("POST", "/api/link/details", {})
    check(sent["added"] == 0 and sent["unchanged"] == len(pcmems), "sending again updates them, no copies")
    foreign = [{"uid": "pc-otherpc-hardware", "text": "Other PC: lots of RAM", "about": "Other PC", "scope": "machine"}]
    r, text = hreq("POST", "/api/pc/details", {"memories": foreign}, bearer)
    check(r.status == 400, "a linked PC can only send details about itself")
    r, text = hreq("POST", "/api/pc/details", {"memories": [{**pcmems[0], "uid": "pc-x-secret"}]}, bearer)
    check(r.status == 400, "...and only the standard details")
    check(hreq("POST", "/api/pc/details", {"memories": pcmems}, dev)[0].status in (401, 403),
          "a browser device can't send PC details")
    check(c.req("POST", "/api/pc/details", {"memories": pcmems})[0] == 403, "...nor can the page on the hub itself")
    st, reqs = c.req("GET", "/api/requests")
    check(any(q["kind"] == "hub" and q["status"] == "sent" for q in (reqs if isinstance(reqs, list) else reqs["requests"])), "requests to the hub are logged")
    st, ln = c.req("DELETE", "/api/link")
    check(ln["link"] is None and not any(d["kind"] == "pc" for d in c.req("GET", "/api/hub")[1]["devices"]),
          "Unlink forgets the key here and removes the PC from the hub")
    check(hreq("GET", "/api/chats", headers=bearer)[0].status == 401, "...so the old key no longer works")
    c.req("POST", "/api/memories/delete", {"ids": [m["id"] for m in pcmems]})

    st, h = c.req("PUT", "/api/hub", {"enabled": False})
    try:
        hreq("GET", "/")
        reached = True
    except OSError:
        reached = False
    check(not h["running"] and not reached, "turning the hub off stops listening")
    check(c.req("PUT", "/api/hub", {"port": port})[0] == 400, "the hub can't use the main port")
    c.req("POST", "/api/memories/delete", {"ids": [mem["id"]]})

    print("\nRenamed from Local AI Chat")
    old_settings = {"kind": "local-ai-chat-settings", "settings": {"global_system_prompt": "From the old name"}}
    st, r = c.req("POST", "/api/settings/import", old_settings)
    check(st == 200, "settings files from Local AI Chat (the old name) still import")
    c.req("PUT", "/api/settings", {"global_system_prompt": ""})
    if shutil.which("sh") and sys.platform != "win32":
        home = Path(tempfile.mkdtemp())
        old_dir, new_dir = home / "Local AI Chat", home / "Hearthvault"
        (old_dir / "data").mkdir(parents=True)
        (old_dir / "web").mkdir()
        (old_dir / "data" / "chats.db").write_text("my chats")
        for f in ("local_ai_chat.py", "local_ai_chat.sh", "LICENSE", "web/app.js"):
            (old_dir / f).write_text("old")
        env = dict(os.environ, HOME=str(home), HEARTHVAULT_RAW=str(ROOT))
        out = subprocess.run(["sh", str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=60)
        check(out.returncode == 0 and (new_dir / "data" / "chats.db").read_text() == "my chats"
              and (new_dir / "hearthvault.py").exists(), "the Mac/Linux installer moves the chats into the Hearthvault folder")
        check(not old_dir.exists(), "...and removes the old program files")
        shutil.rmtree(home, ignore_errors=True)

    print("\nSettings export and import")
    c.req("PUT", "/api/settings", {"global_system_prompt": "Answer in plain English.", "default_web": "1"})
    c.req("POST", "/api/sites/trusted", {"domain": "trusted-one.org"})
    c.req("POST", "/api/sites/blocked", {"domain": "blocked-one.com"})
    c.req("POST", "/api/backends", {"name": "Ollama (this PC)", "base_url": "http://127.0.0.1:11500/v1", "kind": "ollama"})
    c.req("POST", "/api/backends", {"name": "Keyed", "base_url": "https://api.example.com/v1", "kind": "openai", "api_key": SECRET})
    r, text = c.req("GET", "/api/settings/export", raw=True)
    exported = json.loads(text)
    check(r.status == 200 and "settings" in (r.getheader("Content-Disposition") or ""), "settings download as a file")
    check("default_model" not in exported["settings"], "model choices aren't exported (each PC has its own models)")
    check(SECRET not in text and "default_backend_id" not in exported["settings"]
          and any(b["needs_key"] for b in exported["backends"]), "the file has no API keys or PC-specific ids, but says which backends need a key")
    check("trusted-one.org" in exported["trusted_sites"] and any(b["domain"] == "blocked-one.com" for b in exported["blocked_sites"])
          and exported["settings"]["global_system_prompt"] == "Answer in plain English.", "it has the sites and prompts")
    other = tmp / "other-pc.db"
    store2 = app.Store(other)
    done = app.settings_import(store2, exported)
    st2 = store2.settings()
    names = {b["name"] for b in store2.backends()}
    check(st2["global_system_prompt"] == "Answer in plain English." and st2["default_web"] == "1", "importing on another PC copies the settings")
    check({b["name"] for b in exported["backends"]} <= names and done["backends_updated"] >= 1 and done["backends_added"] >= 1,
          "...adds missing backends and updates same-named ones")
    default = next(b for b in store2.backends() if str(b["id"]) == st2["default_backend_id"])
    check(default["name"] == exported["default_backend"], "...and keeps the same default backend")
    check(store2.site_for("trusted", "https://www.trusted-one.org/x") and store2.site_for("blocked", "https://blocked-one.com/"),
          "...and the sites")
    check(done["need_keys"] and not any(b["has_key"] for b in store2.backends()), "...and asks for API keys to be typed again")
    store3 = app.Store(tmp / "third-pc.db")
    app.settings_import(store3, {"kind": app.SETTINGS_KIND, "blocked_sites": [
        {"domain": "auto-one.com", "reason": "Added automatically: refused (403 Forbidden)..", "auto": True},
        {"domain": "mine-one.com", "reason": "Added by you", "auto": False}]})
    got = {r["domain"]: r for r in store3.site_list("blocked")}
    check(got["auto-one.com"]["auto"] and not got["mine-one.com"]["auto"] and ".." not in got["auto-one.com"]["reason"],
          "sites blocked automatically stay automatic (so they still expire) and lose the double full stop")
    again = app.settings_import(store2, exported)
    check(again["backends_added"] == 0 and again["sites_added"] == 0 and len(store2.backends()) == len(names),
          "importing twice adds nothing twice")
    st, r = c.req("POST", "/api/settings/import", {"chats": []})
    check(st == 400 and "settings export" in r["error"], "a file that isn't a settings export is refused")
    st, r = c.req("POST", "/api/settings/import", exported)
    check(st == 200 and r["backends_added"] == 0, "the page can import a settings file")

    print("\nThis PC's details as memories")
    st, r = c.req("POST", "/api/memories/computer", {})
    name = r["computer"]
    texts = {m["uid"].rsplit("-", 1)[1]: m for m in r["memories"]}
    check(st == 200 and r["added"] == len(r["memories"]) >= 2 and texts["hardware"]["text"].startswith(name + ": ")
          and "GB RAM" in texts["hardware"]["text"], "Fill in this PC's details adds standard memories about this computer")
    check(all(m["scope"] == "machine" and m["about"] == name for m in r["memories"]) and texts["hardware"]["always"] == 1
          and texts.get("drives", {"always": 0})["always"] == 0, "...about this computer, the hardware one always used")
    st, r2 = c.req("POST", "/api/memories/computer", {})
    check(r2["added"] == 0 and r2["unchanged"] == len(r["memories"]), "doing it again updates them instead of adding copies")
    st, mems = c.req("GET", "/api/memories")
    mine = [m for m in mems["memories"] if m["uid"].startswith("pc-")]
    check(len(mine) == len(r["memories"]) and all(m["source"] == "system" for m in mine), "...and they're marked as PC details")
    c.req("POST", "/api/memories/delete", {"ids": [m["id"] for m in mine]})
    check(app.os_description() and app.cpu_description(), "the system and processor are described")

    print("\nHelp page")
    page_html = (Path(app.__file__).parent / "web" / "index.html").read_text("utf-8")
    site = subprocess.run([sys.executable, str(Path(__file__).parent / "make_site_pages.py"), "--check"],
                          capture_output=True, text=True)
    docs = Path(app.__file__).parent / "docs"
    app_js = (Path(app.__file__).parent / "web" / "app.js").read_text("utf-8")
    block = re.search(r"// <site-help-search>.*?\n(.*?)// </site-help-search>", app_js, re.S).group(1)
    check(block in (docs / "help.html").read_text("utf-8") and "function helpTerms" in block
          and "prefix" in block and "helpText(node)" in block,
          "the website's Help search is the app's, word for word (matches the word being typed; keeps table spaces)")
    sitemap_text = (docs / "sitemap.xml").read_text("utf-8")
    robots_text = (docs / "robots.txt").read_text("utf-8")
    unlisted = [p.name for p in docs.glob("*.html")
                if f"<loc>https://hearthvault.org/{'' if p.name == 'index.html' else p.name}</loc>" not in sitemap_text]
    check(not unlisted and "Sitemap: https://hearthvault.org/sitemap.xml" in robots_text
          and "Disallow: /ROADMAP.md" in robots_text and "Disallow: /fonts/" in robots_text,
          "every website page is in sitemap.xml (add new ones to SITE_PAGES) and robots.txt points to it"
          + (": missing " + ", ".join(unlisted) if unlisted else ""))
    check(site.returncode == 0, "the website's Help, Mission and What's new pages match the app (run tests/make_site_pages.py)"
          + (": " + site.stdout.strip() if site.returncode else ""))
    lim = app.fit_limits({"gpus": [{"name": "GTX 1080 Ti", "memory": 11 * app.GB}], "ram": 64 * app.GB})
    lim6 = app.fit_limits({"gpus": [{"name": "RTX 4050", "memory": 6 * app.GB}], "ram": 16 * app.GB})
    none = app.fit_limits({"gpus": [], "ram": 16 * app.GB})
    check(lim["gpu_gb"] == 8.5 and lim["site_filter"] == "Up to 8 GB" and lim["partly_gb"] > 30
          and lim6["gpu_gb"] == 4.0 and lim6["site_filter"] == "Up to 8 GB"
          and none["gpu_gb"] == 0 and none["partly_gb"] == 5.5
          and all(app.model_fit(lim["gpu_gb"], {"gpus": [{"memory": 11 * app.GB}], "ram": 64 * app.GB}) == "gpu" for _ in [0]),
          "Settings → Models gives the largest download that runs on the graphics card, and the ollama.com filter")
    hint = app.cant_reach("http://127.0.0.1:11434/api/chat", "refused")
    check("Ollama isn't running on this PC" in hint and "reload" in hint and "refused" in hint
          and "LM Studio isn't answering" in app.cant_reach("http://localhost:1234/v1/models", "refused")
          and "Is that computer on" in app.cant_reach("http://192.168.1.20:11434/v1/models", "timed out")
          and "Is the backend running" in app.cant_reach("https://api.example.com/v1/models", "refused"),
          "a backend that doesn't answer gets a hint on how to start it (Ollama, LM Studio, another computer)")
    check("Still in development" in page_html and "Still in development" in (Path(app.__file__).parent / "README.md").read_text("utf-8")
          and "Still in development" in (Path(app.__file__).parent / "docs" / "index.html").read_text("utf-8"),
          "Help, the README and the website say Hearthvault is still in development")
    check('id="help-sends"' in page_html and "phones home" not in page_html
          and "Outbound requests" in page_html, "Help explains what Hearthvault sends")
    words = re.findall(r"<code>([^<]+)</code>", page_html.split('class="helpwords"')[1].split("</p>")[0])
    check(len(words) >= 8 and all(app.REMEMBER_WORDS.search(w.replace("&#39;", "'")) for w in words),
          "every 'remember' phrase listed in Help really makes a chat offer to save a memory")
    check(not app.REMEMBER_WORDS.search("What's the capital of France?"), "...and an ordinary question doesn't")
    topics = re.findall(r'href="#/help/(\w+)"', page_html)
    check(topics and all(f'id="help-{t}"' in page_html for t in topics), "every Help topic link has its section")

    check('id="missionView"' in page_html and 'href="#/mission"' in page_html
          and page_html.count('<td class="pro">') >= 10 and page_html.count('<td class="con">') >= 10,
          "the Mission page is linked and compares Hearthvault with a paid AI subscription")

    print("\nQuestions about the app")
    st, old = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    with sqlite3.connect(str(tmp / "chats.db")) as db:          # an Ask Hearthvault chat from 0.9.4
        db.execute("UPDATE chats SET kind='support', pinned=1, title='Ask Hearthvault' WHERE id=?", (old["id"],))
    check(app.Store(tmp / "chats.db").retire_support_chat() == 1, "an old Ask Hearthvault chat is found at start")
    st, r = c.req("GET", f"/api/chats/{old['id']}")
    check(r["kind"] == "" and not r["pinned"] and c.req("DELETE", f"/api/chats/{old['id']}")[0] == 200,
          "...and becomes an ordinary chat, unpinned, that can be deleted")
    st, ordinary = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    st, ev = c.stream(ordinary["id"], {"content": "Where do I click save in the app?"})
    sys_text = FakeAI.seen[-1]["messages"][0]["content"]
    notes = [e for e in ev if e["type"] == "note"]
    check("asked about the Hearthvault app itself" in sys_text and "From Help page" in sys_text
          and "searching the Help page" in sys_text and "Ask Hearthvault" not in sys_text
          and notes and notes[0]["help_search"] == "Where do I click save in the app?"
          and "search the Help page" in ev[-1]["message"]["content"],
          "a question about the app gets the Help excerpts and a note pointing to the Help search")
    check(sum(1 for m in FakeAI.seen[-1]["messages"] if m["role"] == "system") == 1, "...and still only one system message")
    check(app.asks_about_app("How do i get help in this system?"), "'in this system' counts as a question about the app")
    c.stream(ordinary["id"], {"content": "What is the capital of France?"})
    sys_text = FakeAI.seen[-1]["messages"][0]["content"]
    check("asked about the Hearthvault app itself" not in sys_text and "Don't guess how Hearthvault itself works" in sys_text,
          "...other questions don't (but every chat is told not to guess about the app)")
    check(not any("This answer may get Hearthvault" in str(m["content"]) for m in FakeAI.seen[-1]["messages"]
                  if m["role"] == "assistant"),
          "Hearthvault's notes on a saved answer aren't sent back to the model as its own words")
    c.req("DELETE", f"/api/chats/{ordinary['id']}")
    st, r = c.req("POST", "/api/backends", {"name": "Plain again", "base_url": f"http://127.0.0.1:{fake_port}/v1",
                                            "kind": "openai"})
    plain2 = r["id"]
    for model, native in (("thinkonly", ollama_id), ("thinkonly", plain2), ("cutoff", ollama_id)):
        st, rc = c.req("POST", "/api/chats", {"backend_id": native, "model": model})
        st, ev = c.stream(rc["id"], {"content": "Explain everything."})
        last = ev[-1]["message"]
        if model == "thinkonly":
            check(last["status"] == "error" and "stopped before it answered" in last["error"]
                  and "ran out of room" in last["error"] and "Regenerate" in last["error"],
                  f"a reply with thinking but no answer is a failure that says why ({'Ollama' if native == ollama_id else 'OpenAI-style'})")
        else:
            check(last["status"] == "ok" and "The answer was cut off" in last["content"] and "Half an ans" in last["content"],
                  "an answer cut off for lack of room says so")
        c.req("DELETE", f"/api/chats/{rc['id']}")
    c.req("DELETE", f"/api/backends/{plain2}")
    check(app.help_budget(4096, 3000, 5000) < 5000 and app.help_budget(16384, 300, 5000) == 5000
          and app.help_budget(4096, 50000, 5000) == 2500,
          "help excerpts are sized to what the model can read at once (Ollama's 4k default gets fewer)")
    picked = app.HelpDocs.pick("Can I attach an Excel spreadsheet?")
    check(any("xls" in body.lower() for _, body, _, _ in picked) and sum(len(b) for _, b, _, _ in picked) <= app.APP_HELP_BUDGET + 3000
          and {src for src, _, _, _ in picked} <= {"Help page", "README.md"},
          "the excerpts follow the question, come only from Help and the README, and stay within the budget")

    print("\nExport: only what the chats show, and the private details check")
    st, pc = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    c.stream(pc["id"], {"content": "Old question: our gate code is 4821, call 936-555-0142."})
    c.req("POST", f"/api/chats/{pc['id']}/fresh", {})
    c.req("PATCH", f"/api/chats/{pc['id']}", {"title": "Family notes"})      # (the title came from the first message)
    c.stream(pc["id"], {"content": "Our son Ben has asthma. Email sam.rivers@example.com for 1234 Oak Hollow Lane."})
    r, text = c.req("GET", f"/api/export?ids={pc['id']}&format=md&visible=1", raw=True)
    check("Ben has asthma" in text and "4821" not in text and "936-555-0142" not in text and "folded away" in text,
          "'only what the chats show' leaves out messages folded away by Start fresh")
    r, text = c.req("GET", f"/api/export?ids={pc['id']}&format=md", raw=True)
    check("4821" in text, "...and without it they're still exported")
    c.req("PUT", "/api/settings", {"default_backend_id": str(ollama_id), "default_model": "tiny:1b"})
    r, text = c.req("POST", f"/api/export/check?ids={pc['id']}&format=md&visible=1", {}, raw=True)
    events = [json.loads(x) for x in text.splitlines() if x.strip()]
    done = next(e["done"] for e in events if "done" in e)
    found = {f["text"]: f for f in done["findings"]}
    check(not any(re.search(r"Left out -", n) for n in done["notes"]), "the count of left-out suggestions is never negative")
    check(events[0]["start"]["model"] == "tiny:1b" and any("progress" in e for e in events), "the check streams its progress")
    check({"sam.rivers@example.com", "1234 Oak Hollow Lane", "Ben has asthma"} <= set(found)
          and "invented words" not in found and "4821" not in found,
          "it finds details by pattern and by the default model (only words really in the export, not the folded part)")
    check(found["Ben has asthma"]["source"] == "model" and "son" in found["Ben has asthma"]["before"],
          "...each with the words around it for review")
    sent = [m for m in FakeAI.seen if m["messages"][0]["content"].startswith("You check")][-1]["messages"][-1]["content"]
    check("Ben has asthma" in sent and "### Assistant" not in sent and "tokens" not in sent and "Backend:" not in sent,
          "the model reads the chat itself, not the lines the export adds (headings, times, models, speeds)")
    app_words = app.own_words()
    check([h for h in ("Hearthvault", "home hub", "1239 tokens", "53.0 tokens/s", "http://office-pc:8780", "tiny:1b",
                       "Mia Rivers", "allergic to penicillin")
           if app.keep_model_finding(h, ["tiny:1b"], app_words)] == ["Mia Rivers", "allergic to penicillin"],
          "the model's suggestions that are Hearthvault's own words, model names or speed figures are left out")
    check(all(app.keep_model_finding(h, [], app_words) for h in ("Emma", "Emma Lindqvist", "Patel")),
          "...matching whole words only (the README's gemma4 doesn't hide the name Emma)")
    said = ("Our daughter Emma Lindqvist has a peanut allergy and sees Dr. Patel at Oakridge Pediatrics. We're away "
            "Dec 20–27, the gate code is 4821.\nAnswer: Emma has the allergy; Oakridge Pediatrics and Dr. Patel know. "
            "Enjoy Dec 20-27, Emma Lindqvist!\nClarify the gate code confusion; the gate code 4821 might be wrong.")
    parts = app.expand_findings([("Our daughter Emma Lindqvist", "child"), ("sees Dr. Patel at Oakridge Pediatrics", "clinic"),
                                 ("We're away Dec 20–27", "away")], said)
    check({"Emma Lindqvist", "Emma", "Dr. Patel", "Oakridge Pediatrics", "Dec 20–27"} <= {h for h, _ in parts},
          "names, places and dates inside a longer finding are listed on their own")
    cleaned = app.remove_details(said, app.clean_remove_list([h for h, _ in parts] + ["4821"]))
    check(not re.search(r"Emma|Lindqvist|Patel|Oakridge|Dec 20|4821", cleaned),
          "...so they're removed wherever the answer repeats them (a hyphen matches an en dash)")
    check(app.remove_details("Peanut allergies are serious; her peanut allergy.", ["peanut allergy"])
          == "[removed] are serious; her [removed].", "...and in the plural")
    check(app.remove_details("Away December 20-27, then Dec. 20 - 27 again.", ["Dec 20–27"])
          == "Away [removed], then [removed] again.", "...and with the month written out or the dash spaced")
    merged = app.gather_findings("Dr. Patel’s office. **Dr. Patel** said so.", [("Dr. Patel’s", "doctor"), ("**Dr. Patel**", "doctor")], "pattern")
    check(list(merged) == ["dr. patel"] and merged["dr. patel"]["text"] == "Dr. Patel" and merged["dr. patel"]["count"] == 2,
          "the same detail written differently is listed once (no possessive, no Markdown marks)")
    spots = app.same_spots([{"text": "Dec 20–27"}, {"text": "December 20-27"}, {"text": "Emma"}],
                           "Away Dec 20–27 and December 20-27, Emma.")
    check([f["text"] for f in spots] == ["Dec 20–27", "Emma"], "...and so is a detail that matches exactly the same places")
    found_here = {h: k for h, k in app.pattern_findings("Emma sees Dr. Patel at Oakridge Pediatrics.")}
    check(found_here.get("Dr. Patel") == "doctor's name" and found_here.get("Oakridge Pediatrics") == "medical provider",
          "doctors and medical providers are found by pattern too, whatever the model does")
    ranges = [h for h, k in app.pattern_findings("Away Dec 20–27, back December 28th to Jan 3. Meeting Dec 8.")
              if k.startswith("dates")]
    check(ranges == ["Dec 20–27", "December 28th to Jan 3"], "date ranges (a trip or time away) are found by pattern too")
    check([h for h, k in app.pattern_findings("Gate code: `4821` (home)")] == ["4821"], "...without Markdown marks around it")
    check([h for h, k in app.pattern_findings(said) if k == "code or password"] == ["4821", "4821"] and "confusion" in cleaned and "might" in cleaned,
          "the code pattern only takes something with a digit in it")
    r, text = c.req("POST", f"/api/export?ids={pc['id']}&format=md&visible=1",
                    {"remove": ["Ben has asthma", "sam.rivers@example.com"]}, raw=True)
    check("Ben has asthma" not in text and "sam.rivers@example.com" not in text and text.count("[removed]") >= 2
          and "1234 Oak Hollow Lane" in text, "the file has the ticked details replaced with [removed], the rest kept")
    r, text = c.req("POST", f"/api/export?ids={pc['id']}&format=json&visible=1", {"remove": ["Ben has asthma"]}, raw=True)
    check("Ben has asthma" not in text and "[removed]" in json.loads(text)["chats"][0]["messages"][0]["content"],
          "...in JSON exports too")
    check(c.req("POST", f"/api/export?ids={pc['id']}", {"remove": "all"})[0] == 400, "a bad removal list is refused")
    st, plain = c.req("POST", "/api/backends", {"name": "Cloud thing", "base_url": "https://api.example.com/v1"})
    c.req("PUT", "/api/settings", {"default_backend_id": str(plain["id"]), "default_model": "big"})
    seen_before = len(FakeAI.seen)
    r, text = c.req("POST", f"/api/export/check?ids={pc['id']}&format=md", {}, raw=True)
    done = json.loads(text.splitlines()[-1])["done"]
    check(len(FakeAI.seen) == seen_before and any("internet" in n for n in done["notes"]) and done["findings"],
          "a default backend on the internet is never sent the export; the pattern check still runs")
    c.req("DELETE", f"/api/backends/{plain['id']}")
    c.req("PUT", "/api/settings", {"default_backend_id": str(ollama_id), "default_model": ""})
    st, empty = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    c.stream(empty["id"], {"content": "x"})
    c.req("POST", f"/api/chats/{empty['id']}/fresh", {})
    st, r = c.req("GET", f"/api/export?ids={empty['id']}&visible=1")
    check(st == 400 and "Start fresh" in r["error"], "a chat with everything folded away explains why there's nothing to export")
    c.req("DELETE", f"/api/chats/{pc['id']}"); c.req("DELETE", f"/api/chats/{empty['id']}")

    print("\nAttachments: pictures and documents")
    import base64
    b64 = lambda b: base64.b64encode(b).decode()
    text, pages = app.pdf_text(make_pdf(["Water heater replaced in 2024.", "Filter size (16x25x1)."]))
    check(pages == 1 and "Water heater replaced in 2024." in text and "Filter size (16x25x1)." in text,
          "the PDF reader gets the text out of a PDF, page by page")
    check(text.index("Water heater") < text.index("Filter size") and "\n" in text.split("[Page 1]")[1].strip(),
          "...in reading order, one line per line")
    text, _ = app.pdf_text(make_pdf(["Packed text inside."], compress=True))
    check("Packed text inside." in text, "...also from compressed PDFs")
    for bad, what in ((make_pdf([]), "scanned"), (make_pdf(["Secret"], encrypt=True), "locked"),
                      (b"%PDF-1.4 garbage", "damaged")):
        try:
            app.pdf_text(bad)
            check(False, f"a {what} PDF is explained, not read as nonsense")
        except app.ScannedPdf:
            check(what == "scanned", f"a {what} PDF is explained, not read as nonsense")
        except app.DocumentError as e:
            check(any(w in str(e) for w in ("locked", "damaged")), f"a {what} PDF is explained, not read as nonsense")
    helv = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    shifted = b"<< /Type /Font /Subtype /Type1 /BaseFont /Odd /Encoding << /Differences [65 /Z] >> >>"
    text, _ = app.pdf_text(make_raw_pdf(b"BT /F1 12 Tf 72 700 Td (Before) Tj ET q BT /F2 12 Tf 72 680 Td (A) Tj ET Q "
                                        b"BT 72 660 Td (After A) Tj ET", {"F1": helv, "F2": shifted}))
    check(text.split("\n")[1:] == ["Before", "Z", "After A"], "the PDF reader puts the font back after Q, as PDF does")
    cmap = (b"begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange 3 beginbfchar <0041> <0048> <0042> <0069> "
            b"<0043> <0021> endbfchar endcmap")
    text, _ = app.pdf_text(make_raw_pdf(b"BT /F1 12 Tf 72 700 Td (ABC) Tj ET",
                                        {"F1": (b"<< /Type /Font /Subtype /TrueType /BaseFont /Arial /ToUnicode %d 0 R >>", cmap)}))
    check(text.endswith("Hi!"), "a simple font's two-byte character map is read as one-byte codes (Word and InDesign PDFs)")
    text, _ = app.pdf_text(make_raw_pdf(b"BT /F1 12 Tf 72 700 Td /Span <</ActualText <FEFF004E00610074007500720065>>> BDC "
                                        b"(NATURE) Tj EMC ( of things) Tj ET", {"F1": helv}))
    check(text.endswith("Nature of things"), "a span's own text (ActualText) is used in place of its glyphs (small caps)")
    even = b"<< /Type /Font /Subtype /Type1 /BaseFont /Even /FirstChar 32 /LastChar 126 /Widths [%s] >>" % b" ".join([b"500"] * 95)
    text, _ = app.pdf_text(make_raw_pdf(b"BT /F1 12 Tf 3 Tc 72 700 Td (cu) Tj 18 0 Td (rrently) Tj ET", {"F1": even}))
    check(text.endswith("currently"), "letter spacing (Tc) doesn't split words in justified text")
    text, _ = app.pdf_text(make_raw_pdf(b"BT /F1 12 Tf 72 700 Td (Keep) Tj 1 0 0 1 x y Tm (going) Tj ET", {"F1": helv}))
    check("Keep" in text and "going" in text, "one odd instruction doesn't lose the rest of the page")
    check(app.docx_text(make_docx(["First paragraph", "Second &amp; last"])) == "First paragraph\nSecond & last",
          "Word (.docx) files are read paragraph by paragraph")
    check(app.plain_text("caf\u00e9".encode("utf-16")) == "caf\u00e9" and app.plain_text("caf\u00e9".encode("cp1252")) == "caf\u00e9",
          "text files in UTF-16 or Windows encodings are read")
    check(app.plain_text(b"\x00\x01\x02binary") is None, "binary files are not taken for text")
    data_dir = Path(__file__).resolve().parent / "data"
    sheet_lines = ['Water heater,1249.99,2024-03-15,"Garage, 50 gal"', 'Filters (6-pack),59,2024-04-01,"Size 16x25x1, ""MERV 8"""',
                   "Biscuit,Cat,4", "Rex,Dog,6.5", "TRUE,,caf\u00e9"]
    for f, label in (("sample-book.xlsx", "Excel workbook"), ("sample-book.xls", "Excel workbook"),
                     ("sample-book.ods", "OpenDocument spreadsheet")):
        text, sheets, mime = app.read_document(f, (data_dir / f).read_bytes())
        check(sheets == 2 and "[Sheet: Budget]" in text and "[Sheet: Pets]" in text and all(l in text for l in sheet_lines)
              and app.DOC_KINDS[mime][0] == label, f"{f}: every sheet, as rows of values, dates as dates")
    text, _, _ = app.read_document("sample-book.xls", (data_dir / "sample-book.xls").read_bytes())
    check("Total,1308.99" in text, "...formulas show their calculated value")
    for f in ("sample-notes.doc", "sample-notes.odt", "sample-notes.rtf"):
        text, _, mime = app.read_document(f, (data_dir / f).read_bytes())
        check("The furnace filter is 16x25x1." in text and "R\u00e9sum\u00e9 caf\u00e9 \u2014 \u201csmart quotes\u201d" in text
              and "Room\tPaint\nKitchen\tSage green" in text, f"{f}: paragraphs, accents and table rows")
    for f in ("sample-garden.pptx", "sample-garden.odp"):
        text, slides, _ = app.read_document(f, (data_dir / f).read_bytes())
        check(slides == 2 and text.startswith("[Slide 1]\nSpring garden plan") and "About $300 for seeds and soil" in text,
              f"{f}: each slide's text")
    for bad, why in ((b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "damaged"),
                     (b"PK\x03\x04 not a real zip", "damaged")):
        try:
            app.read_document("x.xlsx", bad)
            check(False, f"a {why} Office file is refused with the reason")
        except app.DocumentError as e:
            check("damaged" in str(e), f"a {why} Office file is refused with the reason")
    import io as _io, zipfile as _zip
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><workbook/>')
    try:
        app.read_document("bomb.xlsx", buf.getvalue())
        check(False, "Office files with XML tricks (entities) are refused")
    except app.DocumentError:
        check(True, "Office files with XML tricks (entities) are refused")

    st, att = c.req("POST", "/api/attachments", {"name": "shot.png", "data": b64(PNG)})
    check(st == 201 and att["kind"] == "image" and att["mime"] == "image/png" and att["message_id"] is None,
          "a pasted picture is kept until its message is sent")
    r, _ = c.req("GET", f"/api/attachments/{att['id']}", raw=True)
    check(r.status == 200 and r.getheader("Content-Type") == "image/png" and r.getheader("X-Content-Type-Options") == "nosniff",
          "the page can show the picture (from this app only)")
    st, notes = c.req("POST", "/api/attachments", {"name": "notes.txt", "data": b64("Boiler serviced in March.".encode())})
    check(st == 201 and notes["kind"] == "document" and notes["chars"] == 25 and "text" not in notes,
          "a text file is read when attached (its text stays on the server)")
    r, body = c.req("GET", f"/api/attachments/{notes['id']}", raw=True)
    check(r.getheader("Content-Type") == "application/octet-stream" and "attachment" in (r.getheader("Content-Disposition") or ""),
          "attached documents download; the page never opens them itself")
    st, pdf = c.req("POST", "/api/attachments", {"name": "report.pdf", "data": b64(make_pdf(["Span 3 welds are cracked."]))})
    check(st == 201 and pdf["pages"] == 1 and pdf["mime"] == "application/pdf", "a PDF is read when attached")
    st, err = c.req("POST", "/api/attachments", {"name": "scan.pdf", "data": b64(make_pdf([]))})
    check(st == 400 and "no page pictures" in err["error"] and "Snip" in err["error"],
          "a PDF with no text and no pictures to take out is refused with the reason and what to do")
    data_dir = Path(__file__).resolve().parent / "data"
    st, scan = c.req("POST", "/api/attachments", {"name": "Clinic visit.pdf", "data": b64((data_dir / "scan-clinic.pdf").read_bytes())})
    pics = scan.get("scan", {}).get("pictures", [])
    check(st == 201 and scan["scan"]["pages"] == 2 and len(pics) == 2 and pics[0]["mime"] == "image/jpeg"
          and pics[1]["mime"] == "image/png" and pics[0]["name"] == "Clinic visit - page 1.jpg"
          and base64.b64decode(pics[0]["data"])[:3] == b"\xff\xd8\xff" and base64.b64decode(pics[1]["data"])[:4] == b"\x89PNG",
          "a scanned PDF hands back its page pictures (a JPEG page as it is, a grey bitmap page as PNG)")
    bw = c.req("POST", "/api/attachments", {"name": "bw.pdf", "data": b64((data_dir / "scan-bw.pdf").read_bytes())})[1]
    check(bw["scan"]["missed"] == 0 and base64.b64decode(bw["scan"]["pictures"][0]["data"])[:4] == b"\x89PNG",
          "...a black-and-white bitmap scan too")
    c.req("DELETE", f"/api/attachments/{bw['id']}")
    st, fax = c.req("POST", "/api/attachments", {"name": "fax.pdf", "data": b64((data_dir / "scan-fax.pdf").read_bytes())})
    expected = zlib.decompress((data_dir / "scan-fax.expected").read_bytes())
    got = b"".join(png_rows(base64.b64decode(p["data"])) for p in fax["scan"]["pictures"])
    check(st == 201 and fax["scan"]["missed"] == 0 and got == expected,
          "...and a fax-format (CCITT Group 4 and Group 3, as an image and as a stencil) scan, pixel for pixel")
    c.req("DELETE", f"/api/attachments/{fax['id']}")
    st, err = c.req("POST", "/api/attachments", {"name": "j.pdf", "data": b64((data_dir / "scan-jbig2.pdf").read_bytes())})
    check(st == 400 and "Snip each page" in err["error"] and "JBIG2 black-and-white pictures" in err["error"],
          "...a scan in a form it can't take out (JBIG2) names the format and suggests snipping the pages")
    page_atts = [c.req("POST", "/api/attachments", {"name": p["name"], "data": p["data"]})[1] for p in pics]
    st, schat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "seer:1b"})
    st, ev = c.stream(schat["id"], {"content": "What is the lot number?",
                                    "attachments": [scan["id"]] + [a["id"] for a in page_atts]})
    sent = FakeAI.seen[-1]["messages"][-1]["content"]
    check(isinstance(sent, list) and sum(1 for p in sent if p.get("type") == "image_url") == 2
          and "a note from Hearthvault, not the user" in sent[0]["text"] and "Its text is only in the pictures" in sent[0]["text"]
          and "Its text:" not in sent[0]["text"],
          "the model gets the scan's note and its pages as pictures")
    reply = ev[-1]["message"]["content"]
    check("check them against the original" in reply and scan["scan"] and app.attachment_info(
          {**scan, "text": app.SCAN_PREFIX + " ...)", "file": ""})["scan"],
          "...and the answer carries a note to check names and numbers against the original")
    c.stream(schat["id"], {"content": "Thanks"})
    check(not any("scanned pages from pictures" in str(m["content"]) for m in FakeAI.seen[-1]["messages"]
                  if m["role"] == "assistant"), "...a note the model never sees again")
    c.req("DELETE", f"/api/chats/{schat['id']}")
    st, err = c.req("POST", "/api/attachments", {"name": "song.mp3", "data": b64(b"ID3\x03\x00\x00\x00binary\x00\x01")})
    check(st == 400 and "Excel" in err["error"], "files it can't read are refused with what it can read")
    st, xl = c.req("POST", "/api/attachments", {"name": "Budget.xlsx", "data": b64((Path(__file__).resolve().parent / "data" / "sample-book.xlsx").read_bytes())})
    check(st == 201 and xl["pages"] == 2 and "spreadsheetml" in xl["mime"] and app.attachment_line({**xl, "chars": xl["chars"]}).startswith(
        "Budget.xlsx (Excel workbook, 2 sheets,"), "a spreadsheet is attached and described as a workbook with its sheets")
    c.req("DELETE", f"/api/attachments/{xl['id']}")
    st, err = c.req("POST", "/api/attachments", {"name": "x.txt", "data": "not base64!"})
    check(st == 400, "a damaged upload is refused")
    st, gone = c.req("POST", "/api/attachments", {"name": "oops.txt", "data": b64(b"Never mind.")})
    check(c.req("DELETE", f"/api/attachments/{gone['id']}")[0] == 200, "an attachment can be removed before sending")

    st, achat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "tiny:1b"})
    st, err = c.req("POST", f"/api/chats/{achat['id']}/send", {"content": "What is this?", "attachments": [att["id"]]})
    check(st == 400 and "can't read pictures" in err["error"], "a picture for a model that can't read pictures is refused before sending")
    st, m = c.req("GET", f"/api/backends/{ollama_id}/models")
    check(m["models"][0]["vision"] is False, "the model list says which models read pictures")
    FakeAI.seen.clear()
    st, ev = c.stream(achat["id"], {"content": "When was it serviced?", "attachments": [notes["id"], pdf["id"]]})
    sent = FakeAI.seen[-1]["messages"][-1]["content"]
    check(st == 200 and isinstance(sent, str) and "Boiler serviced in March." in sent and "Span 3 welds are cracked." in sent
          and sent.rstrip().endswith("When was it serviced?"), "attached documents go to the model before the question")
    st, full = c.req("GET", f"/api/chats/{achat['id']}")
    user = full["messages"][-2]
    check([a["name"] for a in user["attachments"]] == ["notes.txt", "report.pdf"], "the chat lists a message's attachments")
    check(c.req("DELETE", f"/api/attachments/{notes['id']}")[0] == 400, "a sent attachment stays with the chat")
    st, err = c.req("POST", f"/api/chats/{achat['id']}/send", {"content": "again", "attachments": [notes["id"]]})
    check(st == 400, "an attachment can't be sent twice")

    st, vchat = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "seer:1b"})
    FakeAI.seen.clear()
    st, ev = c.stream(vchat["id"], {"content": "", "attachments": [att["id"]]})
    parts = FakeAI.seen[-1]["messages"][-1]["content"]
    check(isinstance(parts, list) and parts[1]["image_url"]["url"].startswith("data:image/png;base64,iVBOR"),
          "pictures go to a model that reads them (as the OpenAI image format)")
    st, vfull = c.req("GET", f"/api/chats/{vchat['id']}")
    check(vfull["title"] == "shot.png", "a message with only a picture is allowed; the chat is named after it")
    FakeAI.seen.clear()
    c.stream(vchat["id"], {"content": "And now?"})
    first = FakeAI.seen[-1]["messages"][1]["content"]
    check(isinstance(first, list) and len(first) == 2, "earlier pictures stay in the conversation")
    c.req("PATCH", f"/api/chats/{vchat['id']}", {"model": "tiny:1b"})
    FakeAI.seen.clear()
    st, ev = c.stream(vchat["id"], {"content": "Switched models"})
    first = FakeAI.seen[-1]["messages"][1]["content"]
    check(isinstance(first, str) and "can't see pictures" in first, "after switching to a model without sight, it's told a picture was there")

    r, md_text = c.req("GET", f"/api/chats/{achat['id']}/export?format=md", raw=True)
    check("Attached: notes.txt (text file, 25 characters)" in md_text and "Attached: report.pdf (PDF, 1 page," in md_text
          and "Boiler serviced in March." in md_text, "the Markdown export lists attachments with their text")
    r, md_text = c.req("GET", f"/api/chats/{achat['id']}/export?format=md&include=times", raw=True)
    check("Attached: notes.txt" in md_text and "Text of notes.txt" not in md_text, "...and leaves the text out when asked")
    st, js = c.req("GET", f"/api/chats/{vchat['id']}/export?format=json")
    a0 = js["chats"][0]["messages"][0]["attachments"][0]
    check(a0["data_base64"] == b64(PNG) and "file" not in a0, "the JSON export carries the picture itself")
    st, js = c.req("GET", f"/api/chats/{vchat['id']}/export?format=json&include=times")
    check("data_base64" not in js["chats"][0]["messages"][0]["attachments"][0], "...unless attachments are left out")

    st, big = c.req("POST", "/api/chats", {"backend_id": ollama_id, "model": "bigprompt"})
    st, ev = c.stream(big["id"], {"content": "Read all this"})
    done = [e for e in ev if e["type"] == "done"][0]["message"]
    check("filled all 4,096 tokens" in done["content"], "a reply says when the question didn't fit in the model's context")

    files = Path(tmp) / "attachments"
    check(sorted(f.suffix for f in files.iterdir()) == [".bin", ".bin", ".png"], "attachments are kept as files in the data folder")
    with sqlite3.connect(str(Path(tmp) / "chats.db")) as db:
        db.execute("INSERT INTO attachments(kind, name, file, created) VALUES('document','old.txt','old.bin','2020-01-01T00:00:00+00:00')")
    (files / "stray.bin").write_bytes(b"x")
    os.utime(files / "stray.bin", (time.time() - 7200, time.time() - 7200))
    app.Store(Path(tmp) / "chats.db").prune_files()
    with sqlite3.connect(str(Path(tmp) / "chats.db")) as db:
        check(not db.execute("SELECT 1 FROM attachments WHERE name='old.txt'").fetchone(), "attachments never sent are removed after a day")
    check(not (files / "stray.bin").exists(), "...and so are files left behind")
    c.req("DELETE", f"/api/chats/{vchat['id']}")
    check(sorted(f.suffix for f in files.iterdir()) == [".bin", ".bin"], "deleting a chat deletes its pictures")

    app.ALLOW_PRIVATE_PAGES = True       # the fake web site runs on this PC
    page = app.read_page(f"http://127.0.0.1:{fake_port}/file.pdf")
    check(page["title"] == "PDF: file.pdf (1 page)" and "The welds on span 3 are cracked." in page["text"],
          "read_page reads PDFs found on the web")
    page = app.read_page(f"http://127.0.0.1:{fake_port}/report")
    check("Repairs take about eight months." in page["text"], "...even when the site doesn't say it's a PDF")
    try:
        app.read_page(f"http://127.0.0.1:{fake_port}/scanned.pdf")
        check(False, "a scanned PDF on the web is a plain failure")
    except app.WebError as e:
        check(not isinstance(e, app.SiteBlocksReaders) and "scanned" in str(e),
              "a scanned PDF on the web is a plain failure (the site isn't put on the do-not-use list)")

    print("\nUpdates")
    st, state = c.req("GET", "/api/state")
    check(state["restart_needed"] is False, "no restart needed when the running copy matches the files")
    web = ROOT / "web" / "style.css"
    original = web.read_bytes()
    try:
        web.write_bytes(original + b"/* changed on disk */")
        st, state = c.req("GET", "/api/state")
        check(state["restart_needed"] is True, "after an update (even with the same version number), the page is told to restart")
        r, css = c.req("GET", "/style.css", raw=True)
        check("changed on disk" not in css, "a running copy keeps serving the page files it started with")
    finally:
        web.write_bytes(original)
    st, state = c.req("GET", "/api/state")
    check(state["restart_needed"] is False, "...and not once the files match again")
    st, r = c.req("POST", "/api/shutdown", {})
    check(st == 200 and r["stopping"], "the installer can stop a running copy")
    t.join(10)
    check(not t.is_alive(), "...and it stops")
    check(not app.already_running(port), "...and the port is free again")

    fake.shutdown()


if __name__ == "__main__":
    main()
