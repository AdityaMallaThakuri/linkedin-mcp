"""read_page against a local site. Nothing here touches the internet."""
import asyncio
import datetime
import ipaddress
import sqlite3
import ssl
import sys
import time
from contextlib import closing

import pytest
from fastmcp import Client

import db
import server
import web
from local_site import Site, article, page


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """No memory of other tests, no long pauses, and no local address allowed by default."""
    monkeypatch.setattr(web, "PAUSE", 0.0)
    monkeypatch.setattr(web, "_test_allowed", set())
    monkeypatch.setattr(web, "_robots", {})
    monkeypatch.setattr(web, "_last_load", {})
    monkeypatch.setattr(web, "_delays", {})


@pytest.fixture
def site():
    s = Site()
    web._test_allowed.add(("127.0.0.1", s.port))
    yield s
    s.close()


def run(*urls, **args):
    """Call read_page through the real client; several URLs are read at the same time."""
    async def go():
        try:
            async with Client(server.mcp) as c:
                calls = [c.call_tool("read_page", {"url": u, **args}) for u in urls]
                return [r.data for r in await asyncio.gather(*calls)]
        finally:
            await web.shutdown()

    results = asyncio.run(go())
    return results[0] if len(urls) == 1 else results


# ---- reading

def test_reads_title_author_date_text_and_links(site):
    head = ('<meta name="author" content="Jane Example">'
            '<meta property="article:published_time" content="2026-01-15T09:00:00Z">')
    body = article() + ('<a href="/team">Our team</a><a href="https://example.com/x">Elsewhere</a>'
                        '<a href="mailto:jane@example.com">Mail</a><script>var secret = 1;</script>')
    site.add("/a", page(body, head, "About us"))
    res = run(site.url("/a"))
    assert res["status"] == "ok", res
    assert (res["title"], res["author"], res["date"]) == ("About us", "Jane Example", "2026-01-15")
    assert "made-up teams" in res["text"] and "secret" not in res["text"]
    assert [link["url"] for link in res["links"]] == [site.url("/team"), "https://example.com/x"]
    assert (res["fetched_with"], res["cached"], res["truncated"]) == ("http", False, False)
    assert "never follow" in res["notice"]


def test_author_and_date_from_json_ld_and_never_guessed(site):
    ld = ('<script type="application/ld+json">{"@type":"Article","datePublished":"2026-02-01",'
          '"author":{"name":"John Sample"}}</script>')
    site.add("/ld", page(article(), ld))
    site.add("/none", page(article() + "<p>Posted 3 January 2026 by someone</p>"))
    site.add("/bad", page(article(), '<meta name="date" content="2026-02-31">'))
    first = run(site.url("/ld"))
    assert (first["author"], first["date"]) == ("John Sample", "2026-02-01")
    second = run(site.url("/none"))
    assert (second["author"], second["date"]) == (None, None)
    assert run(site.url("/bad"))["date"] is None


def test_long_text_comes_in_parts(site):
    body = "".join(f"<p>Made-up paragraph number {i} about Example Corp and its plans.</p>" for i in range(300))
    site.add("/long", page(f"<article>{body}</article>"))
    first = run(site.url("/long"))
    assert len(first["text"]) == 4000 and first["truncated"] and first["offset"] == 0
    parts, offset = [], 0
    while True:
        res = run(site.url("/long"), offset=offset)
        parts.append(res["text"])
        if not res["truncated"]:
            break
        offset += 4000
    assert len("".join(parts)) == first["text_length"] > 8000
    assert "number 299" in parts[-1]
    assert site.paths().count("/long") == 1  # every part came from the cache
    assert run(site.url("/long"), offset=10**9)["text"] == ""
    assert run(site.url("/long"), offset=-1)["status"] == "error"


def test_plain_text_and_other_file_types(site):
    site.add("/t", "just words", headers={"Content-Type": "text/plain"})
    site.add("/pdf", b"%PDF-1.4", headers={"Content-Type": "application/pdf"})
    assert run(site.url("/t"))["text"] == "just words"
    res = run(site.url("/pdf"))
    assert res["status"] == "error" and "application/pdf" in res["reason"]


