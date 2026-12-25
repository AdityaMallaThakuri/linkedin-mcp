"""Regression tests for problems seen on real websites, rebuilt with made-up pages."""
import trafilatura

import web
from local_site import Site, article, page
from test_browser import APP, WRITE, needs_browser, script
from test_map_site import XML, home, urlset
from test_map_site import run as map_site
from test_read_page import fresh, run, site  # noqa: F401 - shared fixtures


# ---- A: the extractor drops whole sections

MENU = '<header><a href="/">Home</a></header><nav><a href="/m1">Menu item one</a></nav>'
FOOT = '<footer><p>Footer small print for Example Corp.</p></footer>'
INTRO = "<p>Example Corp was started by two made-up bakers who liked slow mornings and good flour.</p>"
SECTIONS = "".join(
    f"<div><h2>Section {i}</h2><div>Jane Sample {i} looks after the made-up work of team number {i} "
    "at Example Corp, every weekday.</div></div>" for i in range(8))


def only_the_intro(*args, **kwargs):
    return "Example Corp was started by two made-up bakers who liked slow mornings and good flour."


def test_a_fuller_extraction_is_used_when_much_is_dropped(site, monkeypatch):
    monkeypatch.setattr(trafilatura, "extract", only_the_intro)
    cookie = '<div class="cookie-banner"><p>We use made-up cookies.</p></div>'
    site.add("/about", page(f"{MENU}<main><header><h1>Our story</h1></header>{INTRO}{SECTIONS}</main>{cookie}{FOOT}"))
    res = run(site.url("/about"))
    for wanted in ("Our story", "slow mornings", "Jane Sample 0", "Jane Sample 7", "every weekday"):
        assert wanted in res["text"]
    for unwanted in ("Menu item", "Footer small print", "cookies"):
        assert unwanted not in res["text"]


def test_a_good_extraction_is_kept(site, monkeypatch):
    monkeypatch.setattr(trafilatura, "extract", lambda *a, **k: "The extractor's own text. " * 40)
    site.add("/x", page(article(100)))
    res = run(site.url("/x"))
    assert res["text"].startswith("The extractor's own text.") and res["warning"] is None


def test_links_inside_a_sentence_do_not_break_it(site, monkeypatch):
    monkeypatch.setattr(trafilatura, "extract", lambda *a, **k: None)
    site.add("/x", page('<main><p>We <a href="/b">bake bread</a> daily.</p></main>'))
    assert run(site.url("/x"))["text"] == "We bake bread daily."


def test_warning_when_text_may_still_be_missing(site):
    site.add("/thin", page(MENU + "<p>Hello.</p><nav>" + "<a href='/p'>Another menu entry</a>" * 100 + "</nav>"))
    res = run(site.url("/thin"))
    assert res["status"] == "ok" and "missing" in res["warning"]


# ---- C: third-party frames

def test_frames_are_listed_as_links(site):
    site.add("/x", page(f"<main>{article()}<iframe src='https://calendly.com/example/call'></iframe></main>"))
    links = run(site.url("/x"))["links"]
    assert {"url": "https://calendly.com/example/call", "text": "embedded frame: calendly.com"} in links


@needs_browser
def test_the_browser_skips_third_party_frames(site, monkeypatch):
    monkeypatch.setattr(web, "BROWSER_MAX_BYTES", 200 * 1024)
    other = Site()  # another site, standing in for a booking or video service
    web._test_allowed.add(("localhost", other.port))
    try:
        other.add("/widget", page("<script src='/big.js'></script>"))
        other.add("/big.js", "//" + "a" * (400 * 1024), headers={"Content-Type": "application/javascript"})
        widget = other.url("/widget", host="localhost")
        site.add("/own", page("<p>own frame</p>"))
        site.add("/app", page(APP))
        script(site, WRITE + f"""
            for (const src of ['{widget}', '/own']) {{
                const f = document.createElement('iframe'); f.src = src; document.body.appendChild(f);
            }}""")
        res = run(site.url("/app"))
        assert res["status"] == "ok", res
        assert other.log == [] and "/own" in site.paths()
        assert widget in [link["url"] for link in res["links"]]
    finally:
        other.close()


# ---- D: "not found" served as success

