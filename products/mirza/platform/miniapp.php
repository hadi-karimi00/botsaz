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
// Keep the attribution required by NOTICE. Delegate /start and other commands to upstream.
$notice = <<<'CODE'
// botsaz-attribution
if (($Chat_type ?? '') === 'private' && $text === '/about') {
    sendmessage($from_id, 'سرویس‌یار • نسخهٔ تغییر‌یافته از <a href="https://github.com/mahdiMGF2/mirzabot">ربات میرزا (MirzaBot)</a> ۰٫۹٫۵ • <a href="https://github.com/hadi-karimi00/botsaz/tree/main/products">کد منبع و مجوز</a>', null, 'HTML');
    return;
}
CODE;
$legacy = strpos($index, '// botsaz-miniapp');
if ($legacy !== false) {
    $end = strpos($index, $anchor, $legacy);
    if ($end === false) throw new RuntimeException('Unexpected legacy handler');
    $index = substr($index, 0, $legacy).substr($index, $end);
}
if (!str_contains($index, '// botsaz-attribution')) {
    $pos = strpos($index, $anchor);
    writeChanged('index.php', substr($index, 0, $pos).$notice."\n".substr($index, $pos));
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
