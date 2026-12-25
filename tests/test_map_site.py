"""map_site against a local site."""
import asyncio
import gzip
import sys

import pytest
from fastmcp import Client

import server
import web
from local_site import Site, article, page
from test_read_page import fresh, site  # noqa: F401 - shared fixtures

XML = {"Content-Type": "application/xml"}


def run(url, **args):
    async def go():
        try:
            async with Client(server.mcp) as c:
                return (await c.call_tool("map_site", {"url": url, **args})).data
        finally:
            await web.shutdown()

    return asyncio.run(go())


def urlset(*urls):
    return "<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>" + "".join(
        f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


def home(site, links):
    site.add("/", page(article() + "".join(f'<a href="{href}">{text}</a>' for href, text in links)))


def labels(result):
    return {p["url"].split(":", 2)[2].split("/", 1)[1]: p["label"] for p in result["pages"]}


def test_pages_from_home_links_and_sitemap_are_labelled(site):
    home(site, [("/our-team", "Meet us"), ("/x1", "About us"), ("/blog/a-made-up-post", "Read"),
                ("/portfolio", ""), ("/careers", "Jobs"), ("/contact", "Contact"), ("/", "Home"),
                ("/file.pdf", "PDF"), ("https://example.com/elsewhere", "Away"),
                ("https://www.linkedin.com/company/example-corp", "LinkedIn"), ("mailto:a@example.com", "Mail")])
    site.add("/sitemap.xml", urlset(site.url("/news/2026"), site.url("/our-team/"),
                                    "https://example.com/other"), headers=XML)
    res = run(site.url("/some/deep/page"))
    assert res["status"] == "ok", res
    assert labels(res) == {
        "our-team": "team", "x1": "about", "blog/a-made-up-post": "news", "portfolio": "deals",
        "careers": "careers", "contact": "other", "news/2026": "news",
    }
    assert res["found"] == 7 and res["url"] == site.url("/") and res["notes"] == []
    assert "/some/deep/page" not in site.paths()  # only the home page and sitemap are fetched
    assert "/our-team" not in site.paths()


@pytest.mark.parametrize("path,text,label", [
    ("/join-our-team", "", "careers"), ("/team/jane-example", "", "team"), ("/news/our-team-grows", "", "news"),
    ("/case-studies", "", "deals"), ("/about-us.html", "", "about"), ("/press-releases", "", "news"),
    ("/p/1", "Our People", "team"), ("/p/2", "Recent transactions", "deals"), ("/pricing", "Pricing", "other"),
    ("/teamwork-tips", "", "other"),
])
def test_labels(path, text, label):
    assert web.label_page("https://example.com" + path, text) == label


def test_a_capped_list_and_a_long_blog_does_not_crowd_out_the_team(site):
    home(site, [("/team", "Team"), ("/about", "About")])
    site.add("/sitemap.xml", urlset(*[site.url(f"/blog/post-{i}") for i in range(80)],
                                    site.url("/careers"), site.url("/deals")), headers=XML)
    res = run(site.url("/"))
    assert len(res["pages"]) == 30 and res["found"] == 84  # the blog only takes what is left over
    assert {"team", "about", "deals", "careers", "news"} == {p["label"] for p in res["pages"]}


def test_sitemap_index_robots_listing_and_gzip(site):
    home(site, [])
    site.add("/robots.txt", f"User-agent: *\nDisallow: /secret\nSitemap: {site.url('/index.xml')}\n")
    site.add("/index.xml", "<sitemapindex><sitemap><loc>" + site.url("/s1.xml.gz") + "</loc></sitemap>"
             "<sitemap><loc>https://example.com/s2.xml</loc></sitemap></sitemapindex>", headers=XML)
    site.add("/s1.xml.gz", gzip.compress(urlset(site.url("/team"), site.url("/secret/plan")).encode()),
             headers={"Content-Type": "application/gzip"})
    res = run(site.url("/"))
    assert labels(res) == {"team": "team"}  # disallowed pages are not offered


@pytest.mark.parametrize("sitemap", [
    "not xml at all",
    '<!DOCTYPE x [<!ENTITY a "aaaa">]><urlset><url><loc>&a;</loc></url></urlset>',
])
def test_a_bad_sitemap_is_ignored(site, sitemap):
    home(site, [("/about", "About")])
    site.add("/sitemap.xml", sitemap, headers=XML)
    res = run(site.url("/"))
    assert res["status"] == "ok" and labels(res) == {"about": "about"}


def test_a_gzip_bomb_sitemap_is_ignored():
    assert web.parse_sitemap(gzip.compress(b"a" * (50 * 1024 * 1024))) == ([], [])


@pytest.mark.parametrize("url", ["https://www.linkedin.com/company/x", "http://localhost/", "http://10.0.0.1/"])
def test_refused(url):
    assert run(url)["status"] == "refused"


def test_home_page_failures_are_reported(site):
    site.add("/", "no", status=403)
    assert run(site.url("/"))["status"] == "blocked"
    site.add("/", "no", status=404)
    assert run(site.url("/"))["status"] == "not_found"


def test_cached_until_refreshed(site):
    home(site, [("/about", "About")])
    assert run(site.url("/"))["cached"] is False
    home(site, [("/team", "Team")])
    assert labels(run(site.url("/other"))) == {"about": "about"}  # same site, same map
    assert labels(run(site.url("/"), refresh=True)) == {"team": "team"}


def test_without_the_browser_the_sitemap_still_works(site, monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    site.add("/", page('<div id="root"></div><script src="/app.js"></script>'))
    res = run(site.url("/"))
    assert res["status"] == "error" and "playwright install chromium" in res["reason"]
    site.add("/sitemap.xml", urlset(site.url("/team")), headers=XML)
    res = run(site.url("/"))
    assert res["status"] == "ok" and labels(res) == {"team": "team"}
    assert "playwright install chromium" in res["notes"][0]
    assert res["cached"] is False and run(site.url("/"))["cached"] is False
