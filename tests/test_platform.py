"""Use an isolated PostgreSQL schema. No Telegram, Docker or payment traffic."""

import asyncio
from contextlib import nullcontext as MockContext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import main as api
from app.db.models import Base, Instance, Payment, Plan, User
from app.provisioner.client import ProvisionerError
from app.provisioner.driver import DockerDriver, ProvisionError
from app.services import instances, payments, pricing, wallet
from app.workers import billing


@pytest_asyncio.fixture
async def db(monkeypatch, tmp_path):
    monkeypatch.setattr(api.readiness, "notify", AsyncMock())
    schema = "test_" + uuid4().hex
    monkeypatch.setattr(api.S, "field_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(api, "RECEIPT_DIR", tmp_path)
    monkeypatch.setattr(api, "_notify_owners_receipt", AsyncMock())
    monkeypatch.setattr(billing, "_notify", AsyncMock())
    monkeypatch.setattr(billing, "provisioner", AsyncMock())
    engine = create_async_engine(api.S.database_url, connect_args={"server_settings": {"search_path": schema}})
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(api, "SessionFactory", sessions)
    monkeypatch.setattr(billing, "SessionFactory", sessions)
    async with engine.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with sessions() as s:
            await pricing.seed_if_empty(s)
            for uid in (1, 2):
                s.add(User(id=uid, terms_accepted_at=datetime.now(UTC)))
            await s.flush()
            await wallet.credit(s, 1, Decimal("1000000"), "topup", "seed")
            await s.commit()
        yield sessions
    finally:
        api.app.dependency_overrides.clear()
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await engine.dispose()


async def buy(db, kind="monthly", token="fake", uid=1):
    async with db.begin() as s:
        plan = await s.scalar(select(Plan).where(Plan.kind == kind).order_by(Plan.id))
        return await instances.create_purchase(
            s,
            user_id=uid,
            plan=plan,
            product_id=plan.product_id,
            admin_telegram_id=uid,
            bot_token=token,
            bot_username="fake_bot",
            idempotency_key=uuid4().hex,
        )


@pytest.mark.asyncio
async def test_wallet_replay_and_refund(db):
    async def debit():
        async with db.begin() as s:
            return await wallet.debit(s, 1, Decimal("1"), "purchase", "same")

    results = await asyncio.gather(*(debit() for _ in range(6)))
    assert len({tx.id for tx in results}) == 1
    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_failure(s, inst.id, "failed")
        await instances.finalize_failure(s, inst.id, "failed")
        assert (await instances.finalize_success(s, inst.id, "late")).status == "failed"
        assert await wallet.get_balance(s, 1) == 999999
    assert (await buy(db)).id != inst.id


@pytest.mark.asyncio
async def test_trial_and_conversion(db):
    results = await asyncio.gather(buy(db, "trial"), buy(db, "trial", "second"), return_exceptions=True)
    assert sum(isinstance(v, instances.InvalidOrder) for v in results) == 1
    inst = next(v for v in results if isinstance(v, Instance))
    async with db.begin() as s:
        row = await instances.finalize_success(s, inst.id, "container")
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await billing.billing_tick({})
    client = AsyncMock()
    async with db.begin() as s:
        assert (await s.get(Instance, inst.id)).status == "expired"
        with pytest.raises(instances.InvalidOrder):
            await instances.manage(s, client, inst.id, 1, "start")
        await instances.change_plan(s, client, inst.id, 1, 1, "convert")
    with pytest.raises(instances.InvalidOrder):
        await buy(db, "trial", "third")
    client.start.assert_awaited_once()


@pytest.mark.asyncio
async def test_ownership_expiry_renewal(db):
    inst = await buy(db)
    client = billing.provisioner
    async with db.begin() as s:
        row = await instances.finalize_success(s, inst.id, "container")
        for action in ("delete", "stop", "restart"):
            with pytest.raises(instances.InvalidOrder):
                await instances.manage(s, client, inst.id, 2, action, "fake_bot")
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert not client.mock_calls
    client.stop.side_effect = ProvisionerError("offline")
    await billing.billing_tick({})
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "running"
    client.stop.side_effect = None
    await billing.billing_tick({})
    client.start.side_effect = ProvisionerError("offline")
    with pytest.raises(ProvisionerError):
        async with db.begin() as s:
            await instances.change_plan(s, client, inst.id, 1, 1, "renew")
    client.start.side_effect = None
    async with db.begin() as s:
        assert await wallet.get_balance(s, 1) == Decimal("801000")
        row = await s.get(Instance, inst.id)
        assert row.status == "suspended" and "grace_until" in row.meta
        row = await instances.change_plan(s, client, inst.id, 1, 1, "renew")
        assert row.status == "running" and "grace_until" not in row.meta
        expiry = row.expires_at
        await instances.change_plan(s, client, inst.id, 1, 1, "renew")
        assert row.expires_at == expiry
        assert await wallet.get_balance(s, 1) == Decimal("602000")


@pytest.mark.asyncio
async def test_hourly(db):
    with pytest.raises(wallet.InsufficientFunds):
        await buy(db, "hourly", uid=2)
    inst = await buy(db, "hourly")
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
    await billing.billing_tick({})
    await billing.billing_tick({})
    async with db() as s:
        assert await wallet.get_balance(s, 1) == Decimal("999700")


@pytest.mark.asyncio
async def test_receipt(db, tmp_path):
    async with db.begin() as s:
        payment = await payments.create_manual_topup(s, 1, Decimal("199000"))
        user = await s.get(User, 2)
    api.app.dependency_overrides[api.current_user] = lambda: user
    path = f"/api/topups/{payment.id}/receipt"
    files = {"file": ("receipt.jpg", b"\xff\xd8\xfftest", "image/jpeg")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
        for amount in ("NaN", "Infinity", "0", "501", "1.000000001"):
            assert (await client.post("/api/topups/manual", json={"amount_toman": amount})).status_code == 400
        assert (await client.post(path, files=files)).status_code == 409
        assert not list(tmp_path.iterdir())
        async with db() as s:
            assert (await s.get(Payment, payment.id)).status == "pending"
            user = await s.get(User, 1)
        assert (await client.post(path, files=files)).status_code == 200
        assert (await client.post(path, files=files)).status_code == 409
        assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("status", ["running", "exited"])
def test_backup_failure(tmp_path, monkeypatch, status):
    import subprocess
    driver = DockerDriver("", "mariadb", "", "", 3306, "", str(tmp_path))
    container = Mock(status=status)
    driver._container = Mock(return_value=container)
    driver.drop_db_and_user = Mock()
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("dump", 90)))
    with pytest.raises(ProvisionError, match="backup failed"):
        driver.delete("u-12345678", "botsaz_u_12345678", "botsaz_u_12345678", "pw")
    assert container.stop.call_count == container.start.call_count == int(status == "running")
    container.exec_run.assert_not_called()
    container.remove.assert_not_called()
    driver.drop_db_and_user.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("status", ["running", "exited", "missing"])
