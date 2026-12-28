"""Regression tests against the pinned source trees. Never contact Telegram or a billing provider."""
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
def test_mirza_tenant(tmp_path):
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
    run_twice([PHP, str(product / "platform/miniapp.php")], tmp_path)
    assert f'basename:"/{SLUG}/app"' in script.read_text()
    assert f'/{SLUG}/api/keyboard' in (tmp_path / "panel/js/sort_keyboard.js").read_text()
    assert "https://shop.invalid/" + SLUG + "/api" in (tmp_path / "api/index.html").read_text()
    assert "'path' => '/'" not in (tmp_path / "panel/inc/config.php").read_text()
    agent = (tmp_path / "vpnbot/Default/index.php").read_text()
    assert 'dirname(__DIR__, 2)' in agent and "checktelegramip()" in agent
    assert "empty($agentWebhookSecret['secret']) || !webhookSecretMatches" in agent
    assert (tmp_path / "function.php").read_bytes() == (product / "src/function.php").read_bytes()
    alert = (tmp_path / "cronbot/alert_balance.php").read_text()
    assert alert.index("if (!empty($sent['ok']))") < alert.index('update("user", "low_balance_alert_sent"')


@pytest.mark.skipif(not PHP, reason="PHP CLI needed for the product adapter")
def test_faoxima_tenant(tmp_path):
    product = PRODUCTS / "faoxima"
    account = "src/Api/Handlers/UserInfoHandler.php"
    report = "src/Admin/Web/Pages/ReportsRequestHelpers.php"
    stage(product, tmp_path, [account, report, "vpnbot/Default/index.php"])
    run_twice(["sh", str(product / "platform/compat.sh")], tmp_path)
    assert "is_numeric($user['register']" in (tmp_path / account).read_text()
    assert (tmp_path / report).read_text().count("a.id_admin COLLATE utf8mb4_unicode_ci") == 2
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
