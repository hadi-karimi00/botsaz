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
    ("mirza", "34f5ee74393d6f7062f51482775481535544465c1f23203ca447faf7be7d7e63"),
])
def test_upstream_snapshot(product, expected):
    """Pinned trees compared with upstream commits documented in each SOURCE.md."""
    root = PRODUCTS / product / "src"
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    assert digest.hexdigest() == expected


@pytest.mark.skipif(not PHP, reason="PHP CLI needed for the product adapter")
def test_pasargad_rich_callback_and_fallback():
    script = r"""
    require $argv[1];
    class Telegram {
        public $error = 0;
        public function call($method, $args) {
            if ($this->error === -1) {
                $this->error = 0;
                return ['error_code'=>400,'description'=>'CUSTOM_EMOJI_INVALID'];
            }
            return ['method'=>$method, 'error_code'=>$this->error, 'body'=>$args];
        }
        public function sendMessage($chat, $text, $options) {
            return ['text'=>$text, 'options'=>$options];
        }
    }
    $client = new Telegram();
    $options = ['reply_markup'=>['inline_keyboard'=>[[['text'=>'Admin', 'callback_data'=>'admin.home']]]]];
    foreach ([0, 400, 404, 429, -1] as $error) {
        $client->error = $error;
        echo json_encode(BotsazRich::send($client, 42, "Home\nOrders: 12", $options)), PHP_EOL;
    }
    """
    import json
    result = subprocess.check_output(
        [PHP, "-r", script, str(PRODUCTS / "pasargad/Rich.php")], text=True
    )
    success, bad, unsupported, retry, plain = map(json.loads, result.splitlines())
    assert success["method"] == retry["method"] == "sendRichMessage"
    rich = success["body"]["rich_message"]
    from aiogram.types import InputRichMessage
    InputRichMessage.model_validate(rich)
    InputRichMessage.model_validate(plain["body"]["rich_message"])
    assert rich["blocks"][0]["text"][0]["type"] == "custom_emoji"
    assert isinstance(plain["body"]["rich_message"]["blocks"][0]["text"], str)
    assert plain["body"]["rich_message"]["blocks"][1:] == rich["blocks"][1:]
    assert rich["is_rtl"] and rich["blocks"][1]["type"] == "table"
    assert rich["blocks"][-1]["buttons"][0]["callback_data"] == "admin.home"
    assert bad == unsupported
    assert bad["options"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "admin.home"
