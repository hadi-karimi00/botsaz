"""Run offline upstream tests in a temporary archive, never on a customer bot."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PRODUCT = Path(__file__).resolve().parents[1] / "products/pasargad"
PIN = "b0c20e61dfa78fd28c5a6ba49c5d3f14419f25e5"
SUITES = """payment_security admin_settings admin_webhook webapp customer_journey
shop bot_flow referral_wallet webhook_reliability panel_access panel_budget
panel_connect panel_contract panel_sync_manager panel keyboard navigation
discount security grace access_cutoff alerts migrator support types""".split()


def adapt_fakes(root):
    # The upstream fake records sendMessage but silently discards rich messages.
    fake = root / "tests/FakeBotApi.php"
    anchor = "        if ($method === 'answerCallbackQuery') {"
    fake.write_text(
        fake.read_text().replace(
            anchor,
            r"""        if ($method === 'sendRichMessage') {
            $lines = $rows = [];
            foreach ($params['rich_message']['blocks'] as $block) {
                if (isset($block['text'])) {
                    $text = $block['text'];
                    $lines[] = is_array($text) ? implode('',array_filter($text,'is_string')) : $text;
                }
                if (isset($block['buttons'])) $rows[] = $block['buttons'];
                foreach ($block['cells'] ?? [] as $cells) $lines[] = implode(': ', array_column($cells, 'text'));
            }
            return $this->sendMessage($params['chat_id'], implode("\n", $lines), ['reply_markup'=>['inline_keyboard'=>$rows]]);
        }
"""
            + anchor,
            1,
        )
    )
    # Simulate the original 30 ms delay on the API-key method now used by readAdmin.
    budget = root / "tests/panel_budget_test.php"
    anchor = "$syncerPanel = new class('https://panel.invalid.test') extends PasarGuardClient {"
    budget.write_text(
        budget.read_text().replace(
            anchor,
            anchor
            + """
    public function getAdminWithApiKey(string $apiKey): array {
        usleep(30000);
        return $this->fakeAdmins[substr($apiKey, 7)];
    }
""",
            1,
        )
    )


def run(repo):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        snapshot = subprocess.check_output(["git", "archive", PIN], cwd=repo)
        subprocess.run(["tar", "-xf", "-"], cwd=root, input=snapshot, check=True)
        env = dict(
            os.environ,
            URL_PATH="u-1234567890abcdef1234",
            DOMAIN="store.invalid",
            BOT_USERNAME="TestingBot",
            TELEGRAM_ADMIN_ID="56789",
            TELEGRAM_BOT_TOKEN="123456:fakeLocalToken",
            DB_PASS="local-fixture",
            https_proxy="http://127.0.0.1:1",
            http_proxy="http://127.0.0.1:1",
        )
        for script in ("configure.php", "ui.php", "migrate.php"):
            subprocess.run(["php", PRODUCT / script], cwd=root, env=env, check=True)
        assets = root / "assets/webapp"
        script = (assets / "app.js").read_text()
        assert "function tile(" in script  # Also used outside the home dashboard.
        assert "${dashboard(d)}" in script and "${adminActions(d)}" in script
        assert 'id="findAction"' in script and ".shortcut" in (assets / "app.css").read_text()
        assert "v1.1.0" in (assets / "index.html").read_text()
        if shutil.which("node"):
            subprocess.run(["node", "--check", assets / "app.js"], check=True)
        adapt_fakes(root)
        for suite in SUITES:
            subprocess.run(
                ["php", f"tests/{suite}_test.php"],
                cwd=root,
                env=env,
                check=True,
                timeout=90,
            )
        print(f"Passed {len(SUITES)} Pasargad suites")


if __name__ == "__main__":
    run(sys.argv[1])
