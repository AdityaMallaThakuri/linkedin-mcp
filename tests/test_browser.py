"""The browser half of read_page, against a local site."""
import asyncio
import sys

import pytest

import web
from local_site import Site, article, page
from test_read_page import fresh, run, site  # noqa: F401 - shared fixtures


def _browser_ready():
    async def go():
        try:
            await web._start_browser()
            return True
        except web.BrowserUnavailable:
            return False
        finally:
            await web.shutdown()

    return asyncio.run(go())


needs_browser = pytest.mark.skipif(not _browser_ready(), reason="Playwright and Chromium are not installed")

APP = '<div id="root"></div><script src="/app.js"></script>'
WRITE = ("document.getElementById('root').innerHTML = "
         "'<article><h1>Team</h1><p>' + 'Jane Example leads design at Example Corp. '.repeat(8) + '</p></article>';")


def script(site, code, path="/app.js"):
    site.add(path, code, headers={"Content-Type": "application/javascript"})


def test_without_playwright_normal_pages_work_and_js_pages_say_what_to_install(site, monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)  # as if not installed
    site.add("/normal", page(article()))
    site.add("/short", page("<p>A short page.</p><p>Nothing else.</p><p>But plenty of words here to read, "
                            "enough that no app is needed.</p><script>1</script>"))
    site.add("/app", page(APP))
    assert run(site.url("/normal"))["status"] == "ok"
    assert run(site.url("/short"))["status"] == "ok"
    res = run(site.url("/app"))
    assert res["status"] == "error"
    assert "uv sync --extra browser" in res["reason"] and "playwright install chromium" in res["reason"]


@needs_browser
def test_javascript_page_is_read_with_the_browser(site):
    site.add("/app", page(APP))
    script(site, WRITE)
    res = run(site.url("/app"))
    assert res["status"] == "ok", res
    assert res["fetched_with"] == "browser" and "Jane Example leads design" in res["text"]
    assert run(site.url("/app"))["fetched_with"] == "browser"  # remembered in the cache


@needs_browser
def test_browser_skips_images_fonts_video_and_never_posts(site):
    site.add("/app", page(APP + '<img src="/i.png"><video src="/v.mp4" autoplay></video>'
                          '<style>@font-face{font-family:f;src:url(/f.woff2)} body{font-family:f}</style>'))
    script(site, WRITE + "fetch('/send', {method: 'POST', body: 'x'}).catch(()=>{});")
    assert run(site.url("/app"))["status"] == "ok"
    assert set(site.paths()) == {"/robots.txt", "/app", "/app.js"}


@needs_browser
def test_page_scripts_cannot_reach_private_or_refused_addresses(site):
    other = Site()  # a local server the tests have NOT allowed
    try:
        other.add("/secret", "secret", headers={"Access-Control-Allow-Origin": "*"})
        script(site, WRITE + f"""
            fetch('{other.url("/secret")}').catch(()=>{{}});
            fetch('https://www.linkedin.com/in/jane-example').catch(()=>{{}});
            new WebSocket('ws://127.0.0.1:{other.port}/secret');
            new Image().src = '{other.url("/secret")}';
            var f = document.createElement('iframe'); f.src = '{other.url("/secret")}'; document.body.appendChild(f);
            navigator.sendBeacon('{other.url("/secret")}', 'x');
            window.open('{other.url("/secret")}');
        """)
        site.add("/app", page(APP))
        assert run(site.url("/app"))["status"] == "ok"
        assert other.log == []
    finally:
        other.close()


@needs_browser
@pytest.mark.parametrize("target,status", [("https://www.linkedin.com/in/x", "refused"),
                                           ("http://169.254.169.254/", "refused"), ("/gone", "not_found")])
def test_a_script_redirect_is_checked(site, target, status):
    site.add("/app", page(APP))
    script(site, f"location.href = '{target}';")
    assert run(site.url("/app"))["status"] == status


@needs_browser
def test_robots_applies_inside_the_browser(site):
    site.add("/robots.txt", "User-agent: *\nDisallow: /hidden\n")
    site.add("/app", page(APP))
    script(site, WRITE + "fetch('/hidden').catch(()=>{});")
    assert run(site.url("/app"))["status"] == "ok"
    assert "/hidden" not in site.paths()


@needs_browser
def test_browser_time_is_capped(site, monkeypatch):
    monkeypatch.setattr(web, "BROWSER_TIMEOUT", 2.0)
    site.add("/app", page(APP))
    script(site, "while (true) {}")
    assert run(site.url("/app"))["status"] == "timeout"


@needs_browser
def test_browser_size_is_capped(site, monkeypatch):
    monkeypatch.setattr(web, "BROWSER_MAX_BYTES", 100 * 1024)
    site.add("/app", page(APP))
    script(site, "//" + "a" * (200 * 1024))
    assert run(site.url("/app"))["status"] == "too_large"


@needs_browser
def test_browser_is_shared_and_closes_when_idle(site, monkeypatch):
    monkeypatch.setattr(web, "BROWSER_IDLE", 0.5)
    for path in ("/a", "/b"):
        site.add(path, page(APP))
    script(site, WRITE)

    async def go():
        await web.read_page(site.url("/a"))
        first = web._browser["browser"]
        await web.read_page(site.url("/b"))
        assert web._browser["browser"] is first
        await asyncio.sleep(1.5)
        assert web._browser["browser"] is None and not first.is_connected()

    asyncio.run(go())
