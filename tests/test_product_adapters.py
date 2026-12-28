"""Regression tests against the pinned source trees. Never contact Telegram or a billing provider."""
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PRODUCTS = Path(__file__).resolve().parents[1] / "products"
PHP = shutil.which("php")
SLUG = "u-0123456789abcdef1234"


def stage(product, folder, paths):
    for path in paths:
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(product / "src" / path, target)


def run_twice(cmd, folder):
    env = dict(os.environ, URL_PATH=SLUG, DOMAIN="shop.invalid")
    subprocess.run(cmd, check=True, cwd=folder, env=env)
    files = {f: f.read_bytes() for f in folder.rglob("*") if f.is_file()}
    subprocess.run(cmd, check=True, cwd=folder, env=env)
    for path, contents in files.items():
        assert path.read_bytes() == contents
        if path.suffix == ".php":
            subprocess.run([PHP, "-l", str(path)], check=True)


@pytest.mark.skipif(not PHP, reason="PHP CLI needed for the product adapter")
@pytest.mark.parametrize("legacy", [False, True])
def test_mirza_tenant(tmp_path, legacy):
    product = PRODUCTS / "mirza"
    bundle = next((product / "src/app/assets").glob("index-*.js")).name
    stage(product, tmp_path, [
        "app/index.php", "app/assets/" + bundle, "index.php", "panel/inc/config.php",
        "panel/js/sort_keyboard.js", "api/index.html", "vpnbot/Default/index.php",
        "cronbot/alert_balance.php", "function.php",
    ])
    # Simulate the URL and webhook substitutions already performed by configure.php.
    script = tmp_path / "app/assets" / bundle
    script.write_text(script.read_text().replace('"/api"', f'"/{SLUG}/api"'))
    index = tmp_path / "index.php"
    index.write_text(index.read_text().replace("#-----------telegram_ip_ranges", "// HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN"))
    if legacy:
        anchor = '$admin_ids = select("admin", "id_admin"'
        index.write_text(index.read_text().replace(anchor, '// botsaz-miniapp\n// /start miniapp\n' + anchor))
    run_twice([PHP, str(product / "platform/miniapp.php")], tmp_path)
    assert f'basename:"/{SLUG}/app"' in script.read_text()
    assert f'/{SLUG}/api/keyboard' in (tmp_path / "panel/js/sort_keyboard.js").read_text()
    assert "https://shop.invalid/" + SLUG + "/api" in (tmp_path / "api/index.html").read_text()
    assert "'path' => '/'" not in (tmp_path / "panel/inc/config.php").read_text()
    agent = (tmp_path / "vpnbot/Default/index.php").read_text()
    assert 'dirname(__DIR__, 2)' in agent and "checktelegramip()" in agent
    assert "empty($agentWebhookSecret['secret']) || !webhookSecretMatches" in agent
    assert (tmp_path / "function.php").read_bytes() == (product / "src/function.php").read_bytes()
    alert = "cronbot/alert_balance.php"
    assert (tmp_path / alert).read_bytes() == (product / "src" / alert).read_bytes()
    assert "/start miniapp" not in index.read_text()
    assert "// botsaz-attribution" in index.read_text()


@pytest.mark.skipif(not PHP, reason="PHP CLI needed for the product adapter")
def test_faoxima_tenant(tmp_path):
    product = PRODUCTS / "faoxima"
    account = "src/Api/Handlers/UserInfoHandler.php"
    report = "src/Admin/Web/Pages/ReportsRequestHelpers.php"
    stage(product, tmp_path, [account, report, "vpnbot/Default/index.php"])
    run_twice(["sh", str(product / "platform/compat.sh")], tmp_path)
    handler = (tmp_path / account).read_text()
    join_date = next(line for line in handler.splitlines() if "$userJoin =" in line)
    # Exercise the actual expression without loading the Telegram or database clients.
    php = """
    function jdate($format, $time) { return "valid:$time"; }
    foreach ([[], ["register"=>null], ["register"=>"none"], ["register"=>0],
              ["register"=>-1], ["register"=>"1e4"], ["register"=>"1700000000"]] as $user) {
    """ + join_date + """
        echo $userJoin, PHP_EOL;
    }"""
    dates = subprocess.check_output([PHP, "-r", php], text=True)
    assert dates.splitlines() == ["-"] * 6 + ["valid:1700000000"]
    queries = (tmp_path / report).read_text()
    assert queries.count("a.id_admin = BINARY u.id ") == 2
    assert "a.id_admin = u.id" not in queries
    agent = (tmp_path / "vpnbot/Default/index.php").read_text()
    assert "dirname(__DIR__, 2) . '/'" in agent
    assert agent.index("chdir(__DIR__)") < agent.index("require_once 'botapi.php'")
    assert "FaoximaWebhookAuth::enforce" in agent


def test_mirza_php_routes():
    config = (PRODUCTS / "mirza/platform/nginx.conf").read_text().replace("/faoxima", "/" + SLUG)
    assert f"location = /{SLUG}/panel " in config
    assert f"location = /{SLUG}/api/index.html " in config
    pattern = next(line.split()[2] for line in config.splitlines() if line.strip().startswith("location ~ ") and "vpnbot/" in line)
    for path in ["panel/index.php", "panel/user_action.php", "api/keyboard.php", "api/users.php", "vpnbot/123DemoBot/index.php"]:
        assert re.fullmatch(pattern, f"/{SLUG}/{path}")
    for path in ["config.php", "panel/inc/db.php", "api/utils.php", "vpnbot/Default/index.php", "vpnbot/123DemoBot/config.php"]:
        assert not re.fullmatch(pattern, f"/{SLUG}/{path}")