def test_delete_independent_of_product_image(tmp_path, monkeypatch, status):
    import docker
    import gzip
    import subprocess
    driver = DockerDriver("", "mariadb", "", "", 3306, "", str(tmp_path))
    container = Mock(status=status)
    driver._container = Mock(return_value=container)
    if status == "missing":
        driver._container.side_effect = docker.errors.NotFound("missing")
    driver.drop_db_and_user = Mock()
    driver._remove_network_quiet = Mock()

    def dump(args, **kw):
        assert args[0] == "mariadb-dump"
        assert kw["env"]["MYSQL_PWD"] == "private"
        assert "private" not in str(args)
        container.remove.assert_not_called()
        kw["stdout"].write(b"CREATE TABLE test (id int);")

    monkeypatch.setattr(subprocess, "run", dump)
    dbname = "botsaz_u_12345678"
    result = driver.delete("u-12345678", dbname, dbname, "private")
    with gzip.open(result["backup_path"]) as stream:
        assert stream.read() == b"CREATE TABLE test (id int);"
    container.exec_run.assert_not_called()
    container.start.assert_not_called()
    assert container.remove.call_count == int(status != "missing")
    driver.drop_db_and_user.assert_called_once_with(dbname, dbname)


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["faoxima", "mirza"])
async def test_chat_delete_retry_after_backup_failure(db, monkeypatch, tmp_path, slug):
    import subprocess
    from types import SimpleNamespace
    from app.bot import main
    from app.db.models import Product
    from app.provisioner import main as server
    from app.provisioner.client import ProvisionerClient

    async with db.begin() as s:
        plan = await s.scalar(select(Plan).join(Product).where(Product.slug == slug, Plan.kind == "monthly"))
        inst = await instances.create_purchase(s, user_id=1, product_id=plan.product_id, plan=plan,
            bot_token="fake", admin_telegram_id=1, bot_username="fake_bot", idempotency_key="chat")
        await instances.finalize_success(s, inst.id, "container")

    monkeypatch.setattr(main, "SessionFactory", db)
    monkeypatch.setattr(main, "deliver", AsyncMock())
    monkeypatch.setattr(main.readiness, "notify", AsyncMock())
    monkeypatch.setattr(main, "redis_cli", AsyncMock())
    monkeypatch.setattr(server.settings, "provisioner_api_key", "test-secret")
    monkeypatch.setattr(main, "provisioner", ProvisionerClient())
    transport = httpx.ASGITransport(app=server.app)
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    driver = DockerDriver("", "mariadb", "", "", 3306, "", str(tmp_path))
    container = Mock(status="running")
    driver._container = Mock(return_value=container)
    driver._remove_network_quiet = Mock()
    driver.drop_db_and_user = Mock()
    monkeypatch.setattr(server, "driver", driver)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("dump", 90)))

    bot = AsyncMock()
    msg = SimpleNamespace(from_user=SimpleNamespace(id=1, username="owner"), chat=SimpleNamespace(id=1),
                          bot=bot, photo=None, document=None, message_id=1, text="@wrong_bot")
    query = SimpleNamespace(message=msg, from_user=msg.from_user, answer=AsyncMock(), data=f"inst:view:{inst.id}")
    await main.on_callback(query, bot)
    keyboard = main.deliver.await_args.args[3]
    query.data = next(b.callback_data for row in keyboard.inline_keyboard for b in row if b.text == main.TEXTS["btn_delete"])
    await main.on_callback(query, bot)
    assert "@fake_bot" in main.deliver.await_args.args[2]
    main.redis_cli.get.return_value = main.redis_cli.set.await_args.args[1]
    main.redis_cli.delete.reset_mock()
    await main.on_private_text(msg, bot)
    container.stop.assert_not_called()
    msg.text = "@fake_bot"
    await main.on_private_text(msg, bot)
    assert "بکاپ" in main.deliver.await_args.args[2]
    main.redis_cli.delete.assert_not_awaited()
    container.start.assert_called_once()
    driver.drop_db_and_user.assert_not_called()
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "running"

    def dump(*args, **kw):
        kw["stdout"].write(b"CREATE TABLE test (id int);")

    monkeypatch.setattr(subprocess, "run", dump)
    await main.on_private_text(msg, bot)
    main.redis_cli.delete.assert_awaited_once()
    container.remove.assert_called_once()
    driver.drop_db_and_user.assert_called_once_with(inst.db_name, inst.db_user)
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "deleted"