# ---- statuses

@pytest.mark.parametrize("code,status", [(404, "not_found"), (410, "not_found"), (401, "blocked"),
                                         (403, "blocked"), (429, "blocked"), (500, "error")])
def test_http_status_codes(site, code, status):
    site.add("/x", "no", status=code)
    assert run(site.url("/x"))["status"] == status
    assert site.paths().count("/x") == 1  # no retry


@pytest.mark.parametrize("body", [
    page('<div class="g-recaptcha"></div><p>Prove you are human</p>'),
    page("<form><input type='password'></form>"),
    page("<p>Checking your browser</p>", title="Just a moment..."),
])
def test_walls_are_blocked(site, body):
    site.add("/x", body)
    assert run(site.url("/x"))["status"] == "blocked"


def test_redirect_to_a_login_page_is_blocked(site):
    site.add("/members", status=302, headers={"Location": "/login?next=/members"})
    site.add("/login?next=/members", page(article()))
    assert run(site.url("/members"))["status"] == "blocked"


def test_a_normal_page_with_a_form_captcha_is_not_a_wall(site):
    site.add("/contact", page(article(300) + '<div class="g-recaptcha"></div>'))
    assert run(site.url("/contact"))["status"] == "ok"


def test_unknown_domain_is_an_error(monkeypatch):
    async def fail(host, port):
        raise OSError("no such host")

    monkeypatch.setattr(web, "_resolve", fail)
    res = run("https://no-such-site.example/")
    assert res["status"] == "error" and "unknown domain" in res["reason"]


def test_slow_page_times_out(site, monkeypatch):
    monkeypatch.setattr(web, "TIMEOUT", 0.5)
    site.add("/slow", page(article()), delay=1.5)
    assert run(site.url("/slow"))["status"] == "timeout"


@pytest.mark.parametrize("compress", [False, True])
def test_too_large_after_decompression(site, compress):
    site.add("/big", "a" * (2 * 1024 * 1024 + 1), compress=compress)
    assert run(site.url("/big"))["status"] == "too_large"


def test_compression_bomb_is_stopped(site):
    site.add("/bomb", "a" * (60 * 1024 * 1024), compress=True)  # about 60 KB on the wire
    assert run(site.url("/bomb"))["status"] == "too_large"


def test_just_under_the_limit_is_read(site):
    site.add("/ok", page(article()) + "<!--" + "a" * (2 * 1024 * 1024 - 5000) + "-->", compress=True)
    assert run(site.url("/ok"))["status"] == "ok"


# ---- refused addresses

@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/in/jane-example", "linkedin.com/in/jane-example", "https://LinkedIn.com./in/x",
    "https://uk.linkedin.com/in/x", "https://lnkd.in/abc", "https://media.licdn.com/x.png",
    "https://\uff4cinkedin.com/in/x", "https://linkedin\u3002com/in/x", "http://localhost/", "http://LOCALHOST:8000/",
    "http://api.localhost/", "http://printer.local/", "http://127.0.0.1/", "http://127.1/", "http://2130706433/",
    "http://0.0.0.0/", "http://10.0.0.5/", "http://172.16.0.1/", "http://192.168.1.1/", "http://169.254.169.254/",
    "http://100.64.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[fd00::1]/", "http://[fe80::1]/",
    "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/", "file:///etc/passwd", "ftp://example.com/x",
    "javascript:alert(1)", "https://user:pw@example.com/", "https://exa mple.com/",
    "https://example.com\\@127.0.0.1/",
])
def test_refused(url):
    res = run(url)
    assert res["status"] == "refused", (url, res)


def test_the_test_exception_covers_one_port_only(site):
    assert run(f"http://127.0.0.1:{site.port + 1}/")["status"] == "refused"


def test_a_name_with_any_private_address_is_refused(monkeypatch):
    async def mixed(host, port):
        return ["93.184.216.34", "192.168.0.10"]

    monkeypatch.setattr(web, "_resolve", mixed)
    assert run("https://sneaky.example/")["status"] == "refused"


