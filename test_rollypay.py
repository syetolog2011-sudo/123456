"""Локальная проверка. Временная база, два HTTP-сервера на loopback, внешних платежей нет."""

import asyncio
import hmac
import json
import os
import tempfile
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot as b
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


async def run(folder):
    b.DB_DIR = folder
    b.DB_PATH = os.path.join(folder, "database.db")
    b.RP_KEY, b.RP_SECRET = uuid.uuid4().hex, uuid.uuid4().hex
    b.RP_METHODS = {"sbp", "crypto"}
    b.PLATEGA_SECRET = ""
    b.RP_TEST = False
    for v in b.PAY_METHODS_INFO.values():
        v["url"] = ""
    b.init_db()
    for u in (11, 12, b.OWNER_ID):
        b.ensure_user(u)
    b.check_channel_subscription = AsyncMock(return_value=True)
    b.alert = AsyncMock()
    b.send_present = AsyncMock()
    b.h1_create_client = AsyncMock(return_value=(True, "https://example.org/test", "client", "demo"))
    tg = AsyncMock()
    nonces = set()
    payments = {}

    async def api(req):
        assert req.headers["X-API-Key"] == b.RP_KEY and req.headers["X-Nonce"] not in nonces
        nonces.add(req.headers["X-Nonce"])
        if req.method == "POST":
            body = await req.json()
            if b.RP_TEST:
                assert body.get("test") is True
            else:
                assert "test" not in body and "X-Test-Mode" not in req.headers
            assert body["payment_currency"] == "RUB" and body["payment_method"] in b.RP_METHODS
            pid = "pay_" + str(uuid.uuid4())
            payments[pid] = {
                **body,
                "payment_id": pid,
                "status": "created",
                "pay_url": "https://example.org/pay/" + pid,
            }
        else:
            pid = req.match_info["pid"]
        return web.json_response(payments[pid])

    app = web.Application()
    app.router.add_post("/api/v1/payments", api)
    app.router.add_get("/api/v1/payments/{pid}", api)

    def bal(uid=11):
        return b.get_user(uid)["balance"]

    async def invoice(amount=149, kind=None, method="sbp", uid=11):
        msg = AsyncMock()
        msg.bot = tg
        msg.from_user.id = uid
        before = len(payments)
        if kind:
            token = b.make_quote(uid, kind, 0, "1m", amount)
            call = SimpleNamespace(
                bot=tg,
                answer=AsyncMock(),
                message=msg,
                from_user=msg.from_user,
                data="via:" + ("card" if kind == "present" else method) + ":" + token,
            )
            await b.direct_invoice(call)
            await b.direct_invoice(call)
        else:
            await b.create_sbp(msg, amount, method)
        assert len(payments) == before + 1
        data = payments[next(reversed(payments))]
        assert data["amount"] == f"{amount:.2f}" and data["payment_method"] == method
        assert (
            msg.answer.call_args.kwargs["reply_markup"].inline_keyboard[1][0].callback_data
            == "rp:" + data["order_id"]
        )
        return data

    async with TestServer(app) as upstream, TestClient(TestServer(b.rp_app())) as client:
        b.RP_ENDPOINT = str(upstream.make_url("/api/v1/payments"))
        assert (await client.get("/healthz")).status == 200

        async def hook(p, status="paid", event=None, bad=False, age=0, **override):
            payload = dict(
                order_id=p["order_id"],
                payment_id=p["payment_id"],
                amount=p["amount"],
                currency="RUB",
                status=status,
                event_type=event or "payment." + status,
                test=p.get("test", False),
            )
            payload.update(override)
            raw = json.dumps(payload).encode()
            ts = str(int(time.time()) - age)
            sig = hmac.new(b.RP_SECRET.encode(), ts.encode() + b"." + raw, "sha256").hexdigest()
            headers = {"X-Timestamp": ts, "X-Signature": ("0" * 64 if bad else sig)}
            async with client.post(b.RP_PATH, data=raw, headers=headers) as res:
                await res.read()
                return res.status

        assert [x.callback_data for x in b.payment_buttons()] == [
            "topup_method:sbp",
            "topup_method:crypto",
        ]
        assert any(
            x.callback_data == "topup_method:stars" for r in b.topup_methods_kb().inline_keyboard for x in r
        )
        assert b.topup_methods_kb().inline_keyboard[0][0].text == "💳 Банковская карта / СБП"
        assert [x.callback_data for x in b.payment_buttons("abc")] == ["via:sbp:abc", "via:crypto:abc"]
        assert b.payment_buttons("abc")[0].text == "💳 Банковская карта / СБП"
        a = await invoice(250)
        assert await hook(a, bad=True) == 403 and await hook(a, age=720) == 403
        for changes in (dict(currency="USD"), dict(test=True), dict(amount="251.00"), dict(payment_id="wrong")):
            assert await hook(a, **changes) == 400
        assert await b.rp_refresh(a["order_id"], 12) == "unknown"
        assert await hook(a, "processing", "payment.underpaid") == 200 and bal() == 0
        a["status"] = "paid"
        assert (await asyncio.gather(hook(a), hook(a), b.rp_refresh(a["order_id"], 11))) == [200, 200, "paid"]
        b.init_db()
        assert await hook(a) == 200 and bal() == 250 and bal(12) == 0
        assert b.one("select count(*) from operations where receipt like 'rolly:%'")[0] == 1
        await b.rp_notify(tg)
        assert await hook(a, "refunded", "refund_request.completed") == 200
        assert await hook(a, "refunded") == 200 and await hook(a) == 200 and bal() == 0
        print("OK: подпись, чужой счёт, сумма, валюта, недоплата, дубли, рестарт, возврат")
        a = await invoice(140, method="crypto")
        a["status"] = "paid"
        assert await b.rp_refresh(a["order_id"], 11) == "paid" and bal() == 140
        a = await invoice(kind="buy")
        assert await hook(a) == 200 and bal() == 140
        await b.rp_notify(tg)
        assert await hook(a) == 200
        await b.rp_notify(tg)
        assert b.h1_create_client.await_count == 1 and len(b.get_user_subscriptions(11)) == 1 and bal() == 140
        assert await hook(a, "chargeback") == 200 and bal() == 140
        assert b.one("SELECT needs_review FROM rp_invoices WHERE oid=?", (a["order_id"],))[0] == 1
        a = await invoice(kind="present")
        assert await hook(a) == 200
        await b.rp_notify(tg)
        assert b.send_present.await_count == 1 and bal() == 140
        a = await invoice(kind="buy")
        assert await hook(a, "expired") == 200 and await hook(a) == 200 and bal() == 289
        b.h1_create_client.return_value = (False, "bad", "u", "n")
        a = await invoice(kind="buy")
        assert await hook(a) == 200
        await b.rp_notify(tg)
        assert bal() == 438
        a = await invoice(kind="buy")
        assert await hook(a) == 200 and await hook(a, "refunded") == 200
        await b.rp_notify(tg)
        assert bal() == 438 and b.h1_create_client.await_count == 2
        print("OK: проверка API, подписка, подарок, поздняя оплата, отказ панели, отзыв оплаты")
        a = await invoice(kind="buy")
        assert await hook(a) == 200

        async def late_return(*args):
            assert await hook(a, "chargeback") == 200
            return False, "bad", "u", "n"

        b.h1_create_client.side_effect = late_return
        await b.rp_notify(tg)
        assert bal() == 438
        # Старая кнопка карты должна создать именно счёт СБП.
        b.PAY_METHODS_INFO["card"]["url"] = "https://example.org/old"
        assert "card" not in b.enabled_methods()
        msg = AsyncMock()
        msg.from_user.id = 11
        msg.text = "55"
        msg.bot = tg
        state = AsyncMock()
        call = SimpleNamespace(
            bot=tg, answer=AsyncMock(), message=msg, from_user=msg.from_user, data="topup_method:card"
        )
        await b.cb_topup_method(call, state)
        state.update_data.assert_awaited_once_with(pay_method="sbp")
        state.get_data.return_value = {"pay_method": "sbp"}
        await b.msg_fiat_amount(msg, state)
        a = payments[next(reversed(payments))]
        assert a["payment_method"] == "sbp" and a["amount"] == "55.00"
        assert "через СБП" in msg.answer.call_args.args[0]

        assert await hook(a) == 200 and bal() == 493
        b.RP_TEST = True
        a = await invoice(100, uid=b.OWNER_ID)
        assert a["test"] and await hook(a) == 200 and bal(b.OWNER_ID) == 0
        assert b.one("PRAGMA integrity_check")[0] == "ok"
        print("OK: единая кнопка карты и СБП, изоляция тестовых платежей, SQLite")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        asyncio.run(run(work))