@pytest.mark.asyncio
async def test_job_reconciliation(db, monkeypatch, tmp_path):
    from app.provisioner import main as server
    from app.services import provisioning

    monkeypatch.setattr(server, "job_dir", tmp_path)
    monkeypatch.setattr(server.settings, "provisioner_api_key", "test-secret")
    monkeypatch.setattr(server.settings, "instance_mode", "tunnel")
    create = Mock(return_value={"container_id": "sample", "container_name": "sample"})
    monkeypatch.setattr(server.driver, "provision", create)
    inst = await buy(db)
    async with db.begin() as s:
        row = await s.get(Instance, inst.id)
        row.created_at = datetime.now(UTC) - timedelta(minutes=11)
        request = provisioning.payload(row, await s.get(Plan, row.plan_id))
    assert request["domain"] == server.settings.panel_domain
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url="http://test", headers={"X-API-Key": "test-secret"}
    ) as client:
        for _ in range(2):
            resp = await client.post("/jobs/provision", json=request)
            assert resp.status_code == 202
        create.assert_called_once()
        assert not server.jobs
        result = (await client.get("/jobs/" + inst.meta["job_id"])).json()
        assert result["status"] == "done"
        assert request["db_password"] not in str(result)
    billing.provisioner.get_job.return_value = result
    await billing.billing_tick({})
    async with db() as s:
        row = await s.get(Instance, inst.id)
        assert row.status == "running" and row.container_id == "sample"
        assert await wallet.get_balance(s, 1) == Decimal("801000")


@pytest.mark.asyncio
async def test_failed_install(db):
    from app.services import provisioning

    inst = await buy(db)
    client = AsyncMock()
    client.get_job.return_value = {"status": "failed", "error": "failed setup"}
    assert (await provisioning.install(db, client, inst.id, {})).status == "failed"
    async with db() as s:
        assert await wallet.get_balance(s, 1) == 1000000


@pytest.mark.asyncio
async def test_expired_stopped_and_failed_backup(db):
    inst = await buy(db)
    async with db.begin() as s:
        row = await instances.finalize_success(s, inst.id, "container")
        row.status = "stopped"
        row.expires_at = datetime.now(UTC) - timedelta(hours=1)
    await billing.billing_tick({})
    async with db.begin() as s:
        row = await s.get(Instance, inst.id)
        assert row.status == "suspended"
        row.meta = {**row.meta, "grace_until": row.expires_at.isoformat()}
    billing.provisioner.delete.side_effect = ProvisionerError("backup failed")
    await billing.billing_tick({})
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "suspended"
    billing.provisioner.delete.side_effect = None
    await billing.billing_tick({})
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "deleted"


@pytest.mark.asyncio
async def test_same_token(db):
    results = await asyncio.gather(buy(db, "trial"), buy(db, "trial", uid=2), return_exceptions=True)
    assert sum(isinstance(v, instances.DuplicateToken) for v in results) == 1
    assert sum(isinstance(v, Instance) for v in results) == 1


@pytest.mark.asyncio
async def test_admin_panel(db, monkeypatch):
    from app.bot import admin
    from app.db.models import AuditLog

    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
        for path in (
            "users",
            "bots",
            "audit",
            "payments",
            "settings",
            "search",
            "ledger:0:1",
            "receipts:0:1",
            "invites:0:1",
            "product:2",
            "users:0:1",
            "user:1",
            "bots:0:1",
            "plan:1",
            f"bot:{inst.id}",
        ):
            with pytest.raises(instances.InvalidOrder):
                await admin.view(s, 2, "admin:" + path)
            text, buttons, _ = await admin.view(s, 1, "admin:" + path)
            assert text and buttons.inline_keyboard
            assert all(len(b.callback_data.encode()) <= 64 for row in buttons.inline_keyboard for b in row)
        _, _, st = await admin.view(s, 1, "admin:ask:wallet:2")
        with pytest.raises(instances.InvalidOrder):
            await admin.read_input(s, 1, st, "NaN")
        _, _, confirmation = await admin.read_input(s, 1, st, "+45100")
        with pytest.raises(instances.InvalidOrder):
            await admin.apply(s, billing.provisioner, 2, confirmation)
        await admin.apply(s, billing.provisioner, 1, confirmation)
        assert await wallet.get_balance(s, 2) == Decimal("45100")
        for action in ("ban:2", "close:1", f"stop:{inst.id}"):
            _, _, st = await admin.view(s, 1, "admin:ask:" + action)
            await admin.apply(s, billing.provisioner, 1, st)
        assert (await s.get(User, 2)).is_banned
        assert (await s.get(Instance, inst.id)).status == "stopped"
        assert await s.scalar(select(AuditLog).where(AuditLog.action == "admin.wallet"))
    with pytest.raises(instances.InvalidOrder):
        await buy(db, token="other")


@pytest.mark.asyncio
async def test_admin_settings_and_search(db, monkeypatch):
    from app.bot import admin

    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
        _, _, st = await admin.view(s, 1, "admin:search")
        _, buttons, _ = await admin.read_input(s, 1, st, "@fake_bot")
        assert buttons.inline_keyboard[0][0].callback_data == f"admin:bot:{inst.id}"
        for action, value in (
            ("price:1", "250000"),
            ("grace:0", "10"),
            ("support:0", "@support"),
            (f"extend:{inst.id}", "4"),
        ):
            _, _, st = await admin.view(s, 1, "admin:ask:" + action)
            _, _, confirmation = await admin.read_input(s, 1, st, value)
            await admin.apply(s, billing.provisioner, 1, confirmation)
        await s.flush()
        assert (await s.get(Plan, 1)).price_toman == Decimal("250000")
        assert await pricing.get_setting(s, "grace_days") == "10"
        assert await pricing.get_setting(s, "support_username") == "@support"