def test_a_200_page_that_says_not_found_is_not_found(site):
    nav = '<a href="/">Return to Home</a>'
    for path, body, title in (
        ("/h1", f"<h1>404</h1><p>Oops! Page not found</p>{nav}", "Example Corp"),
        ("/title", f"<p>Sorry about that.</p>{nav}", "Page not found | Example Corp"),
        ("/words", f"<h1>This page could not be found.</h1>{nav}", "Example Corp"),
    ):
        site.add(path, page(body, title=title))
        assert run(site.url(path))["status"] == "not_found", path


def test_articles_about_404_are_not_flagged(site):
    site.add("/long", page("<h1>404</h1>" + article(300), title="Page not found"))
    site.add("/how", page("<h1>How to fix a 404 error</h1><p>Short note.</p>", title="How to fix a 404 error"))
    site.add("/room", page("<h1>Room 404</h1><p>Our 404 club meets here.</p>", title="Room 404"))
    for path in ("/long", "/how", "/room"):
        assert run(site.url(path))["status"] == "ok", path


# ---- E: bulk pages and menus crowd out what matters

def test_one_type_cannot_fill_the_list_and_totals_are_given(site):
    home(site, [("/team", "Team")])
    site.add("/sitemap.xml", urlset(*[site.url(f"/blog/post-{i}") for i in range(40)],
                                    *[site.url(f"/item-{i}") for i in range(25)]), headers=XML)
    res = map_site(site.url("/"))
    listed = [p["label"] for p in res["pages"]]
    # every type gets up to 10 places first; then the empty ones are filled
    assert len(listed) == 30 and listed.count("team") == 1
    assert min(listed.count("news"), listed.count("other")) >= 10
    assert res["found_by_label"] == {"team": 1, "news": 40, "other": 25}


def test_language_versions_are_grouped(site):
    home(site, [("/about", "About"), ("/fr/about", "A propos"), ("/de-de/about", "Uber uns"),
                ("/hindi", "Example News (Hindi)"), ("/urdu", "Example News (Urdu)"),
                ("/thai", "Example News (Thai)"), ("/it/support", "IT support")])
    res = map_site(site.url("/"))
    paths = {p["url"].removeprefix(site.url("")): p for p in res["pages"]}
    assert set(paths) == {"/about", "/hindi", "/it/support"}
    assert paths["/about"]["language_versions"] == [site.url("/de-de/about"), site.url("/fr/about")]
    assert len(paths["/hindi"]["language_versions"]) == 2
    assert res["found"] == 3


def test_content_links_come_before_menu_links(site):
    menu = "<nav>" + "".join(f'<a href="/menu-{i}">Menu {i}</a>' for i in range(40)) + "</nav>"
    main = '<main><a href="/story-1">A story</a><a href="https://example.com/s">Elsewhere</a></main>'
    site.add("/x", page(menu + "<div><a href='/loose'>Loose</a></div>" + main + article()))
    urls = [link["url"] for link in run(site.url("/x"))["links"]]
    assert urls[:3] == [site.url("/story-1"), "https://example.com/s", site.url("/loose")]
    assert len(urls) == 30


def test_map_description_says_labels_are_hints():
    assert "only hints" in web_tool_description("map_site")


def web_tool_description(name):
    import asyncio

    from fastmcp import Client

    import server

    async def go():
        async with Client(server.mcp) as c:
            return {t.name: t.description for t in await c.list_tools()}

    return asyncio.run(go())[name]


def test_empty_places_are_filled_with_top_level_pages_first(site):
    home(site, [("/team", "Team")])
    site.add("/sitemap.xml", urlset(*[site.url(f"/docs/guides/page-{i}") for i in range(20)],
                                    *[site.url(f"/item-{i}") for i in range(10)],
                                    site.url("/pricing"), site.url("/blog/one")), headers=XML)
    res = map_site(site.url("/"))
    paths = [p["url"].removeprefix(site.url("")) for p in res["pages"]]
    assert len(paths) == 30 and res["found"] == 33  # 32 pages for 30 places once /team is in
    for top in ("/pricing", *[f"/item-{i}" for i in range(10)], "/team", "/blog/one"):
        assert top in paths
    assert sum(p.startswith("/docs/") for p in paths) == 17  # only the deep ones are left out