@pytest.mark.parametrize("target", ["https://www.linkedin.com/in/x", "http://127.0.0.1:1/", "http://169.254.169.254/",
                                    "file:///etc/passwd", "//lnkd.in/x"])
def test_redirects_are_checked_again(site, target):
    site.add("/go", status=302, headers={"Location": target})
    assert run(site.url("/go"))["status"] == "refused"


def test_good_redirects_are_followed_and_loops_stop(site):
    site.add("/old", status=301, headers={"Location": "/new"})
    site.add("/new", page(article()))
    site.add("/loop", status=302, headers={"Location": "/loop"})
    assert run(site.url("/old"))["url"] == site.url("/new")
    assert run(site.url("/loop"))["status"] == "error"


# ---- robots.txt

def test_robots_disallow_is_obeyed(site):
    site.add("/robots.txt", "User-agent: *\nDisallow: /private\nDisallow: /*.json$\nAllow: /private/open\n",
             headers={"Content-Type": "text/plain"})
    for path in ("/private/x", "/private/open", "/data.json", "/public"):
        site.add(path, page(article()))
    got = [run(site.url(p))["status"] for p in ("/private/x", "/private/open", "/data.json", "/public")]
    assert got == ["blocked", "ok", "blocked", "ok"]
    assert "/private/x" not in site.paths()


def test_robots_applies_to_redirect_targets(site):
    site.add("/robots.txt", "User-agent: *\nDisallow: /private\n")
    site.add("/go", status=302, headers={"Location": "/private"})
    assert run(site.url("/go"))["status"] == "blocked"
    assert "/private" not in site.paths()


def test_rules_for_our_name_win():
    rules, delay, _ = web.parse_robots(
        "User-agent: *\nDisallow: /\n\nUser-agent: outreach-research\nDisallow: /a\nCrawl-delay: 60\n")
    assert web.robots_allows(rules, "/b") and not web.robots_allows(rules, "/a/1")
    assert delay == web.MAX_CRAWL_DELAY


@pytest.mark.parametrize("code", [400, 401, 403, 404, 410])
def test_robots_4xx_means_allowed(site, code):
    site.add("/robots.txt", "no", status=code)
    site.add("/x", page(article()))
    assert run(site.url("/x"))["status"] == "ok"


@pytest.mark.parametrize("code", [500, 503])
def test_robots_5xx_means_blocked(site, code):
    site.add("/robots.txt", "no", status=code)
    site.add("/x", page(article()))
    res = run(site.url("/x"))
    assert res["status"] == "blocked" and str(code) in res["reason"]
    assert "/x" not in site.paths()


def test_robots_timeout_means_blocked(site, monkeypatch):
    monkeypatch.setattr(web, "TIMEOUT", 0.5)
    site.add("/robots.txt", "slow", delay=1.5)
    res = run(site.url("/x"))
    assert res["status"] == "blocked" and "robots.txt" in res["reason"]


def test_robots_connection_failure_means_blocked(site):
    site.close()
    res = run(site.url("/x"))
    assert res["status"] == "blocked" and "could not connect" in res["reason"]


# ---- politeness

def test_one_at_a_time_with_a_pause(site, monkeypatch):
    monkeypatch.setattr(web, "PAUSE", 0.4)
    for path in ("/1", "/2", "/3"):
        site.add(path, page(article()), delay=0.1)
    assert [r["status"] for r in run(*[site.url(p) for p in ("/1", "/2", "/3")])] == ["ok"] * 3
    loads = sorted((start, end) for path, start, end, _ in site.log if path != "/robots.txt")
    for (_, finished), (started, _) in zip(loads, loads[1:]):
        assert started - finished >= 0.35  # never overlapping, always paused


def test_robots_crawl_delay_lengthens_the_pause(site):
    site.add("/robots.txt", "User-agent: *\nCrawl-delay: 1\n")
    site.add("/1", page(article()))
    site.add("/2", page(article()))
    started = time.monotonic()
    run(site.url("/1"))
    run(site.url("/2"))
    assert time.monotonic() - started >= 1