@pytest.mark.parametrize("simorgh", [False, True])
def test_telegram_menu_and_webhook(monkeypatch, simorgh):
    from app.provisioner import driver

    client = Mock()
    monkeypatch.setattr(driver.httpx, "Client", lambda **kw: MockContext(client))
    calls = []
    menu = {"type": "default"}
    slug = "u-0123456789abcdef1234"
    prefix = f"https://bot.example.com/{slug}"
    hook = prefix + ("/webhook.php" if simorgh else "/index.php")

    def respond(url, json):
        nonlocal menu
        method = url.split("/")[-1]
        calls.append(method)
        if method == "setChatMenuButton":
            menu = json["menu_button"]
        if method == "setWebhook":
            assert json["url"] == hook
            if simorgh:
                assert json["allowed_updates"] == ["message", "callback_query"]
                assert not json["drop_pending_updates"]
            else:
                assert "allowed_updates" not in json
        result = {"getChatMenuButton": menu, "getWebhookInfo": {"url": hook}}.get(method, True)
        return httpx.Response(200, json={"ok": True, "result": result})

    client.post.side_effect = respond
    instance = DockerDriver("", "", "", "", 3306, "")
    instance._setup_webhook("bot.example.com", slug, "fake", simorgh=simorgh)
    assert menu["web_app"]["url"] == prefix + ("/miniapp.php" if simorgh else "/app/")
    assert calls == ["setWebhook", "getWebhookInfo", "setChatMenuButton", "getChatMenuButton"]


def test_wrong_tenant_rejected(monkeypatch):
    from app.provisioner import driver

    client = Mock()
    client.get.return_value = httpx.Response(
        200, headers={"X-Botsaz-Instance": "other"}, text="window.__APP_CONFIG__"
    )
    monkeypatch.setattr(driver.httpx, "Client", lambda **kw: MockContext(client))
    with pytest.raises(ProvisionError):
        DockerDriver.verify_webapp("bot.example.com", "u-0123456789abcdef1234", 1)


@pytest.mark.asyncio
async def test_lost_job_does_not_destroy_a_live_container(db):
    inst = await buy(db)
    async with db.begin() as s:
        row = await s.get(Instance, inst.id)
        row.created_at = datetime.now(UTC) - timedelta(minutes=11)
    billing.provisioner.get_job.side_effect = ProvisionerError("lost", stage="missing")
    billing.provisioner.exists.return_value = True
    await billing.billing_tick({})
    billing.provisioner.delete.assert_not_called()
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "provisioning"
    billing.provisioner.exists.return_value = False
    await billing.billing_tick({})
    async with db() as s:
        assert (await s.get(Instance, inst.id)).status == "failed"
        assert await wallet.get_balance(s, 1) == 1000000


def test_new_tenant_path_and_router():
    driver = DockerDriver("", "mariadb", "", "", 3306, "")
    driver._client = Mock()
    driver.create_db_and_user = Mock()
    driver._setup_webhook = Mock()
    driver.verify_webapp = Mock()
    container = driver._client.containers.create.return_value
    container.exec_run.return_value = 0, b""
    slug = "u-1234567890abcdef1234"
    host = "bot.example.com"
    driver.provision(
        Mock(),
        slug=slug,
        image="product",
        delivery_mode="webhook",
        domain=host,
        bot_token="fake",
        admin_telegram_id=2,
        db_name="db",
        db_user="user",
        db_password="password",
        max_connections=20,
        cpu=1.0,
        mem_mb=512,
        pids_limit=256,
    )
    args = driver.client.containers.create.call_args.kwargs
    assert args["environment"]["URL_PATH"] == slug == args["hostname"]
    router = "traefik.http.routers.fx_" + slug.replace("-", "_")
    assert args["labels"][router + ".rule"] == f"Host(`{host}`) && (Path(`/{slug}`) || PathPrefix(`/{slug}/`))"
    assert args["labels"][router + ".tls.certresolver"] == "le"
    driver.verify_webapp.assert_called_once_with(host, slug)
    driver._setup_webhook.assert_called_once_with(host, slug, "fake", simorgh=False)


@pytest.mark.parametrize("failure", ["menu", "dns", "stale", "timeout", "rate_limit", "conflict", "default_menu", "delayed_menu"])
def test_telegram_setup_failures(monkeypatch, failure):
    from app.provisioner import driver

    client = Mock()
    monkeypatch.setattr(driver.httpx, "Client", lambda **kw: MockContext(client))
    monkeypatch.setattr(driver.time, "sleep", Mock())
    calls = []
    menu = {}
    prefix = "https://bot.example.com/u-12345678"

    def respond(url, json):
        method = url.split("/")[-1]
        calls.append(method)
        result = True
        if method == "setWebhook":
            assert json["drop_pending_updates"] is False
            if failure == "dns":
                return httpx.Response(400, json={"ok": False, "description": "Failed to resolve host private-token"})
            if calls.count(method) == 1:
                if failure == "timeout":
                    raise httpx.ReadTimeout("private-token")
                if failure == "rate_limit":
                    return httpx.Response(429, json={"parameters": {"retry_after": 2}})
        if method == "getWebhookInfo":
            stale = failure == "stale" and calls.count(method) == 1
            result = {"url": "https://other.invalid" if stale or failure == "conflict" else prefix + "/index.php"}
        if method == "setChatMenuButton":
            if failure == "menu":
                return httpx.Response(400, json={"description": "private-token"})
            menu.update(json["menu_button"])
        if method == "getChatMenuButton":
            result = menu
            if failure == "default_menu" or (failure == "delayed_menu" and calls.count(method) == 1):
                result = {"type": "default"}
        return httpx.Response(200, json={"ok": True, "result": result})

    client.post.side_effect = respond
    args = ("bot.example.com", "u-12345678", "private-token")
    if failure in ("dns", "conflict"):
        with pytest.raises(ProvisionError) as exc:
            DockerDriver._setup_webhook(*args)
        assert str(exc.value) == ("Telegram setWebhook dns" if failure == "dns" else "Telegram getWebhookInfo mismatch")
        assert "setChatMenuButton" not in calls
    else:
        warning = DockerDriver._setup_webhook(*args)
        assert warning == {"menu": "Telegram setChatMenuButton http_400",
                           "default_menu": "Telegram getChatMenuButton mismatch"}.get(failure)
        if failure in ("default_menu", "delayed_menu"):
            assert calls.count("getChatMenuButton") == (3 if failure == "default_menu" else 2)
    assert "deleteWebhook" not in calls


