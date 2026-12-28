<?php
// Idempotent for both the original 0.9.5 containers and new installs.
declare(strict_types=1);
$slug = getenv('URL_PATH');
if (!preg_match('/^u-[a-f0-9]{20}$/D', $slug)) throw new RuntimeException('Invalid instance path');
$base = '/'.$slug.'/app';
function writeChanged(string $name, string $contents): void {
    if (file_get_contents($name) === $contents) return;
    $tmp = tempnam(dirname($name), '.update');
    if (file_put_contents($tmp, $contents) !== strlen($contents) ||
        !chmod($tmp, 0644) || !rename($tmp, $name)) {
        throw new RuntimeException("Update failed for ".$name);
    }
}
$shell = file_get_contents('app/index.php');
if (!preg_match('~src="\\./(assets/index-[\w-]+\.js)"~', $shell, $match)) {
    throw new RuntimeException('Unsupported app bundle');
}
$file = 'app/'.$match[1];
$bundle = str_replace('basename:"/app"', 'basename:"'.$base.'"', file_get_contents($file));
if (!str_contains($bundle, 'basename:"'.$base.'"') || !str_contains($bundle, 'origin+"/'.$slug.'/api"')) {
    throw new RuntimeException('Missing per-tenant routes');
}
writeChanged($file, $bundle);
if (!str_contains($shell, '<base href=')) {
    $shell = str_replace('<head>', '<head><base href="'.$base.'/">', $shell);
}
writeChanged('app/index.php', $shell);
$index = file_get_contents('index.php');
$anchor = '$admin_ids = select("admin", "id_admin"';
if (!str_contains($index, $anchor) || !str_contains($index, 'HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN')) {
    throw new RuntimeException('Unexpected webhook adapter');
}
if (!str_contains($index, '// botsaz-miniapp')) {
    $handler = <<<'CODE'
// botsaz-miniapp
if (($Chat_type ?? '') === 'private' && $text === '/about') {
    sendmessage($from_id, 'سرویس‌یار • نسخهٔ تغییر‌یافته از <a href="https://github.com/mahdiMGF2/mirzabot">ربات میرزا (MirzaBot)</a> ۰٫۹٫۵ • <a href="https://github.com/hadi-karimi00/botsaz/tree/main/products">کد منبع و مجوز</a>', null, 'HTML');
    return;
}
if (($Chat_type ?? '') === 'private' && in_array($text, ['/app', '/start miniapp'], true)) {
    $account = select('user', '*', 'id', $from_id, 'select');
    $settings = config_all('setting');
    if ($account && (($settings['roll_Status'] ?? '') !== 'rolleon' || !empty($account['roll_Status'])
        || select('admin', 'id_admin', 'id_admin', $from_id, 'select'))) {
        $menu = json_encode(['inline_keyboard'=>[[['text'=>'باز کردن مینی‌اپ',
            'web_app'=>['url'=>'https://'.$domainhosts.'/app/']]]]], JSON_UNESCAPED_UNICODE);
        sendmessage($from_id, 'برای مشاهده و مدیریت سرویس‌ها، مینی‌اپ را باز کن.', $menu, 'HTML');
    } else {
        sendmessage($from_id, 'ابتدا /start را بزن و ثبت‌نام را کامل کن. سپس /app را بفرست.', null, 'HTML');
    }
    return;
}
CODE;
    $pos = strpos($index, $anchor);
    writeChanged('index.php', substr($index, 0, $pos).$handler."\n".substr($index, $pos));
}

// The upstream web panel assumes a dedicated origin.
$keyboard = 'panel/js/sort_keyboard.js';
writeChanged($keyboard, str_replace('"/api/keyboard"', '"/'.$slug.'/api/keyboard"', file_get_contents($keyboard)));
$panel = 'panel/inc/config.php';
writeChanged($panel, str_replace("'path' => '/'", "'path' => '/".$slug."/'", file_get_contents($panel)));
$docs = 'api/index.html';
writeChanged($docs, str_replace('https://example.com/api', 'https://'.getenv('DOMAIN').'/'.$slug.'/api', file_get_contents($docs)));

// Traefik appends the peer address. Keep both Telegram IP and per-agent secret checks.
foreach (glob('vpnbot/*/index.php') as $agent) {
    $source = file_get_contents($agent);
    if (str_contains($source, '// botsaz-agent')) continue;
    $source = preg_replace('~^\$Pathfiles = rtrim.*$~m', '$Pathfiles = dirname(__DIR__, 2) . "/";', $source);
    $ip = <<<'PHP'
// botsaz-agent
$forwarded = explode(',', $_SERVER['HTTP_X_FORWARDED_FOR'] ?? $_SERVER['REMOTE_ADDR']);
$_SERVER['REMOTE_ADDR'] = trim(end($forwarded));
if (!checktelegramip())
PHP;
    $source = str_replace('if (!checktelegramip())', $ip, $source);
    $source = str_replace("if (!\$agentWebhookSecret['created'] && \$agentWebhookSecret['secret'] !== '' && !webhookSecretMatches",
        "if (empty(\$agentWebhookSecret['secret']) || !webhookSecretMatches", $source);
    writeChanged($agent, $source);
}

// A failed Telegram request must leave the user eligible for the next cron run.
$alerts = 'cronbot/alert_balance.php';
$job = file_get_contents($alerts);
if (!str_contains($job, '$sent = sendmessage(')) {
    $job = preg_replace(
        '~^(    update\("user", "low_balance_alert_sent", "1", .*?;)[\r\n]+    (sendmessage\(.*?;)\r?$~m',
        '    $sent = $2'."\n".'    if (!empty($sent[\'ok\'])) {'."\n    ".'$1'."\n    }",
        $job, 1, $changes
    );
    if ($changes !== 1) throw new RuntimeException('Unexpected balance alert job');
    writeChanged($alerts, $job);
}
