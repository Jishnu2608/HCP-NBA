"""How the built frontend is delivered (Playwright finding B1: blank screen on slow first load).

The entry script is compressed and cached for good (its file name carries a content hash);
index.html is compressed and always revalidated; API responses are never compressed (compression
side channels) and stay no-store.
"""

import gzip

from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.testclient import TestClient

from app.core import http_security

BIG = "x" * 5000


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/assets/app-abc123.js")
    def asset():
        return PlainTextResponse(BIG, media_type="text/javascript")

    @app.get("/assets/missing.js")
    def missing():
        return PlainTextResponse("nope", status_code=404)

    @app.get("/")
    def index():
        return PlainTextResponse(BIG, media_type="text/html")

    @app.get("/api/data")
    def data():
        return JSONResponse({"value": BIG})

    http_security.install(app, http_security.Path("does-not-exist.html"))
    return app


def test_built_files_are_compressed_and_cached_for_good():
    client = TestClient(_app())
    r = client.get("/assets/app-abc123.js", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert int(r.headers["content-length"]) < len(BIG) // 5
    assert r.headers["cache-control"] == http_security.IMMUTABLE
    assert r.text == BIG  # the client decompresses to the exact file


def test_the_page_is_compressed_and_always_revalidated():
    r = TestClient(_app()).get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == "no-cache"


def test_api_responses_are_never_compressed_or_cached():
    r = TestClient(_app()).get("/api/data", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in r.headers
    assert r.headers["cache-control"] == "no-store"


def test_a_missing_asset_is_not_cached_as_immutable():
    r = TestClient(_app()).get("/assets/missing.js")
    assert r.status_code == 404
    assert r.headers.get("cache-control") != http_security.IMMUTABLE


def test_clients_without_gzip_get_the_plain_file():
    r = TestClient(_app()).get("/assets/app-abc123.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in r.headers and r.text == BIG


def test_security_headers_survive_compression():
    r = TestClient(_app()).get("/assets/app-abc123.js", headers={"Accept-Encoding": "gzip"})
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert gzip.compress(BIG.encode())  # sanity: gzip available