@pytest.mark.asyncio
async def test_catalog_toman_and_mirza_provisioning(db, monkeypatch):
    from app.bot import admin, main, rich
    from app.services import provisioning
    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    async with db.begin() as s:
        user = await s.get(User, 1)
        catalog = await api.catalog(user)
        upstream = Path(__file__).resolve().parents[1] / "products/faoxima/src/version"
        assert [p["version"] for p in catalog] == [upstream.read_text().strip(), "0.9.5", "3.4.0"]
        assert (await api.me(user))["preset"] == 199000
        for item in catalog:
            assert Decimal(item["plans"][0]["price_toman"]) == 199000
            card = rich.card(main.TEXTS["product_card"].format(title=item["title_fa"], desc=item["desc_fa"],
                version=item["version"], monthly_from=199000, hourly_rate=300, trial_hours=6))
            assert any(b.type=="table" for b in card.blocks)
            assert item["version"] in card.model_dump_json()
        plan = await s.get(Plan, catalog[1]["plans"][0]["id"])
        inst = await instances.create_purchase(s, user_id=1, product_id=plan.product_id, plan=plan,
            bot_token="fake2", admin_telegram_id=1, bot_username="shop_bot", idempotency_key="order2")
        assert provisioning.payload(inst, plan)["image"] == api.S.mirza_image
        assert "میرزا" in catalog[1]["desc_fa"] and catalog[1]["title_fa"] == "سرویس‌یار"
        assert api.instance_view(inst, plan)["miniapp_launch"] is None
        inst.status = "running"
        view = api.instance_view(inst, plan)
        assert view["miniapp_launch"] == "https://t.me/shop_bot"
        assert "دکمهٔ منوی" in view["miniapp_guide"]
        _, _, st = await admin.view(s,1,"admin:ask:preset:0")
        _, _, confirm = await admin.read_input(s,1,st,"۲۵۰٬۰۰۰")
        await admin.apply(s, billing.provisioner, 1, confirm)
        plan.price_toman = 221000
    async with db() as s:
        await pricing.seed_if_empty(s)
        assert (await s.get(Plan,plan.id)).price_toman == 221000
        assert (await api.me(user))["preset"] == 250000


@pytest.mark.asyncio
async def test_broadcast_authorization_pause_and_ban(db, monkeypatch):
    from app.bot import broadcast
    from app.db.models import Campaign
    from types import SimpleNamespace
    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    monkeypatch.setattr(broadcast,"SessionFactory",db)
    client = AsyncMock()
    client.copy_message.return_value = SimpleNamespace(message_id=321)
    await broadcast.preview(client,SimpleNamespace(message_id=101),1,{"group":"all","mode":"copy"})
    client.copy_message.reset_mock()
    await broadcast.batch(client,db)
    client.copy_message.assert_not_called()
    async with db.begin() as s:
        with pytest.raises(instances.InvalidOrder):
            await broadcast.view(s,2,"bc:send:1")
        await broadcast.view(s,1,"bc:send:1")
        await broadcast.view(s,1,"bc:pause:1")
        (await s.get(User,2)).is_banned = True
    await broadcast.batch(client,db)
    client.copy_message.assert_not_called()
    async with db.begin() as s:
        await broadcast.view(s,1,"bc:send:1")
    await broadcast.batch(client,db)
    await broadcast.batch(client,db)
    client.copy_message.assert_awaited_once_with(1,1,321,request_timeout=8)
    async with db() as s:
        job = await s.get(Campaign,1)
        assert (job.status,job.sent,job.skipped) == ("done",1,1)


@pytest.mark.asyncio
async def test_setup_hidden_per_admin(db, monkeypatch):
    from app.bot import main
    from app.db.models import Setting
    monkeypatch.setattr(main,"SessionFactory",db)
    async with db.begin() as s:
        s.add(Setting(key="hide_setup:1",value="1"))
    client = AsyncMock()
    assert not await main.setup_hidden(2)
    await main.owner_setup(client,1,[])
    client.send_rich_message.assert_not_called()
    await main.owner_setup(client,1,["https"])
    client.send_rich_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_forward_cancel_and_retry(db, monkeypatch):
    from app.bot import broadcast
    from app.db.models import Campaign
    from aiogram.exceptions import TelegramRetryAfter
    from aiogram.methods import ForwardMessage
    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    async with db.begin() as s:
        job = Campaign(owner=1, source=8, audience="new", mode="forward", recipients=[2], status="sending")
        s.add(job)
    bot = AsyncMock()
    bot.forward_message.side_effect = TelegramRetryAfter(
        method=ForwardMessage(chat_id=2,from_chat_id=1,message_id=8),message="wait",retry_after=5)
    await broadcast.batch(bot,db)
    await broadcast.batch(bot,db)
    bot.forward_message.assert_awaited_once()
    async with db.begin() as s:
        await broadcast.view(s,1,f"bc:cancel:{job.id}")
        await broadcast.view(s,1,f"bc:send:{job.id}")
        current=await s.get(Campaign,job.id)
        assert current.status=="cancelled" and not current.sent and current.retry_at>0


