"""Public KRYVEX promotional landing page at /promo."""

from __future__ import annotations

REQUIRED_SNIPPETS = (
    "KRYVEX",
    "Play on Telegram",
    "https://t.me/KRYVEX147",
    "https://youtube.com/@kryvexbot",
    "https://x.com/KRYVEXBOTBOT",
    "https://www.tiktok.com/@kryvexbot",
    "1 point",
    "1,000",
    "3 seconds",
    "8 hours",
    "100 points per hour",
    "Daily check-in",
    "2,000 points",
    "Boss",
    "10,000",
    "in-app points, not cryptocurrency",
    "no guaranteed cash value",
    "og.png",
)


def _assert_promo_html(response) -> str:
    assert response.status_code == 200, response.text
    assert "text/html" in response.headers.get("content-type", "")
    body = response.text
    missing = [snippet for snippet in REQUIRED_SNIPPETS if snippet not in body]
    assert not missing, f"promo HTML missing: {missing}"
    # Honesty checks: reject invented hype, not honest denials
    # such as "no token listing".
    lowered = body.lower()
    for banned in (
        "guaranteed cash payout",
        "airdrop is live",
        "listed on binance",
        "points are cryptocurrency",
    ):
        assert banned not in lowered, banned
    return body


def test_promo_page_and_assets_do_not_break_app(client) -> None:
    direct = client.get("/promo", follow_redirects=False)
    assert direct.status_code == 200, direct.text
    promo = _assert_promo_html(direct)
    promo_slash = _assert_promo_html(client.get("/promo/", follow_redirects=False))
    assert "Play on Telegram" in promo
    assert "Play on Telegram" in promo_slash

    css = client.get("/promo/styles.css")
    assert css.status_code == 200, css.text
    assert "text/css" in css.headers.get("content-type", "")
    assert "--gold:" in css.text
    assert "overflow-x: hidden" in css.text

    og = client.get("/promo/og.png")
    assert og.status_code == 200, og.text
    assert og.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "image/png" in og.headers.get("content-type", "")

    home = client.get("/")
    assert home.status_code == 200, home.text
    assert "KRYVEX" in home.text
    assert 'id="app"' in home.text

    admin = client.get("/admin/")
    assert admin.status_code == 200, admin.text
    assert "KRYVEX" in admin.text

    health = client.get("/api/v1/health")
    assert health.status_code == 200, health.text
    body = health.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