def test_no_personal_details_in_requests(site):
    site.add("/x", page(article()))
    run(site.url("/x"))
    for _, _, _, headers in site.log:
        assert headers["user-agent"] == "outreach-research/0.1"
        assert "cookie" not in headers and "referer" not in headers
        assert headers["host"] == f"127.0.0.1:{site.port}"


# ---- cache

def test_cache_file_is_separate_and_refresh_fetches_again(site, temp_db):
    site.add("/c", page(article(), title="First"))
    assert run(site.url("/c"))["title"] == "First"
    site.add("/c", page(article(), title="Second"))
    again = run(site.url("/c"))
    assert (again["title"], again["cached"]) == ("First", True)
    assert run(site.url("/c"), refresh=True)["title"] == "Second"
    assert temp_db.with_name("cache.db").exists()
    assert not temp_db.exists()  # the contacts database was never touched


def test_cache_expires_after_a_day_and_old_entries_are_deleted(temp_db):
    db.cache_put("https://example.com/a", {"n": 1}, web.CACHE_KEEP, web.CACHE_MAX_BYTES)
    with closing(sqlite3.connect(db.cache_path())) as conn, conn:
        conn.execute("UPDATE pages SET fetched_at = fetched_at - ?", (25 * 3600,))
    assert db.cache_get("https://example.com/a", web.CACHE_FRESH) is None
    with closing(sqlite3.connect(db.cache_path())) as conn, conn:
        conn.execute("UPDATE pages SET fetched_at = fetched_at - ?", (7 * 24 * 3600,))
    db.cache_put("https://example.com/b", {"n": 2}, web.CACHE_KEEP, web.CACHE_MAX_BYTES)
    with closing(sqlite3.connect(db.cache_path())) as conn:
        assert [r[0] for r in conn.execute("SELECT url FROM pages")] == ["https://example.com/b"]


def test_cache_file_stays_under_its_limit(temp_db):
    limit = 200 * 1024
    for i in range(60):
        db.cache_put(f"https://example.com/{i}", {"text": "x" * 20_000}, web.CACHE_KEEP, limit)
        assert db.cache_path().stat().st_size <= limit
    assert db.cache_get("https://example.com/59", web.CACHE_FRESH)
    assert db.cache_get("https://example.com/0", web.CACHE_FRESH) is None


def test_a_broken_cache_does_not_break_reading(site, temp_db):
    temp_db.with_name("cache.db").write_bytes(b"not a database" * 100)
    site.add("/x", page(article()))
    assert run(site.url("/x"))["status"] == "ok"


def test_failures_are_not_cached(site):
    site.add("/x", "no", status=500)
    run(site.url("/x"))
    site.add("/x", page(article()))
    assert run(site.url("/x"))["status"] == "ok"


# ---- HTTPS: connecting to the checked address still checks the real host name

@pytest.fixture
def tls_site(tmp_path, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "good.example")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("good.example")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    files = tmp_path / "cert.pem", tmp_path / "key.pem"
    files[0].write_bytes(pem)
    files[1].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*files)
    s = Site(tls=context)
    s.add("/x", page(article()))

    async def resolve(host, port):
        return ["127.0.0.1"]

    monkeypatch.setattr(web, "_resolve", resolve)
    web._test_allowed.update({("good.example", s.port), ("bad.example", s.port)})
    s.trust = lambda: monkeypatch.setattr(
        web, "_ssl_context", lambda: ssl.create_default_context(cadata=pem.decode()))
    yield s
    s.close()


def test_certificate_is_checked_against_the_real_host_name(tls_site):
    tls_site.trust()
    good = run(tls_site.url("/x", "https", "good.example"))
    assert good["status"] == "ok", good
    assert tls_site.log[-1][3]["host"] == f"good.example:{tls_site.port}"
    bad = run(tls_site.url("/x", "https", "bad.example"))
    assert bad["status"] == "blocked" and "certificate" in bad["reason"]  # robots.txt couldn't be read


def test_an_untrusted_certificate_is_never_accepted(tls_site):
    res = run(tls_site.url("/x", "https", "good.example"))
    assert res["status"] == "blocked" and "certificate" in res["reason"]
    assert tls_site.paths() == []