def test_mirza_healthcheck(monkeypatch):
    from app.provisioner import driver
    slug = "u-0123456789abcdef1234"
    client = Mock()
    monkeypatch.setattr(driver.httpx,"Client",lambda **kw: MockContext(client))
    client.get.side_effect=[
        httpx.Response(200,headers={"X-Botsaz-Instance":slug},text='<script src="./assets/index-s.js"></script><link href="./assets/index-s.css">'),
        httpx.Response(200,headers={"Content-Type":"text/javascript"},text=f'basename:"/{slug}/app",baseURL:window.location.origin+"/{slug}/api"'),
        httpx.Response(200,headers={"Content-Type":"text/css"}),
        httpx.Response(403,json={"status":False})]
    DockerDriver.verify_mirza("shop.example.org",slug)
    assert client.get.call_count==4


@pytest.mark.asyncio
async def test_resource_admin(db, monkeypatch):
    from app.bot import admin
    from app.db.models import AuditLog

    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    inst = await buy(db)
    before = dict(memory=256, cpu=.5, pids=96)
    after = dict(memory=384, cpu=.75, pids=96)
    client = AsyncMock()
    client.resources.return_value = dict(before, used=80, processes=5, isolated=True)
    client.increase.return_value = dict(before=before, after=after)
    monkeypatch.setattr(admin, "ProvisionerClient", lambda: client)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
        plan = await s.get(Plan, inst.plan_id)
        assert (plan.mem_limit_mb, plan.cpu_limit, plan.pids_limit) == (256, .5, 96)
        balance = await wallet.get_balance(s, 1)
        with pytest.raises(instances.InvalidOrder):
            await admin.view(s, 2, f"admin:resources:{inst.id}")
        text, _, _ = await admin.view(s, 1, f"admin:resources:{inst.id}")
        assert "384 MiB" in text
        _, _, state = await admin.view(s, 1, f"admin:scale:{inst.id}")
        with pytest.raises(instances.InvalidOrder):
            await admin.apply(s, client, 2, state)
        message = await admin.apply(s, client, 1, state)
        assert "128 MiB" in message and "0.25" in message
        client.resources.return_value.update(after)
        with pytest.raises(instances.InvalidOrder):
            await admin.apply(s, client, 1, state)
        client.increase.assert_awaited_once_with(inst.domain, 384)
        assert await wallet.get_balance(s, 1) == balance
        assert await s.scalar(select(AuditLog).where(AuditLog.action == "instance.scale"))
        _, _, state = await admin.view(s, 1, f"admin:ask:autooff:{inst.id}")
        await admin.apply(s, client, 1, state)
        assert not (await s.get(Instance, inst.id)).meta["autoscale"]


@pytest.mark.asyncio
async def test_automatic_resources(db, monkeypatch):
    from app.workers import scaling
    from app.db.models import AuditLog

    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
    client = AsyncMock()
    monkeypatch.setattr(scaling, "client", client)
    monkeypatch.setattr(scaling, "SessionFactory", db)
    monkeypatch.setattr(scaling, "history", {})
    notify = AsyncMock()
    monkeypatch.setattr(scaling.readiness, "notify", notify)
    before = dict(memory=256, cpu=.5, pids=96)
    after = dict(memory=384, cpu=.75, pids=96)
    client.increase.return_value = dict(before=before, after=after)
    for i, used in enumerate([210, 230, 20, 220, 229, 220, 220, 220, 220, 220]):
        client.resources.return_value = dict(before, used=used, processes=3,
            isolated=True, started="boot", at=i*120, cpu_ns=0)
        await scaling.resource_tick({})
        if i < 5:
            client.increase.assert_not_awaited()
    client.increase.assert_awaited_once_with(inst.domain, 384)
    notify.assert_awaited_once()
    assert "خودکار" in notify.await_args.args[0]
    async with db.begin() as s:
        row = await s.get(Instance, inst.id)
        assert row.meta["resources"] == after
        event = await s.scalar(select(AuditLog).where(AuditLog.action == "instance.scale"))
        assert event.meta["before"] == before
        row.meta = {**row.meta, "autoscale": False}
    client.resources.reset_mock()
    await scaling.resource_tick({})
    client.resources.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_plan_limits(db):
    async with db() as s:
        plans = (await s.scalars(select(Plan).order_by(Plan.id))).all()
        for p in plans[:2]:
            p.cpu_limit, p.mem_limit_mb, p.pids_limit = 1, 512, 256
        plans[1].mem_limit_mb = 640
        await s.commit()
        await pricing.seed_if_empty(s)
        assert plans[0].mem_limit_mb == 256
        assert plans[1].mem_limit_mb == 640


@pytest.mark.asyncio
@pytest.mark.parametrize("memory,cpu,expected", [(768, 1.5, "سقف"), (256, .5, "حافظه")])
async def test_resource_alert_throttle(db, monkeypatch, memory, cpu, expected):
    from app.workers import scaling

    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
    client = AsyncMock()
    client.increase.return_value = {"blocked": "capacity"}
    notify = AsyncMock()
    monkeypatch.setattr(scaling.readiness, "notify", notify)
    monkeypatch.setattr(scaling, "client", client)
    monkeypatch.setattr(scaling, "SessionFactory", db)
    monkeypatch.setattr(scaling, "history", {})
    for i in range(8):
        client.resources.return_value = dict(memory=memory, cpu=cpu, used=memory-10,
            processes=5, isolated=True, started="boot", at=i*120, cpu_ns=0)
        await scaling.resource_tick({})
    assert client.increase.await_count == (0 if memory == 768 else 1)
    notify.assert_awaited_once()
    assert expected in notify.await_args.args[0]
    async with db.begin() as s:
        assert "scaled_at" not in (await s.get(Instance, inst.id)).meta


