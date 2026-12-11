"""End-to-end check of the built site in headless Chrome (not collected by pytest).

    cd web && pnpm build && cd ..
    uv run --with playwright python tests/e2e_web.py web/dist <screenshot-dir>
    uv run --with playwright python tests/e2e_web.py https://lgoyal6.github.io/valley/ <dir>

Asserts that the in-tab Relate graph reproduces the Python results: Cogent strands 695
networks, and the TypeScript ASPA port stops exactly 5,778 of 6,282 leaked prefixes.
"""

import functools
import http.server
import sys
import threading
import time

from playwright.sync_api import sync_playwright

PORT = 8732


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".wasm": "application/wasm",
        ".js": "text/javascript",
    }

    def log_message(self, *args):
        pass


def text(pg, sel: str) -> str:
    return pg.inner_text(sel).replace("\n", " | ")


def click_and_wait(pg, sel: str, seconds: float = 1.5) -> None:
    pg.click(sel)
    time.sleep(seconds)


def main(root: str, shots: str) -> None:
    url = root if root.startswith("http") else None
    handler = functools.partial(Handler, directory=root)
    srv = None if url else http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    if srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: errors.append(str(e)))

        t = time.time()
        pg.goto(url or f"http://127.0.0.1:{PORT}/index.html")
        try:
            pg.wait_for_function("document.body.classList.contains('ready')", timeout=60000)
        except Exception as e:
            raise SystemExit(f"never ready: {text(pg, '#status')} {errors[:8]}") from e
        print(f"transit graph ready in {time.time() - t:.1f}s")
        pg.wait_for_function("document.querySelector('#pct').textContent.includes('%')")

        assert pg.inner_text("#stuck-n") == "695", text(pg, "#stuck-n")
        print("carrier:", text(pg, "#carrier-name"), text(pg, "#stuck-n"), text(pg, "#stuck-delta"))
        assert pg.inner_text("#stopped") == "5,778", "browser ASPA port disagrees with Python"
        print("leak:", text(pg, "#stopped"), text(pg, "#pct"))
        pg.screenshot(path=f"{shots}/1-top.png")
        pg.locator("#carrier").screenshot(path=f"{shots}/2-carrier.png")

        pg.check("#levers input[value='33154']")
        time.sleep(0.5)
        assert pg.inner_text("#stopped") == "6,282"
        pg.uncheck("#levers input[value='33154']")
        pg.locator("#leak").screenshot(path=f"{shots}/3-leak.png")

        pg.fill("#isp", "AS558")
        time.sleep(1.5)
        click_and_wait(pg, "#results [data-pick]")
        assert "One network can cut AS558 off" in pg.inner_text("#explain")
        pg.locator("section.panel").nth(1).screenshot(path=f"{shots}/4-search.png")

        pg.wait_for_function(
            "document.querySelector('#status').textContent.includes('full graph')", timeout=180000
        )
        print("status:", text(pg, "#status"))
        for i in range(4):
            click_and_wait(pg, f"[data-sample='{i}']", 2)
            assert "rows" in pg.inner_text("#q-out"), text(pg, "#q-out")
            print(f"sample {i}:", text(pg, "#q-out")[:120])
        pg.locator("section.panel").nth(3).screenshot(path=f"{shots}/5-console.png")

        pg.check("#year")
        time.sleep(1.5)
        assert pg.inner_text("#stuck-n") == "781", text(pg, "#stuck-n")
        assert not errors, errors
        print("ok")
        browser.close()
    if srv:
        srv.shutdown()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
