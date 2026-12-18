"""The SHAFT browser extension in a real Chromium: headless, a throwaway profile, and a stand-in for the native host.

Its unit tests run in Node and cannot see what only a browser decides: 0.2.0 passed them and refused every page, because
Chromium rejected its guard rule. Needs the shared Chromium (`shaft browser install`); skipped without it."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from supervisor import browser as browser_module, tabs
from supervisor.core import PROJECT

EXTENSION = PROJECT / "apps/browser-extension"
ID = "jpofceidghbgfjeknkjklabphjpnlnhc"
# The gate's copy of the project sits inside the main checkout, and a linked worktree points at it: both use its install.
ROOTS = [PROJECT, *PROJECT.parents]
if (PROJECT / ".git").is_file():
    ROOTS.append(Path((PROJECT / ".git").read_text().split(":", 1)[1].strip()).parents[2])
CHROMIUM = next((p for root in ROOTS for p in sorted(root.glob(".browsers/chromium-*/chrome-mac*/*.app/Contents/MacOS/*"))
                 if os.access(p, os.X_OK)), None)
NODE = shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node") if os.path.exists(p)), None)

# Chromium starts it as the native host: what the extension says goes to said.jsonl, files in ask/ go to the extension.
HOST = '''#!%s -I
import json, os, struct, sys, threading, time
folder = %r
def listen():
    while head := sys.stdin.buffer.read(4):
        text = sys.stdin.buffer.read(struct.unpack("=I", head)[0]).decode()
        with open(folder + "/said.jsonl", "a") as out:
            out.write(text + "\\n")
    os._exit(0)
threading.Thread(target=listen, daemon=True).start()
while True:
    for name in sorted(os.listdir(folder + "/ask")):
        if name.endswith(".json"):
            data = open(folder + "/ask/" + name, "rb").read()
            os.unlink(folder + "/ask/" + name)
            sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
            sys.stdout.buffer.flush()
    time.sleep(0.05)
'''

# Turns developer mode on, as the operator must to load the extension: without it Chromium switches off an unpacked
# extension that reloads. The setting is signed, so it cannot be written into the profile beforehand.
DEVELOPER_MODE = """
const [port, path] = require("fs").readFileSync(process.argv[1] + "/DevToolsActivePort", "utf8").split("\\n");
const socket = new WebSocket(`ws://127.0.0.1:${port}${path}`);
let last = 0;
const waiting = new Map();
const send = (method, params, sessionId) => new Promise(resolve => {
  waiting.set(++last, resolve);
  socket.send(JSON.stringify({ id: last, method, params, sessionId }));
});
socket.onmessage = event => { const m = JSON.parse(event.data); waiting.get(m.id)?.(m); };
socket.onopen = async () => {
  const { result: { targetId } } = await send("Target.createTarget", { url: "chrome://extensions/" });
  const { result: { sessionId } } = await send("Target.attachToTarget", { targetId, flatten: true });
  const expression = `new Promise(resolve => { const look = () => globalThis.chrome?.developerPrivate
    ? resolve(chrome.developerPrivate.updateProfileConfiguration({ inDeveloperMode: true })
      .then(() => chrome.developerPrivate.getProfileConfiguration()).then(c => c.inDeveloperMode))
    : setTimeout(look, 50); look(); })`;
  // While the page is still loading, Chromium can answer with an error: its first document is replaced. Ask again.
  for (;;) {
    const done = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }, sessionId);
    if (done.result?.result?.value === true) break;
    console.error(JSON.stringify(done.error ?? done.result));
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  console.log("true");
  // Left open: closing it would select the next tab, as if the operator had.
  process.exit(0);
};
"""


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.headers["Host"], self.path))
        if self.path == "/to-local":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/secret")
            self.end_headers()
            return
        body = b"<title>News</title><p>Front page text</p>"
        if self.path == "/go":
            body = b"go" if self.server.go else b"wait"
        if self.path == "/later":   # goes to a local address only when the test says so
            body += (b"<script>setInterval(async () => { if (await (await fetch('/go')).text() === 'go') "
                     b"location = 'http://127.0.0.1:%d/secret'; }, 200)</script>" % self.server.server_port)
        if self.path == "/frame":
            body += f'<iframe src="http://localhost:{self.server.server_port}/secret"></iframe>'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(NODE, "node")
class UnitTest(unittest.TestCase):
    def test_node_tests_pass(self):
        r = subprocess.run([NODE, "--test", str(EXTENSION / "tests/core.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


@unittest.skipUnless(CHROMIUM, "no shared Chromium (shaft browser install)")
class ChromiumTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="shaft-ext-")))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        self.site.seen, self.site.go = [], False
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        (self.dir / "ask").mkdir()
        host = self.dir / "host.py"
        host.write_text(HOST % (sys.executable, str(self.dir)))
        host.chmod(0o700)
        hosts = self.dir / "profile/NativeMessagingHosts"
        hosts.mkdir(parents=True)
        (hosts / "com.shaft.browser.json").write_text(json.dumps({
            "name": "com.shaft.browser", "description": "test", "path": str(host), "type": "stdio",
            "allowed_origins": [f"chrome-extension://{ID}/"]}))

    def put(self, version=None):
        """The extension as shipped, with access to all sites granted and a fast look for updates."""
        target = self.dir / "staged"
        shutil.copytree(EXTENSION, target)
        manifest = json.loads((target / "manifest.json").read_text())
        manifest["host_permissions"] = manifest.pop("optional_host_permissions")
        worker, core = target / "background.mjs", target / "core.mjs"
        fast = worker.read_text().replace("refreshEvery = 60_000", "refreshEvery = 500").replace("settleAfter = 3_000", "settleAfter = 300")
        self.assertNotEqual(fast, worker.read_text())
        worker.write_text(fast)
        if version:
            core.write_text(core.read_text().replace(manifest["version"], version))
            manifest["version"] = version
        (target / "manifest.json").write_text(json.dumps(manifest))
        # The manifest goes in last: the running extension reloads as soon as it sees a new one, whatever the rest is.
        shutil.copytree(target, self.dir / "extension", dirs_exist_ok=True, ignore=lambda *_: ["manifest.json"])
        os.replace(target / "manifest.json", self.dir / "extension/manifest.json")
        shutil.rmtree(target)
        return manifest["version"]

    def start(self):
        browser = subprocess.Popen([
            str(CHROMIUM), "--headless=new", f"--user-data-dir={self.dir / 'profile'}", "--no-first-run",
            "--use-mock-keychain", "--password-store=basic", "--disable-background-networking",
            "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable", "--remote-debugging-port=0",
            f"--disable-extensions-except={self.dir / 'extension'}", f"--load-extension={self.dir / 'extension'}",
            f"--host-resolver-rules=MAP *.example 127.0.0.1:{self.site.server_port}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)   # in our process group: a gate that is stopped takes it along

        def stop():
            if browser.poll() is None:
                browser.terminate()
                try:
                    browser.wait(10)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait()
            # Its helpers can outlive it, spinning, and would keep the profile from being removed.
            for pid, _, command in browser_module._processes():
                if f"--user-data-dir={self.dir / 'profile'} " in command + " ":
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGKILL)
        self.addCleanup(stop)
        return stop

    def said(self, want, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            path = self.dir / "said.jsonl"
            rows = [json.loads(line) for line in path.read_text().splitlines() if line.endswith("}")] if path.exists() else []
            if found := next((row for row in rows if want(row)), None):
                return found
            time.sleep(0.05)
        self.fail(f"the extension did not say it; it said {rows}")

    def ask(self, n, op, **args):
        name = self.dir / "ask" / str(n)
        name.write_text(json.dumps({"id": f"{n:032x}", "op": op, "args": args}))
        name.rename(name.with_suffix(".json"))
        return self.said(lambda row: row.get("id") == f"{n:032x}", 40)

    def test_opens_a_public_page_in_the_background_and_never_a_local_one(self):
        version = self.put()
        self.start()
        self.assertEqual(self.said(lambda row: row.get("hello"))["version"], version)
        self.assertGreaterEqual(tabs._version(version), tabs.OPEN_VERSION)

        opened = self.ask(1, "open", url="http://news.example/")
        self.assertTrue(opened["ok"], opened)
        self.assertEqual((opened["result"]["url"], opened["result"]["title"]), ("http://news.example/", "News"))
        tab = opened["result"]["tab"]
        row = next(r for r in self.ask(2, "tabs")["result"]["tabs"] if r["tab"] == tab)
        self.assertEqual((row["active"], row["shaft"]), (False, True))
        self.assertIn("Front page text", self.ask(3, "read", tab=tab)["result"]["text"])

        # A second open keeps the first tab guarded, and neither a redirect nor a frame reaches a local address.
        self.ask(4, "open", url="http://news.example/to-local")
        framed = self.ask(5, "open", url="http://news.example/frame")
        self.assertTrue(framed["ok"], framed)
        self.assertIn(("news.example", "/to-local"), self.site.seen)
        self.assertIn(("news.example", "/frame"), self.site.seen)
        self.assertNotIn("/secret", [path for _, path in self.site.seen])
        self.assertTrue(self.ask(6, "close", tab=tab)["ok"])
        self.ask(7, "open", url="http://news.example/to-local")
        self.assertNotIn("/secret", [path for _, path in self.site.seen])

    @unittest.skipUnless(NODE, "node")
    def test_an_update_on_disk_replaces_the_running_code(self):
        """The app updates the files in place; Chromium kept the old worker, under the new manifest, after a restart."""
        self.put("0.0.1")
        self.start()
        self.said(lambda row: row.get("version") == "0.0.1")
        r = subprocess.run([NODE, "-e", DEVELOPER_MODE, str(self.dir / "profile")], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "true", r.stderr)
        tab = self.ask(1, "open", url="http://news.example/later")["result"]["tab"]
        version = self.put()
        self.said(lambda row: row.get("version") == version)
        self.assertTrue(self.ask(2, "open", url="http://news.example/")["ok"])
        # The tab opened before the reload is still SHAFT's, and still kept from local addresses.
        row = next(r for r in self.ask(3, "tabs")["result"]["tabs"] if r["tab"] == tab)
        self.assertTrue(row["shaft"])
        self.site.go = True
        time.sleep(1.5)
        self.assertIn("/go", [path for _, path in self.site.seen])
        self.assertNotIn("/secret", [path for _, path in self.site.seen])


if __name__ == "__main__":
    unittest.main()