@pytest.mark.asyncio
async def test_upgrade_stopped_bot_keeps_state(db, monkeypatch):
    from app.bot import admin

    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    inst = await buy(db)
    client = AsyncMock()
    before = dict(memory=512, cpu=1, pids=256)
    after = dict(memory=768, cpu=1.5, pids=256)
    client.resources.return_value = dict(before, stopped=True, used=0, processes=0, isolated=False)
    client.increase.return_value = dict(before=before, after=after)
    monkeypatch.setattr(admin, "ProvisionerClient", lambda: client)
    async with db.begin() as s:
        await instances.finalize_success(s, inst.id, "container")
        row = await s.get(Instance, inst.id)
        row.status = "stopped"
        await s.flush()
        _, _, st = await admin.view(s, 1, f"admin:scale:{inst.id}")
        message = await admin.apply(s, client, 1, st)
        assert "خاموش" in message and row.status == "stopped"
        assert row.meta["resources"] == after
        client.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_simorgh_order_status_and_restart(db, monkeypatch):
    from app.db.models import Product
    from app.services import provisioning, readiness
    from app.bot import keyboards

    async with db.begin() as s:
        plan = await s.scalar(select(Plan).join(Product).where(
            Product.slug == "simorgh", Plan.kind == "monthly", Plan.months == 1))
        assert plan.price_toman == 199000
        inst = await instances.create_purchase(
            s, user_id=1, product_id=plan.product_id, plan=plan, admin_telegram_id=2,
            bot_token="test", bot_username="demo_bot", idempotency_key="new_simorgh")
        payload = provisioning.payload(inst, plan)
        assert payload["bot_username"] == "demo_bot"
        assert inst.admin_telegram_id == 1
        assert payload["image"] == api.S.simorgh_image
        await instances.finalize_success(s, inst.id, "container")
        assert readiness.miniapp_launch(inst) == "https://t.me/demo_bot"
        assert "سیمرغ" in readiness.instance_guide(inst)
    client = AsyncMock()
    client.status.return_value = "running"
    monkeypatch.setattr(api, "provisioner", client)
    async with db.begin() as s:
        owner, other = await s.get(User, 1), await s.get(User, 2)
        with pytest.raises(api.HTTPException) as exc:
            await api.instance_status(inst.id, other)
        assert exc.value.status_code == 404
        client.status.assert_not_awaited()
        with pytest.raises(instances.InvalidOrder):
            await instances.manage(s, client, inst.id, other.id, "restart")
        client.restart.assert_not_awaited()
        assert await api.instance_status(inst.id, owner) == {"runtime": "روشن"}
        await instances.manage(s, client, inst.id, owner.id, "restart")
        client.restart.assert_awaited_once_with(inst.domain)
    from app.bot.main import TEXTS
    rows = keyboards.render_instance_detail(TEXTS, inst.id, "running", False).inline_keyboard
    actions = {btn.callback_data for row in rows for btn in row}
    assert {f"inst:status:{inst.id}", f"inst:restart:{inst.id}"} <= actions


def test_simorgh_install():
    driver = DockerDriver("", "mariadb", "", "", 3306, "customerdata")
    driver._client = Mock()
    driver.create_db_and_user = Mock()
    driver.verify_simorgh = Mock()
    driver._setup_webhook = Mock()
    container = driver._client.containers.create.return_value
    container.exec_run.return_value = 0, b""
    slug = "u-1234567890abcdef1234"
    driver.provision(Mock(), slug=slug, image=api.S.simorgh_image, delivery_mode="webhook",
                     domain="example.org", bot_token="test", bot_username="shop_bot",
                     admin_telegram_id=1, db_name="db", db_user="user", db_password="test",
                     max_connections=20, cpu=.5, mem_mb=256, pids_limit=96)
    driver.create_db_and_user.assert_called_once_with("db", "user", "test", 20)
    args = driver.client.containers.create.call_args.kwargs
    assert args["environment"]["BOT_USERNAME"] == "shop_bot"
    assert any(c.args[0] == "customerdata" for c in driver.client.networks.get.call_args_list)
    driver.verify_simorgh.assert_called_once_with("example.org", slug, "test")
    driver._setup_webhook.assert_called_once_with("example.org", slug, "test", simorgh=True)


@pytest.mark.asyncio
async def test_invite_link_and_first_touch(db, monkeypatch):
    from app.bot import main, referrals, rich
    from app.services import accounts

    monkeypatch.setattr(main, "SessionFactory", db)
    async with db.begin() as session:
        screen, buttons = await referrals.dashboard(session, 2, "seller_bot")
        link = buttons.inline_keyboard[0][1].copy_text.text
        assert link in screen and link.startswith("https://t.me/seller_bot?start=r_")
        assert "start%3Dr_" in buttons.inline_keyboard[0][0].url
        rows = [b.buttons for b in rich.card(screen, buttons).blocks if b.type == "buttons"]
        assert rows[0][1].copy_text.text == link
    code = link.split("?start=r_")[1]
    async with db.begin() as session:
        assert link == await referrals.invite_link(session, 2, "seller_bot")
    users = await asyncio.gather(*(main.ensure_user(300, None, code) for _ in range(3)))
    assert all(u.ref_by == 2 for u in users)
    assert (await main.ensure_user(300, "renamed", 1)).ref_by == 2
    assert (await main.ensure_user(301, None, 2)).ref_by == 2
    assert (await main.ensure_user(302, None, 302)).ref_by is None
    assert (await main.ensure_user(303, None, "invalid")).ref_by is None
    await asyncio.gather(accounts.accept_terms(db, 300), api.accept_terms(users[0]))
    api.readiness.notify.assert_awaited_once()
    assert api.readiness.notify.await_args.kwargs["recipient"] == 2
    async with db.begin() as session:
        (await session.get(User, 2)).is_banned = True
        text, _ = await referrals.history(session, 2, "joined", 0)
        assert "renamed" not in text and "قوانین پذیرفته شد" in text
    assert (await main.ensure_user(304, None, code)).ref_by is None