@pytest.mark.parametrize(("product", "expected"), [
    ("faoxima", "82e1ec0ed7139da3a0e694faa4e0881b95ceb80bc48e9c7aeba9fc331b3e7cd0"),
    ("simorgh", "305b4eba5980b632d4649a6f9eb06ea62484ae729d8d1dd5a6640095f01a286e"),
    ("mirza", "34f5ee74393d6f7062f51482775481535544465c1f23203ca447faf7be7d7e63"),
])
def test_product_snapshot(product, expected):
    """Pinned shipped trees, including the custom Simorgh storefront."""
    root = PRODUCTS / product / "src"
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    assert digest.hexdigest() == expected


def test_simorgh_gateway_and_schema_match_3135b43():
    root = PRODUCTS / "simorgh/src"
    for name, digest in {
        "src/gateway.php": "a4234863ce72c3ea8af718901c62ec48b6b4e405a3c0febea989f4cd7e0fd99b",
        "src/schema.php": "f601e5511a0382ed7ab5d6952e22708c09b557bbd7e745e53c91a49821c21320",
        "zarinpal.php": "1bc827e23a328045e1bcf0092e164abddda2d6005c800f0b60258ac92c7c7f5d",
    }.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest


@pytest.mark.skipif(not PHP, reason="PHP CLI required")
def test_simorgh_config_and_restart(tmp_path):
    import json
    env = dict(os.environ, DOMAIN="store.example.org", URL_PATH=SLUG, BOT_USERNAME="shop_bot",
               TELEGRAM_BOT_TOKEN="123:offline", TELEGRAM_ADMIN_ID="123456",
               DB_HOST="db", DB_NAME="db1", DB_USER="user", DB_PASS="local-test")
    for _ in range(2):
        subprocess.run([PHP, PRODUCTS / "simorgh/platform/configure.php"], cwd=tmp_path, env=env, check=True)
        values = json.loads(subprocess.check_output([PHP, "-r", "echo json_encode(require 'config.php');"], cwd=tmp_path))
        assert values["webapp_url"] == "https://store.example.org/" + SLUG
        assert values["admin_id"] == 123456
        assert values["webhook_secret"] == hashlib.sha256(b"123:offline_faoxima_webhook_secret").hexdigest()
        if _ == 0:
            secret = values["app_secret"]
        assert secret == values["app_secret"] and (tmp_path / "installed.lock").exists()


@pytest.mark.skipif(not PHP, reason="PHP CLI required")
@pytest.mark.parametrize("foreign", [False, True])
def test_simorgh_existing_webhook_repair(tmp_path, foreign):
    import json
    stage(PRODUCTS / "simorgh", tmp_path, ["src/bootstrap.php"])
    base = "https://shop.invalid/" + SLUG
    (tmp_path / "config.php").write_text(
        f"<?php return ['webapp_url'=>'{base}', 'bot_token'=>'offline', 'webhook_secret'=>'test'];"
    )
    (tmp_path / "src/telegram.php").write_text("""<?php
    function tg_raw($token, $method, $params) {
        static $registered = false;
        if ($method === 'getWebhookInfo') {
            $url = getenv('FOREIGN') ?: cfg('webapp_url').($registered ? '/webhook.php' : '/index.php');
            return ['ok'=>true,'result'=>['url'=>$url]];
        }
        $registered = true;
        file_put_contents('calls', json_encode([$method,$params])."\\n", FILE_APPEND);
        return ['ok'=>true,'result'=>true];
    }
    """)
    result = subprocess.run([PHP], cwd=tmp_path, input=(PRODUCTS / "simorgh/repair.php").read_bytes(),
                            env=dict(os.environ, FOREIGN="https://else.invalid" if foreign else "",
                                     RESTORE_DEFAULT_MENU="0"))
    if foreign:
        assert result.returncode and not (tmp_path / "calls").exists()
        return
    assert result.returncode == 0
    hook, menu = map(json.loads, (tmp_path / "calls").read_text().splitlines())
    assert hook[0] == "setWebhook" and hook[1]["url"] == base + "/webhook.php"
    assert json.loads(hook[1]["allowed_updates"]) == ["message", "callback_query"]
    assert hook[1]["drop_pending_updates"] == "false"
    assert json.loads(menu[1]["menu_button"])["web_app"]["url"] == base + "/miniapp.php"


@pytest.mark.skipif(not PHP or not os.getenv("SIMORGH_TEST_CONFIG"), reason="Needs disposable local sim_pg_test database")
def test_simorgh_pasar_guard_flow(tmp_path):
    """SIMORGH_TEST_CONFIG must point to a local test config with dummy credentials."""
    shutil.copytree(PRODUCTS / "simorgh/src", tmp_path, dirs_exist_ok=True)
    shutil.copyfile(os.environ["SIMORGH_TEST_CONFIG"], tmp_path / "config.php")
    for filename, function in (("telegram", "tg_raw"), ("pasarguard", "pg_http")):
        module = tmp_path / "src" / f"{filename}.php"
        module.write_text(module.read_text().replace(f"function {function}(", f"function unused_{function}("))
    subprocess.run([PHP, Path(__file__).with_name("simorgh_flow.php")], cwd=tmp_path, check=True)
