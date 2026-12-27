"""客户演示的域名、反代和只读约束。使用合成账号和内存数据库。"""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from viot.app import create_app
from viot.db import put_setting
from viot.gateway import Gateway

HOST = "demo.example.com"


@pytest.mark.parametrize(
    "host", ["", "*.example.com", "https://demo.example.com", "demo.example.com:444", "a/b"]
)
def test_hosted_demo_rejects_invalid_domain(host):
    with pytest.raises(ValueError, match="VIOT_DEMO_HOST"):
        create_app(":memory:", demo=True, demo_host=host)


def test_customer_demo_only_allows_viewing_over_https():
    async def check():
        app = create_app(":memory:", 0, demo=True, demo_host=HOST)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=f"https://{HOST}") as client,
        ):
            for role in ("admin", "dispatcher", "viewer"):
                uid = app.state.auth.add("guest" if role == "viewer" else role, role, "unused", role, None)
                put_setting(app.state.hub.db, f"demo_user_{role}", uid)
            info = (await client.get("/api/session")).json()
            assert info["viewer_only"] and info["demo_guest"] == {"name": "guest", "password": "123456"}
            assert (await client.get("https://other.example.com/api/session")).status_code == 400
            assert (await client.get(f"http://{HOST}/api/session")).status_code == 400
            assert (await client.get("/api/overview")).status_code == 401
            enter, body = "/api/demo/enter", {"role": "viewer", **info["demo_guest"]}
            for invalid in ({"role": "viewer"}, body | {"password": "wrong"}, body | {"name": "admin"}):
                assert (await client.post(enter, json=invalid)).status_code == 401
            assert (await client.get("/api/overview")).status_code == 401
            for role in ("admin", "dispatcher"):
                assert (await client.post(enter, json=body | {"role": role})).status_code == 403
            for origin in ("https://other.example.com", f"http://{HOST}"):
                assert (await client.post(enter, json=body, headers={"origin": origin})).status_code == 403
            response = await client.post(enter, json=body, headers={"origin": f"https://{HOST}"})
            assert response.json()["role"] == "viewer" and response.json()["name"] == "guest"
            assert "secure" in response.headers["set-cookie"].lower()
            assert (await client.get("/api/overview")).status_code == 200
            assert (await client.get("/api/users")).status_code == 403
            for path in ["login", "setup", "demo", "hooks", "demo/inbox", "broadcast", "alarms/handle"]:
                assert (await client.post(f"/api/{path}", json={})).status_code == 403
            assert (await client.put("/api/vehicles/1", json={})).status_code == 403
            assert (await client.post("http://127.0.0.1:8608/api/demo/inbox", json={})).status_code == 200
            assert (await client.post("/api/logout")).status_code == 200
            with app.state.hub.db as db:
                db.execute("UPDATE users SET active=0 WHERE name='guest'")
            assert (await client.post(enter, json=body)).status_code == 403
            assert (await client.get("/api/overview")).status_code == 401

    with patch.object(Gateway, "start", new=AsyncMock(return_value=0)):
        asyncio.run(check())