@pytest.mark.asyncio
async def test_invite_payout_and_stats(db, monkeypatch):
    from app.bot import admin, referrals
    from app.services import provisioning

    monkeypatch.setattr(api.S, "telegram_owner_ids", "1")
    async with db.begin() as s:
        (await s.get(User, 1)).ref_by = 2
    failed = await buy(db, token="failed")
    inst = await buy(db)
    async with db.begin() as s:
        await instances.finalize_failure(s, failed.id, "test")
        screen, _ = await referrals.dashboard(s, 2, "seller_bot")
        assert "خریدهای پورسانت‌دار: 0" in screen
        row = await instances.finalize_success(s, inst.id, "container")
    await provisioning.report_result(row, {}, chat=True)
    async with db.begin() as s:
        replay = await instances.finalize_success(s, inst.id, "container")
        expected = Decimal(inst.meta["price_toman"]) / 10
        assert await wallet.get_balance(s, 2) == expected
        screen, _ = await referrals.dashboard(s, 2, "seller_bot")
        assert "نرخ تبدیل: 100.0٪" in screen and f"کل واریزی: {expected:,.0f}" in screen
        history, _ = await referrals.history(s, 2, "credits", 0)
        assert f"{expected:,.0f} تومان" in history
        with pytest.raises(instances.InvalidOrder):
            await admin.view(s, 2, "admin:affiliates")
        title, _, _ = await admin.view(s, 1, "admin:affiliates")
        assert "واریزی‌ها: 1" in title
    await provisioning.report_result(replay, {}, chat=True)
    api.readiness.notify.assert_awaited_once()
    assert api.readiness.notify.await_args.kwargs["recipient"] == 2


@pytest.mark.asyncio
async def test_chat_invitation_roundtrip(db, monkeypatch):
    from aiogram import Bot
    from aiogram.types import Update
    from app.bot import main

    sent = []

    async def record(self, method, **kwargs):
        sent.append(method)
        return True

    monkeypatch.setattr(Bot, "__call__", record)
    monkeypatch.setattr(main, "SessionFactory", db)
    monkeypatch.setattr(main, "clear_state", AsyncMock())
    monkeypatch.setattr(main, "BOT_USERNAME", "seller_bot")
    monkeypatch.setattr(main.S, "telegram_owner_ids", "99")

    async def dispatch(uid, action):
        person = {"id": uid, "is_bot": False, "first_name": "Test"}
        msg = {"date": 1700000000, "message_id": 41, "from": person, "text": action,
               "chat": {"id": uid, "type": "private"}}
        payload = {"message": msg} if action.startswith("/") else {
            "callback_query": {"id": "test", "from": person, "chat_instance": "chat",
                               "data": action, "message": msg}}
        sent.clear()
        await main.app.feed_update(bot, Update.model_validate({"update_id": 12, **payload}))
        return next(x.rich_message for x in sent if getattr(x, "rich_message", None))

    async with Bot("111111:test") as bot:
        menu = await dispatch(2, "menu:referral")
        banner = await dispatch(2, "ref:banner")
        link = banner.blocks[-1].buttons[0].url
        assert link in menu.model_dump_json()
        await dispatch(333, "/start " + link.split("?start=")[1])
        await dispatch(333, "terms:accept")
        for action in ("ref:joined:0", "ref:credits:0", "ref:rules"):
            view = await dispatch(2, action)
            assert view.blocks[-1].buttons[0].callback_data == "menu:referral"
    async with db() as session:
        assert (await session.get(User, 333)).ref_by == 2


@pytest.mark.asyncio
async def test_invite_exclusions_and_paging(db):
    from app.bot import referrals
    from app.db.models import Setting

    async with db.begin() as s:
        (await s.get(User, 1)).ref_by = 2
        s.add_all(User(id=i, ref_by=2) for i in range(10, 17))
    for kind in ("trial", "hourly", "monthly"):
        row = await buy(db, kind=kind, token=f"fake-{kind}")
        async with db.begin() as s:
            if kind == "monthly":
                await s.merge(Setting(key="referral_percent", value="0"))
            await instances.finalize_success(s, row.id, "container")
            assert await wallet.get_balance(s, 2) == 0
    async with db.begin() as s:
        text, _ = await referrals.dashboard(s, 2, "seller_bot")
        assert "غیرفعال" in text
        for page, dest in [(0, 1), (1, 0)]:
            _, markup = await referrals.history(s, 2, "joined", page)
            assert markup.inline_keyboard[0][0].callback_data == f"ref:joined:{dest}"


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [False, True])
async def test_catalog_replacement_preserves_failed_orders(db, history):
    from runpy import run_path
    from alembic.operations import Operations
    from alembic.migration import MigrationContext
    from app.db.models import Product

    upgrade = run_path("alembic/versions/e80934_retire_legacy.py")["upgrade"]

    def migrate(conn):
        with Operations.context(MigrationContext.configure(conn)):
            upgrade()

    async with db.begin() as s:
        product = await s.scalar(select(Product).where(Product.slug == "simorgh"))
        pid = product.id
        if history:
            plan = await s.scalar(select(Plan).where(Plan.product_id == pid, Plan.kind == "trial"))
            order = await instances.create_purchase(
                s, user_id=1, product_id=pid, plan=plan, admin_telegram_id=1,
                bot_token="offline", bot_username="test", idempotency_key="old-test")
            await instances.finalize_failure(s, order.id, "offline")
        product.slug = "pasargad"
        await s.flush()
        await (await s.connection()).run_sync(migrate)
    async with db() as s:
        await pricing.seed_if_empty(s)
        previous = await s.get(Product, pid)
        if history:
            assert previous and not previous.is_active
            assert (await s.get(Instance, order.id)).status == "failed"
        else:
            assert previous is None
        assert set(await s.scalars(select(Product.slug).where(Product.is_active))) == set(pricing.CATALOG)
