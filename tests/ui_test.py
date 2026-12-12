#!/usr/bin/env python3
# SPDX-License-Identifier: MIT  (see LICENSE)
"""
Browser checks for the page (needs Playwright with Chromium; skipped without it).
Run:  python tests/ui_test.py   (smoke_test.py runs it too)
"""

import json
import shutil
import re
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import hearthvault as app  # noqa: E402
from make_screenshots import Demo, free_port  # noqa: E402

FAILS = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  (Playwright not installed: skipped the browser checks)")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="lac_ui_"))
    Demo.only_one = True
    fport, port = free_port(), free_port()
    fake = ThreadingHTTPServer(("127.0.0.1", fport), Demo)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    store = app.Store(tmp / "chats.db")
    with store.connect() as c:
        c.execute("UPDATE backends SET base_url=?", (f"http://127.0.0.1:{fport}/v1",))
    ready = threading.Event()
    app._hardware.update({"gpus": [{"name": "Demo GPU 12GB", "memory": 12 * app.GB}], "ram": 32 * app.GB,
                          "unified": False})       # made-up hardware, the same on every PC
    threading.Thread(target=app.serve, kwargs=dict(port=port, data_dir=tmp, open_browser=False,
                                                   ready=lambda h: ready.set()), daemon=True).start()
    ready.wait(10)
    errors = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(bypass_csp=True)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.wait_for_function("document.querySelector('#status').textContent.includes('model available')")
            page.wait_for_function("document.querySelector('#modelInp').value !== ''", timeout=5000)
            check(page.input_value("#modelInp") == "qwen3.5:9b", "with one model, it is picked and shown in the Model box")
            check(not page.is_visible("#restartBanner"), "no restart banner when nothing was updated")
            page.click("#sysBtn")
            check(page.is_checked("#sysUseGlobal") and "no system prompt for all chats" in page.text_content("#sysGlobalText"),
                  "the chat's System prompt panel shows the prompt for all chats and its switch")
            page.click("#sysClose")
            page.fill("#input", "Hello")
            page.keyboard.press("Enter")
            page.wait_for_selector(".msg.assistant .foot", timeout=20000)
            check(page.input_value("#modelInp") == "qwen3.5:9b", "the Model box still shows it after a reply")
            page.goto(f"http://127.0.0.1:{port}/#/chat/1")
            page.reload()
            page.wait_for_selector(".msg.assistant")
            page.wait_for_function("document.querySelector('#modelInp').value !== ''", timeout=5000)
            check(page.input_value("#modelInp") == "qwen3.5:9b", "a reopened chat shows its model")
            # Web search: Allow both requests, then check the saved answer and Settings.
            with store.connect() as db:
                db.execute("UPDATE settings SET value='searxng_url' WHERE key='web_provider'")
                db.execute("UPDATE settings SET value=? WHERE key='web_searxng_url'", (f"http://127.0.0.1:{fport}/searx",))
            app.ALLOW_PRIVATE_PAGES = True
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.reload()
            page.wait_for_function("document.querySelector('#status').textContent.includes('model available')")
            page.click("#webBtn")
            check(page.text_content("#webBtn") == "Web: on", "the Web switch turns on")
            page.fill("#input", "Any adoption events?")
            page.keyboard.press("Enter")
            page.wait_for_selector(".tool.pending")
            check("Search the web for" in page.text_content(".tool.pending"), "an Allow/Deny card shows the search words")
            page.click(".tool.pending >> text=Allow")
            page.wait_for_function("document.querySelectorAll('.tool').length === 2", timeout=10000)
            check("/page.html" in page.text_content(".tool.pending"), "the page card shows the full address")
            check(page.locator(".tool.pending >> text=Always allow 127.0.0.1").count() == 1,
                  "a page card offers 'Always allow' for its site")
            check(page.locator(".tool.pending >> text=Never use 127.0.0.1").count() == 1,
                  "a page card offers 'Never use' for its site")
            page.click(".tool.pending >> text=Always allow 127.0.0.1")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('trusted site')", timeout=5000)
            check(True, "'Always allow' confirms the site is now trusted")
            page.wait_for_function("document.querySelector('#sendBtn').textContent === 'Send'", timeout=20000)
            page.wait_for_selector(".msg.assistant .tool.done >> nth=1")
            check(page.locator(".msg.assistant .tool.done").count() == 2, "both cards are saved with the answer")
            check("Adoption event" in page.text_content(".msg.assistant:last-child .md:last-child"), "the answer follows the cards")
            page.goto(f"http://127.0.0.1:{port}/#/settings")
            page.wait_for_selector("#requestTable table")
            check(page.locator("#requestTable tbody tr").count() == 2, "Settings lists the two outbound requests")
            check(page.locator("#requestTable a.ellip").count() == 2, "long chat titles in the log stay on one line")
            page.click("#requestTable >> text=Select all 2 shown")
            check(page.locator("#requestTable tbody input:checked").count() == 2, "'Select all shown' ticks every row shown")
            page.click("#requestTable >> text=Delete selected (2)")
            page.click("#requestTable >> text=Click again to confirm")
            page.wait_for_function("document.querySelector('#requestTable').textContent.includes('Nothing has been sent yet')", timeout=5000)
            check(True, "selected rows are deleted in bulk after a second click")
            page.wait_for_selector("#blockedTable table")
            check("No do-not-use sites" in page.text_content("#blockedTable"), "Settings shows the (empty) do-not-use list")
            page.fill("#bSite", "https://www.slow-site.example/page")
            page.click("#bAdd")
            page.wait_for_function("document.querySelector('#blockedTable').textContent.includes('slow-site.example')", timeout=5000)
            check("Added by you" in page.text_content("#blockedTable"), "a do-not-use site can be added in Settings")
            page.click("#blockedTable button.danger:has-text('Delete') >> nth=-1")
            page.click("#blockedTable >> text=Click again to confirm")
            page.wait_for_function("document.querySelector('#blockedTable').textContent.includes('No do-not-use')", timeout=5000)
            check(True, "a do-not-use site can be deleted in Settings")
            page.wait_for_selector("#trustedTable table")
            check("127.0.0.1" in page.text_content("#trustedTable"), "Settings lists the trusted site")
            page.click("#trustedTable >> text=Edit")
            page.fill("#tSite", "example.com")
            page.click("#tAdd")
            page.wait_for_function("document.querySelector('#trustedTable').textContent.includes('example.com')", timeout=5000)
            check("127.0.0.1" not in page.text_content("#trustedTable"), "a trusted site can be edited in Settings")
            page.fill("#tSite", "co.uk")
            page.click("#tAdd")
            page.wait_for_function("document.querySelector('#toast').textContent.includes('too broad')", timeout=5000)
            check(True, "a too-broad site is explained in Settings")
            page.click("#trustedTable button.danger:has-text('Delete') >> nth=-1")
            page.click("#trustedTable >> text=Click again to confirm")
            page.wait_for_function("document.querySelector('#trustedTable').textContent.includes('No trusted sites')", timeout=5000)
            check(True, "a trusted site can be deleted in Settings (two clicks)")
            page.select_option("#wProvider", "searxng")
            check(page.locator("#wButtons >> text=Set up private search").count() == 1,
                  "private search offers a Set up button when it isn't installed")
            app.SEARXNG_ZIP = str(Path(tmp) / "no-such-searxng.zip")     # setup starts, then fails on purpose
            page.click("#wButtons >> text=Set up private search")
            page.wait_for_function("document.querySelector('#wState').textContent.includes('Problem')", timeout=15000)
            toast_text = page.text_content("#toast") if page.is_visible("#toast") else ""
            check("refused" not in toast_text, "the Set up button is accepted by the program" + (f" (toast: {toast_text})" if toast_text else ""))
            check(page.is_visible("#wSteps") and "Downloading" in page.text_content("#wSteps"),
                  "setup progress is shown, and a failure is reported as a Problem")
            check("null" not in page.text_content("#wState") and "undefined" not in page.text_content("#wState"),
                  "the private search status has no stray 'null'")
            # New chat copies the open chat's Web setting
            page.goto(f"http://127.0.0.1:{port}/#/chat/2")
            page.wait_for_selector(".msg.assistant")
            check(page.text_content("#webBtn") == "Web: on", "the web chat is open with Web on")
            page.click("#newChat")
            page.wait_for_function("document.querySelector('#chatTitle').textContent === 'New chat'")
            check(page.text_content("#webBtn") == "Web: on", "New chat keeps the open chat's Web setting")
            # "Use as this chat's prompt"
            page.goto(f"http://127.0.0.1:{port}/#/chat/2")
            page.wait_for_selector("text=Use as this chat's prompt")
            page.click("text=Use as this chat's prompt >> nth=-1")
            check(page.is_visible("#sysPanel") and "Adoption event" in page.input_value("#sysText"),
                  "'Use as this chat's prompt' puts the answer into the chat's prompt for review")
            page.click("#sysClose")
            # Wide view and the sidebar handle
            page.click("#wideBtn")
            check(page.evaluate("document.body.classList.contains('wide')"), "Wide view widens the answers")
            box = page.locator("#sideHandle").bounding_box()
            page.mouse.move(box["x"] + 2, box["y"] + 200)
            page.mouse.down()
            page.mouse.move(400, box["y"] + 200, steps=5)
            page.mouse.up()
            width = page.evaluate("document.querySelector('#side').getBoundingClientRect().width")
            check(390 <= width <= 410, f"the chat list can be resized by dragging (now {width:.0f}px)")
            page.reload()
            page.wait_for_selector("#chatTitle")
            width2 = page.evaluate("document.querySelector('#side').getBoundingClientRect().width")
            check(abs(width2 - width) < 2 and page.evaluate("document.body.classList.contains('wide')"),
                  "the sizes are remembered after reloading")
            # Settings sections
            page.goto(f"http://127.0.0.1:{port}/#/settings")
            page.wait_for_selector("#requestTable table")
            check(page.text_content("#count-requests").strip("()").isdigit(), "section headings show how many rows they have")
            page.click("#collapseAll")
            check(not page.is_visible("#requestTable"), "Collapse all folds the Settings sections")
            page.click("#sec-trusted summary")
            page.wait_for_timeout(250)     # the toggle event (which saves the choice) comes just after the click
            check(page.is_visible("#trustedTable") and not page.is_visible("#requestTable"), "one section can be opened on its own")
            page.reload()
            page.wait_for_function("document.querySelector('#count-requests').textContent !== ''")
            state = page.evaluate("[...document.querySelectorAll('details.sect')].map(d => d.dataset.sect + ':' + d.open).join(' ') + ' | ' + localStorage.getItem('lac.openSections')")
            check(page.evaluate("document.querySelector('#sec-trusted').open && !document.querySelector('#sec-requests').open"),
                  "open and closed sections are remembered" + ("" if "trusted:true" in state and "requests:false" in state else f" ({state})"))
            page.click("#expandAll")
            # Export screen
            page.goto(f"http://127.0.0.1:{port}/#/export")
            page.wait_for_selector("#exportTable table")
            check(page.locator("#exportParts input:checked").count() == 8, "the export includes everything by default")
            check("disabled" in page.get_attribute("#exDownload", "class"), "Download waits until a chat is picked")
            page.click("#exSelAll")
            page.uncheck("#exportParts input[value=thinking]")
            page.wait_for_timeout(300)
            href = page.get_attribute("#exDownload", "href") or ""
            check("ids=" in href and "thinking" not in href and "web" in href, "selected chats and options go into the download")
            page.wait_for_timeout(300)
            with store.connect() as db:
                saved = db.execute("SELECT value FROM settings WHERE key='export_include'").fetchone()[0]
            check("thinking" not in saved and "web" in saved, "the export choices are remembered (and used by each chat's Export buttons)")
            page.fill("#exFrom", "2026-01-01T08:00")
            page.fill("#exTo", "2026-01-31T18:00")
            page.dispatch_event("#exTo", "change")
            href = page.get_attribute("#exDownload", "href") or ""
            check("&from=2026-01-01T" in href and "&to=2026-0" in href, "the From and To times go into the download (as UTC)")
            check("Only messages from" in page.inner_text("#exPeriodNote"), "...and the period is spelled out")
            page.click("#exClear")
            check("from=" not in (page.get_attribute("#exDownload", "href") or ""), "Any time clears the period")
            check(page.locator("#exportTable th", has_text="Models used").count() == 1, "the export table shows the models used")
            # Updates: only on a click; this copy compared with itself is "the latest"
            app.UPDATE_RAW = Path(app.__file__).resolve().parent.as_uri()
            page.goto(f"http://127.0.0.1:{port}/#/settings/updates")
            page.wait_for_selector("#updCheck")
            check(page.is_hidden("#updResult"), "Settings → Updates checks nothing until you click")
            page.click("#updCheck")
            page.wait_for_selector("#updResult:not([hidden])")
            check("You have the latest" in page.inner_text("#updSummary") and page.is_hidden("#updRunBox"),
                  "...Check for updates says when this copy is the latest, with no Update button")
            page.route("**/api/update/check", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"this_version": "0.9.4", "latest_version": "0.9.4", "newer_version": False,
                                 "changed": ["web/app.js"], "news": ["A made-up change"], "more_news": 0,
                                 "windows": True})))
            page.click("#updCheck")
            page.wait_for_selector("#updRunBox:not([hidden])")
            check(page.inner_text("#updSummary").startswith("Newer changes are available. They aren't"),
                  "...newer changes end with a full stop before the explanation, and Update now is offered")
            page.unroute("**/api/update/check")
            # Models section
            page.goto(f"http://127.0.0.1:{port}/#/settings/models")
            page.wait_for_selector("#modelTable table")
            check(page.locator("#modelTable tbody tr").count() >= 1 and "qwen3.5:9b" in page.inner_text("#modelTable"),
                  "Settings lists the models on the Ollama backend")
            check(page.locator("#mSuggest option").count() > 5, "model names are suggested for download")
            page.wait_for_function("document.querySelector('#mHardware').textContent.includes('Demo GPU')")
            label = page.get_attribute("#mSuggest option:first-child", "label") or ""
            check("fits in graphics memory" in label, "suggestions say whether they fit this PC: " + label)
            value = page.get_attribute("#mSuggest option:first-child", "value") or ""
            check(label.startswith(value + " · "), "...and start with the model name (some browsers show only the label)")
            check("already downloaded" in (page.get_attribute("#mSuggest option[value='qwen3.5:9b']", "label") or ""),
                  "...and which are already downloaded")
            # delete several chats from the Export screen
            for i in range(2):
                page.evaluate(f"fetch('/api/chats', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{title: 'Throwaway {i}'}})}})")
            page.goto(f"http://127.0.0.1:{port}/#/export")
            page.wait_for_function("document.querySelector('#exportTable').innerText.includes('Throwaway 1')")   # the new table, not the old one
            before = page.locator("#exportTable tbody tr").count()
            page.fill("#exportTable input[type=search]", "Throwaway")
            page.click("#exSelAll")
            page.fill("#exportTable input[type=search]", "zzz-nothing")
            check(page.is_disabled("#exDelete"), "ticked chats hidden by the filter can't be deleted")
            check("can't be undone" in page.inner_text("#exDeleteNote"), "the screen warns that deleting is permanent")
            page.fill("#exportTable input[type=search]", "Throwaway")
            check(page.inner_text("#exDelete") == "Delete 2 chats", "the delete button says how many chats are ticked: ")
            page.click("#exDelete")
            check("again" in page.inner_text("#exDelete"), "...asks for a second click")
            page.click("#exDelete")
            page.wait_for_function("!document.querySelector('#exportTable').innerText.includes('Throwaway')", timeout=5000)
            try:
                page.wait_for_function(f"document.querySelectorAll('#exportTable tbody tr').length === {before - 2}", timeout=5000)
            except Exception:
                pass
            check(page.locator("#exportTable tbody tr").count() == before - 2, "...only the ticked ones")
            check("Throwaway" not in page.inner_text("#exportTable") and "Throwaway" not in page.inner_text("#chatList"),
                  "...and deletes them (also from the sidebar) ")

            # Start fresh
            page.goto(f"http://127.0.0.1:{port}/#/chat/1")
            page.wait_for_selector("#messages .msg")
            n = page.locator("#messages .msg").count()
            page.click("#freshBtn")
            page.wait_for_selector("details.earlier")
            check(page.locator("details.earlier .msg").count() == n and page.locator(".freshline").count() == 1
                  and page.is_disabled("#freshBtn"), "Start fresh folds the earlier messages away and marks the fresh start")
            page.click("details.earlier button:has-text('Include them again')")
            page.wait_for_function("!document.querySelector('details.earlier')")
            check(page.locator("#messages > .msg").count() == n and not page.is_disabled("#freshBtn"), "...and can be undone")

            # Home hub: turn it on, make a code, pair a second browser
            hub_port = free_port()
            page.goto(f"http://127.0.0.1:{port}/#/settings/hub")
            page.wait_for_selector("#hubOn")
            page.check("#hubOn")
            page.fill("#hubPort", str(hub_port))
            page.click("#hubSave")
            page.wait_for_function("document.querySelector('#hubStatus').textContent.startsWith('On.')")
            check(f":{hub_port}" in page.inner_text("#hubAddresses"), "Settings shows the address to open on other devices")
            page.click("#hubCode")
            page.wait_for_selector("#hubCodeBox .code")
            code = page.inner_text("#hubCodeBox .code")
            other = b.new_context().new_page()
            other.goto(f"http://127.0.0.1:{hub_port}/")
            check("Pair this device" in other.content(), "another device sees the pairing page first")
            check(re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code) is not None, "the pairing code is shown: " + code)
            # no code needed: the device asks to join, and the hub approves it after comparing numbers
            other.fill("form[action='/api/join'] input[name=name]", "Test laptop")
            other.click("form[action='/api/join'] button[type=submit]")
            other.wait_for_selector(".joinnumber")
            number = other.inner_text(".joinnumber")
            page.wait_for_function("document.querySelector('#hubJoins').innerText.includes('Test laptop')", timeout=10000)
            check(number in page.inner_text("#hubJoins"), "the hub shows the request to join with the same number: " + number)
            page.click("#hubJoins button.primary")
            other.wait_for_selector("#remoteLine:not([hidden])", timeout=15000)
            check(True, "after Approve, the waiting device opens Hearthvault by itself")
            other.wait_for_function("document.querySelector('#modelInp').value !== ''", timeout=10000)
            check(True, "a newly paired device's first chat starts with a model already picked: " + other.input_value("#modelInp"))
            check(f"(Hearthvault {app.VERSION})" in other.inner_text("#remoteLine"), "a paired device shows the hub's version")
            other.wait_for_function("document.querySelector('#backendInp').value !== ''")
            check("hub PC" in other.input_value("#backendInp") and "this PC" not in other.input_value("#backendInp"),
                  "a paired device calls the hub's backend 'hub PC': " + other.input_value("#backendInp"))
            check("Test laptop" in other.inner_text("#remoteLine") and other.is_hidden("#settingsLink"),
                  "after pairing it opens Hearthvault, says it uses the hub, and hides the hub's Settings")
            page.wait_for_function("document.querySelector('#hubDevices').innerText.includes('Test laptop')", timeout=10000)
            check(True, "the hub's Settings lists the new device")
            other.context.close()
            # a ticked device stays ticked through the page's regular refresh (it used to untick itself)
            page.locator("#hubDevices tbody input[type=checkbox]").first.check()
            page.wait_for_timeout(9000)
            check(page.locator("#hubDevices tbody input[type=checkbox]").first.is_checked(),
                  "a ticked device stays ticked while the hub section refreshes")
            page.locator("#hubDevices tbody input[type=checkbox]").first.uncheck()
            # this PC's own Hearthvault linked to the hub (here: to itself), then its details sent
            app.ALLOW_SELF_LINK = True
            page.click("#hubCode")
            page.wait_for_selector("#hubCodeBox .code")
            page.click("#linkOff details.pairalt summary")
            page.fill("#linkUrl", f"127.0.0.1:{hub_port}")
            page.fill("#linkCode", page.inner_text("#hubCodeBox .code"))
            page.click("#linkBtn")
            page.wait_for_selector("#linkOn:not([hidden])")
            check("Linked to" in page.inner_text("#linkStatus"), "Link to a home hub links this PC with the hub's code")
            page.click("#linkSendDetails")
            page.wait_for_function("document.querySelector('#toast').innerText.includes('details to')")
            check("Details last sent" in page.inner_text("#linkLast"), "Send this PC's details reports when they were sent")
            page.wait_for_function("document.querySelector('#hubDevices').innerText.includes('Hearthvault on a PC')", timeout=10000)
            check(True, "the hub's device list shows the linked PC as Hearthvault on a PC")
            page.click("#linkUnlink")
            page.click("#linkUnlink")
            page.wait_for_selector("#linkOff:not([hidden])")
            check(True, "Unlink (click twice) unlinks")
            page.evaluate("""async () => { const d = await (await fetch('/api/memories')).json();
                await fetch('/api/memories/delete', {method: 'POST', headers: {'Content-Type': 'application/json'},
                  body: JSON.stringify({ids: d.memories.filter(m => m.uid.startsWith('pc-')).map(m => m.id)})}); }""")
            page.uncheck("#hubOn")
            page.click("#hubSave")
            page.wait_for_function("document.querySelector('#hubStatus').textContent.startsWith('Off')")

            # an open page notices when the program behind it was updated and restarted
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.wait_for_selector("#modelInp")
            check(page.is_hidden("#reloadBanner"), "no reload banner while nothing changed")
            kept = app.STARTED_FINGERPRINT
            app.STARTED_FINGERPRINT = "f" * 64          # as if a new version had started
            page.evaluate("checkForUpdate()")
            page.wait_for_selector("#reloadBanner:not([hidden])")
            check(f"updated to version {app.VERSION}" in page.inner_text("#reloadBanner"), "it says to reload, with the version")
            page.click("#reloadBtn")
            page.wait_for_selector("#modelInp")
            page.wait_for_timeout(500)
            check(page.is_hidden("#reloadBanner"), "...and Reload brings the new page")
            app.STARTED_FINGERPRINT = kept

            # Memories screen
            page.goto(f"http://127.0.0.1:{port}/#/memories")
            page.wait_for_selector("#memTable table")
            check("This computer is called" in page.inner_text("#memMachine"), "the Memories screen names this computer")
            page.click("#memPcBtn")
            page.wait_for_function("document.querySelector('#memTable').innerText.includes('GB RAM')")
            check("PC details" in page.inner_text("#memTable") and "Details of" in page.inner_text("#toast"),
                  "Fill in this PC's details adds this computer's details to the list")
            page.evaluate("""async () => { const r = await fetch('/api/memories'); const d = await r.json();
                const ids = d.memories.filter(m => m.uid.startsWith('pc-')).map(m => m.id);
                await fetch('/api/memories/delete', {method: 'POST', headers: {'Content-Type': 'application/json'},
                  body: JSON.stringify({ids})}); }""")
            page.reload()
            page.wait_for_selector("#memTable table")
            page.fill("#memText", "We live in Springfield.")
            page.check("#memAlways")
            page.click("#memSave")
            page.wait_for_function("document.querySelector('#memTable').innerText.includes('Springfield')")
            page.select_option("#memScope", "person")
            check(page.is_visible("#memAbout") and page.inner_text("#memAboutWord") == "Person", "person memories ask for a name")
            page.fill("#memText", "Biscuit likes the window seat.")
            page.fill("#memAbout", "Biscuit")
            page.click("#memSave")
            page.wait_for_function("document.querySelector('#memTable').innerText.includes('window seat')")
            check("Person: Biscuit" in page.inner_text("#memTable") and "Always" in page.inner_text("#memTable"),
                  "added memories are listed with what they are about")
            page.click("#memTable tbody tr:has-text('Springfield') td:nth-child(2)")
            check(page.input_value("#memText") == "We live in Springfield." and page.inner_text("#memSave") == "Save changes",
                  "clicking a memory opens it for changes")
            page.fill("#memText", "We live in Springfield, IL.")
            page.click("#memSave")
            page.wait_for_function("document.querySelector('#memTable').innerText.includes('Springfield, IL.')")
            check(page.inner_text("#memSave") == "Add memory", "...and saves the change")
            page.fill("#memTable input[type=search]", "biscuit")
            check("only" not in page.inner_text("#memExportNote") and "1 shown" in page.inner_text("#memExportNote")
                  and "ids=" in (page.get_attribute("#memExportJson", "href") or ""), "export follows the filter")
            page.fill("#memTable input[type=search]", "")
            # a suggested memory card can be edited before saving
            page.evaluate("document.body.append(toolCard({name: 'save_memory', memory: {text: 'Our dog is a Labrador.', scope: 'household'}, from_web: true}, 'a0123456789abcdef'))")
            card = page.locator(".tool.memory.pending")
            check(card.locator("textarea").input_value() == "Our dog is a Labrador." and card.locator("button", has_text="Save memory").count() == 1
                  and "web pages" in card.inner_text(), "a suggested memory shows as an editable card with Save and Skip")
            page.evaluate("document.querySelector('.tool.memory.pending').remove()")
            page.evaluate("document.body.append(toolCard({name: 'save_memory', memory: {text: 'Plain card.', scope: 'household', about: null}}, 'b0123456789abcdef'))")
            page.evaluate("document.body.append(toolCard({name: 'save_memory', status: 'done', memory: {text: 'Saved card.', scope: 'person', about: 'Sam'}}))")
            check("null" not in page.inner_text(".tool.memory.pending") and "null" not in page.inner_text(".tool.memory.done"),
                  "memory cards never show the word null (a model that sends no name, a card with no error)")
            page.evaluate("document.querySelectorAll('.tool.memory').forEach(n => n.remove())")
            # Memory switch on a chat, and Remember… on your messages
            page.goto(f"http://127.0.0.1:{port}/#/chat/1")
            page.wait_for_selector(".msg.user")
            check(page.inner_text("#memBtn") == "Memory: on", "chats show the Memory switch, on by default")
            page.click("#memBtn")
            page.wait_for_function("document.querySelector('#memBtn').textContent === 'Memory: off'")
            page.click("#memBtn")
            page.wait_for_function("document.querySelector('#memBtn').textContent === 'Memory: on'")
            page.click(".msg.user button:has-text('Remember')")
            page.wait_for_selector("#memoriesView:not([hidden])")
            check(page.input_value("#memText") != "", "Remember… opens the Memories screen with the message filled in")

            # pickers list every choice, not just the one already in the box
            Demo.only_one = False
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.reload()
            page.wait_for_function("document.querySelectorAll('#modelList option').length > 1")
            first = page.eval_on_selector("#modelList option", "o => o.value")
            page.fill("#modelInp", first)
            page.dispatch_event("#modelInp", "change")
            page.focus("#input")
            current = page.input_value("#modelInp")
            page.focus("#modelInp")
            check(page.input_value("#modelInp") == "" and page.get_attribute("#modelInp", "placeholder") == current,
                  "clicking a picker empties it so every choice is listed (the current one shows faintly)")
            page.focus("#input")
            check(page.input_value("#modelInp") == current, "...and leaving without picking puts the choice back")
            others = page.eval_on_selector_all("#modelList option", "os => os.map(o => o.value)")
            check(len(others) > 1, f"the model list has every model ({len(others)})")
            other = next(m for m in others if m != current)
            page.focus("#modelInp")
            page.fill("#modelInp", other)
            page.dispatch_event("#modelInp", "change")
            page.focus("#input")
            check(page.input_value("#modelInp") == other, "...while picking another one keeps it")
            page.focus("#modelInp")
            page.keyboard.press("Escape")
            check(page.input_value("#modelInp") == other, "Escape puts the choice back too")
            Demo.only_one = True

            # A narrow chat list: its bottom links wrap instead of running into the chat
            page.evaluate("document.documentElement.style.setProperty('--side-w', '180px')")
            overflow = page.evaluate("""() => { const side = document.querySelector('aside').getBoundingClientRect();
                return [...document.querySelectorAll('.sidefoot a')].filter(a => !a.hidden && a.offsetParent)
                  .some(a => a.getBoundingClientRect().right > side.right + 1); }""")
            check(not overflow, "the chat list's bottom links stay inside a narrow chat list")
            page.evaluate("document.documentElement.style.removeProperty('--side-w')")

            # a chat's Export button opens the Export screen with only that chat picked
            chat_id = next(c["id"] for c in store.chats() if c.get("kind") != "support")
            page.goto(f"http://127.0.0.1:{port}/#/chat/{chat_id}")
            page.wait_for_selector("#exportBtn:not(.disabled)")
            page.click("#exportBtn")
            page.wait_for_selector("#exportView:not([hidden]) #exportTable table")
            page.wait_for_function("document.querySelectorAll('#exportTable tbody input:checked').length === 1")
            check(not page.is_hidden("#exForChat") and "Exporting" in page.inner_text("#exForChat")
                  and "ids=" + str(chat_id) in (page.get_attribute("#exDownload", "href") or ""),
                  "a chat's Export button opens the Export screen with that chat picked, choices in view")
            # Export: today by default, only what the chats show, private details check and removal
            from make_screenshots import add_private_chat
            pid = add_private_chat(store)
            page.goto(f"http://127.0.0.1:{port}/#/export/{pid}")
            page.wait_for_function("document.querySelectorAll('#exportTable tbody input:checked').length === 1")
            today = page.evaluate("(() => { const d = new Date(), p = n => String(n).padStart(2, '0'); "
                                  "return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; })()")
            check(page.input_value("#exFrom") == today + "T00:00" and page.is_checked("#exVisible") and page.is_checked("#exCheck")
                  and "visible=1" in page.get_attribute("#exDownload", "href"),
                  "the Export screen starts at today, with 'only what the chats show' and the check ticked")
            page.click("#exDownload")
            page.wait_for_selector("#exReviewBtns:not([hidden])", timeout=20000)
            found = page.locator("#exReviewList mark").all_inner_texts()
            check({"Mia Rivers", "allergic to penicillin", "555-201-3344", "4821"} <= set(found),
                  "Check and download lists what the pattern check and the model found, for review")
            page.locator("#exReviewList .finding").nth(found.index("4821")).locator("input").uncheck()
            check(page.inner_text("#exReviewGo") == f"Download with {len(found) - 1} removed", "unticking one keeps it in the file")
            with page.expect_download() as dl:
                page.click("#exReviewGo")
            body = Path(dl.value.path()).read_text("utf-8")
            check("allergic to penicillin" not in body and "Mia Rivers" not in body and "[removed]" in body and "4821" in body,
                  "the downloaded file has the ticked details removed and the unticked one kept")
            check(page.is_hidden("#exReview"), "...and the review closes")
            page.uncheck("#exCheck")
            check(page.inner_text("#exDownload") == "Download", "with the check unticked, Download downloads straight away")
            store.delete_chat(pid)
            check(page.inner_text("#brandVersion") == app.VERSION, "the sidebar shows the running version")
            # a question about the app in a chat: the note's button searches Help for it
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.wait_for_function("document.querySelector('#status').textContent.includes('models available')")
            if page.get_attribute("#webBtn", "aria-pressed") == "true":
                page.click("#webBtn")
            page.fill("#input", "Where do I click save in the app?")
            page.keyboard.press("Enter")
            page.wait_for_selector(".note button", timeout=15000)
            page.wait_for_selector(".msg.assistant .foot button:has-text('Search Help for this')", timeout=15000)
            check(True, "...and the button stays under the finished answer")
            page.click(".msg.assistant .foot button:has-text('Search Help for this')")
            page.wait_for_selector("#helpView:not([hidden]) #helpResults .helphit")
            check(page.input_value("#helpSearch") == "Where do I click save in the app?",
                  "'Search Help for this' opens Help with the question searched")
            # Help search: matching sections straight away, no AI; a click goes to the section
            page.fill("#helpSearch", "switch to LM Studio")
            first = page.inner_text("#helpResults .helphit >> nth=0")
            check("Backends" in first or "LM Studio" in first, "Help search finds how to switch to LM Studio")
            # a search result from before Start fresh: the folded messages open and show it
            fc = store.create_chat({"backend_id": store.backends()[0]["id"], "model": "qwen3.5:9b", "title": "Folded"})
            fc = fc["id"] if isinstance(fc, dict) else fc
            old_mid = store.add_message(fc, "user", "Where is the spare key kept?")
            store.add_message(fc, "assistant", "Under the blue pot.")
            store.start_fresh(fc)
            store.add_message(fc, "user", "Something newer")
            page.goto(f"http://127.0.0.1:{port}/#/chat/{fc}/m{old_mid}")
            page.wait_for_selector(f"#m{old_mid}", state="visible")
            check(page.evaluate("document.querySelector('details.earlier').open"),
                  "a search result from before Start fresh opens the earlier messages and shows it")
            # System prompt panel: Hearthvault's own instructions can be turned off for a chat
            page.goto(f"http://127.0.0.1:{port}/#/chat/{fc}")
            page.wait_for_selector("#chatView:not([hidden])")
            page.click("#sysBtn")
            check(page.is_checked("#sysAppPrompts") and page.is_hidden("#sysPlainNote"),
                  "the System prompt panel starts with Hearthvault's own instructions ticked")
            page.uncheck("#sysAppPrompts")
            check(page.is_visible("#sysPlainNote") and page.is_hidden("#sysGlobalRow"),
                  "...unticking shows where the chat's prompt goes and hides the all-chats prompt")
            check(page.get_attribute("#sysModelPage", "href").startswith("https://ollama.com/library"),
                  "...and links to the model's own page, which says how it must be asked")
            page.select_option("#sysPlace", "message")
            page.fill("#sysText", "Translate into French:")
            page.click("#sysSave")
            page.wait_for_function("document.querySelector('#webBtn').disabled")
            check(page.is_disabled("#memBtn") and "exact" in page.inner_text("#sysBtn")
                  and store.chat(fc)["app_prompts"] == 0 and store.chat(fc)["prompt_place"] == "message",
                  "...and once saved, Web and Memory are off for that chat and the button says so")
            page.goto(f"http://127.0.0.1:{port}/#/chat/{fc}/m999999")
            page.wait_for_selector("#toast:not([hidden])")
            check("no longer in this chat" in page.inner_text("#toast"), "...and a deleted one says so")
            store.delete_chat(fc)
            page.goto(f"http://127.0.0.1:{port}/#/help")
            page.fill("#helpSearch", "same question different answer")
            hit = page.inner_text("#helpResults .helphit >> nth=0")
            check("Why the same question" in hit and hit.count("Why the same question") == 1,
                  "a result under a heading doesn't repeat the heading in its text")
            page.fill("#helpSearch", "pair the laptop with a code")
            check("Home hub" in page.inner_text("#helpResults"), "...and how to pair a device")
            page.click("#helpResults .helphit >> nth=0")
            page.wait_for_selector("#helpView .flash")
            check(True, "...and clicking a result shows that part of Help")
            # while a word is still being typed, it matches Help words that start with it
            page.fill("#helpSearch", "encr")
            enc = page.inner_text("#helpResults")
            first = page.inner_text("#helpResults .helphit >> nth=0")
            check("Home hub" in enc and "encrypted" in enc,
                  "Help search matches the word being typed: 'encr' finds the encrypted section")
            for typed in ("encrypted", "encrypted "):
                page.fill("#helpSearch", typed)
                check(page.inner_text("#helpResults .helphit >> nth=0") == first, f"...and {typed!r} keeps the same result")
            page.fill("#helpSearch", "pair the lap")
            check("Home hub" in page.inner_text("#helpResults"), "...also as the last word of a phrase")
            page.fill("#helpSearch", "memor")
            check("Memories" in page.inner_text("#helpResults .helphit >> nth=0"), "...'memor' finds Memories")
            for nothing in ("a", "the", "", "x "):
                page.fill("#helpSearch", nothing)
                check(page.is_hidden("#helpResults"), f"...{nothing!r} is nothing to search for yet: no results, no 'Nothing matches'")
            spaced = page.evaluate("""() => { const d = document.createElement('div');
                d.innerHTML = '<table><tr><td>--verify FOLDER</td><td>Check it</td></tr></table><ul><li>One</li><li>Two</li></ul>';
                return helpText(d).replace(/\\s+/g, ' ').trim(); }""")
            check(spaced == "--verify FOLDER Check it One Two",
                  "the text Help search reads keeps spaces between table cells and list items")
            page.fill("#helpSearch", "zzzz qqqq")
            check("Nothing in Help matches" in page.inner_text("#helpResults"), "...and says so when nothing matches")
            page.fill("#helpSearch", "")
            check(page.is_hidden("#helpResults"), "...and the results go away when the box is empty")
            # Settings → Models: the context that fits each model, and the context length setting
            page.goto(f"http://127.0.0.1:{port}/#/settings/models")
            page.wait_for_selector("#modelTable table")
            check("Reads at once" in page.inner_text("#modelTable") and page.input_value("#ctxInp") == "Automatic",
                  "Settings → Models shows how much each model reads at once, and the context length (Automatic)")
            page.fill("#ctxInp", "16k")
            page.click("#ctxForm button")
            page.wait_for_function("document.querySelector('#ctxInp').value === '16384'")
            check(store.settings()["ollama_context"] == "16384", "...'16k' is saved as 16384 tokens")
            page.fill("#ctxInp", "Automatic")
            page.click("#ctxForm button")
            page.wait_for_function("document.querySelector('#ctxInp').value === 'Automatic'")
            page.goto(f"http://127.0.0.1:{port}/#/chat/{chat_id}")
            page.wait_for_selector("#chatView:not([hidden])")
            check(page.is_visible("#deleteBtn") and "Ask Hearthvault" not in page.inner_text("#chatList"),
                  "there is no Ask Hearthvault chat any more, and chats have Delete")
            page.click('a[href="#/mission"]')
            page.wait_for_selector("#missionView:not([hidden]) table.compare")
            check(page.locator("table.compare tbody tr").count() >= 10, "Mission (sidebar) shows the vision and the comparison")
            # warnings about private details next to every export
            page.goto(f"http://127.0.0.1:{port}/#/export")
            page.wait_for_selector("#exportView:not([hidden])")
            check("Before you share an export" in page.inner_text("#exPrivacy"), "the Export screen warns about private details")
            page.goto(f"http://127.0.0.1:{port}/#/memories")
            page.wait_for_selector("#memTable table")
            check("private details" in page.inner_text("#memoriesView .warnnote"), "...so does Memories, next to its export")
            check("private details" in (page.get_attribute("#exportBtn", "title") or ""), "...and the chat's Export button")

            # Help
            page.goto(f"http://127.0.0.1:{port}/#/help/memories")
            page.wait_for_selector("#helpView:not([hidden])")
            check(page.is_visible("#help-memories") and "keep in mind" in page.inner_text("#help-memories"),
                  "Help opens at the topic asked for (memories: what makes a chat suggest one)")
            check(page.locator(".sidefoot a[href='#/help']").count() == 1, "the sidebar has a Help link")

            # Attachments: a picture and a document go with a message
            page.goto(f"http://127.0.0.1:{port}/#/new")
            page.wait_for_function("document.querySelector('#modelInp').value !== ''")
            page.fill("#modelInp", "qwen3.5:9b")
            page.dispatch_event("#modelInp", "change")
            page.focus("#input")
            page.wait_for_function("document.querySelector('#modelInfo').textContent.includes('reads pictures')")
            if page.get_attribute("#webBtn", "aria-pressed") == "true":     # (a new chat copies the last chat's Web setting)
                page.click("#webBtn")
            check("reads pictures" in page.text_content("#modelInfo"), "the model line says when a model reads pictures")
            label = page.evaluate("document.querySelector('#modelList option').label")
            check(label.startswith(page.evaluate("document.querySelector('#modelList option').value") + " · "),
                  "each model in the picker list starts with its name (some browsers show only the label)")
            png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c63f8cf"
                                "c0f01f0005000201a5d8b2c90000000049454e44ae426082")
            page.set_input_files("#fileInp", files=[
                {"name": "dot.png", "mimeType": "image/png", "buffer": png},
                {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"The boiler was serviced in March."}])
            page.wait_for_function("document.querySelectorAll('#attachRow .chip:not(.busy)').length === 2")
            chips = page.inner_text("#attachRow")
            check("dot.png" in chips and "notes.txt" in chips and "tokens" in chips, "attached files show as chips above the message box")
            check(page.locator("#attachRow .chip img").count() == 1, "...a picture with a small preview")
            page.fill("#input", "What do these say?")
            page.keyboard.press("Enter")
            page.wait_for_selector(".msg.assistant .foot", timeout=20000)
            page.wait_for_selector(".msg.user .atts img[src^='/api/attachments/']")
            check(page.is_hidden("#attachRow"), "the chips clear once the message is sent")
            check(page.locator(".msg.user .atts a.doc").count() == 1 and "notes.txt" in page.inner_text(".msg.user .atts"),
                  "the message shows its picture and document")
            natural = page.evaluate("document.querySelector('.msg.user .atts img').naturalWidth")
            check(natural == 1, "the picture loads from the app")
            sent = Demo.last_messages[-1]["content"]
            check(isinstance(sent, list) and "The boiler was serviced in March." in sent[0]["text"]
                  and sent[1]["image_url"]["url"].startswith("data:image/png"), "the model gets the document's text and the picture")
            shot_disabled = page.is_disabled("#shotBtn")
            check(not shot_disabled, "the Screenshot button works on this PC (127.0.0.1 is a secure page)")
            page.evaluate("""() => { const dt = new DataTransfer();
                dt.items.add(new File(['pasted words'], 'clip.txt', {type: 'text/plain'}));
                const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
                document.querySelector('#input').dispatchEvent(ev); }""")
            page.wait_for_function("document.querySelectorAll('#attachRow .chip:not(.busy)').length === 1")
            check("clip.txt" in page.inner_text("#attachRow"), "pasting a file attaches it")
            page.click("#attachRow .chip button")
            check(page.is_hidden("#attachRow"), "...and ✕ removes it again")
            scan_pdf = (Path(__file__).resolve().parent / "data" / "scan-clinic.pdf").read_bytes()
            page.set_input_files("#fileInp", files=[{"name": "Clinic visit.pdf", "mimeType": "application/pdf",
                                                    "buffer": scan_pdf}])
            page.wait_for_function("document.querySelectorAll('#attachRow .chip:not(.busy)').length === 3")
            chips = page.inner_text("#attachRow")
            check("scan · 2 pages, read as pictures" in chips and "Clinic visit - page 1.jpg" in chips
                  and page.locator("#attachRow .chip img").count() == 2,
                  "a scanned PDF is attached with its pages as pictures, each with a preview")
            check("is a scan" in page.inner_text("#toast"), "...and a message says what happened")
            for _ in range(3):
                page.click("#attachRow .chip button")
            check(page.is_hidden("#attachRow"), "...and the chips can be removed")

            # Settings export and import
            page.goto(f"http://127.0.0.1:{port}/#/settings/data")
            exp = page.evaluate("fetch('/api/settings/export').then(r => r.text())")
            exp = exp.replace('"global_system_prompt": ""', '"global_system_prompt": "Imported prompt"')
            page.set_input_files("#importFile", files=[{"name": "settings.json", "mimeType": "application/json",
                                                        "buffer": exp.encode()}])
            page.wait_for_function("document.querySelector('#toast').textContent.includes('Imported')")
            check("Imported" in page.inner_text("#toast"), "Import settings reads the chosen file and says what it did")
            page.goto(f"http://127.0.0.1:{port}/#/settings/globalprompt")
            page.wait_for_timeout(300)
            with store.connect() as db:
                gp = db.execute("SELECT value FROM settings WHERE key='global_system_prompt'").fetchone()[0]
            check(gp == "Imported prompt", "...and the settings are saved")
            app.ALLOW_PRIVATE_PAGES = False
            b.close()
    finally:
        fake.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    check(not errors, "no script errors in the page" + (": " + "; ".join(errors) if errors else ""))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
