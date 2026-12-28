<?php
// Run as the tenant's unprivileged PHP user via docker exec, never over HTTP.
declare(strict_types=1);
if (PHP_SAPI !== 'cli') exit(1);
require 'src/bootstrap.php';
require 'src/telegram.php';

function telegram(string $method, array $params=[]): mixed {
    $reply = tg_raw(cfg('bot_token'), $method, $params);
    if (empty($reply['ok'])) {
        file_put_contents('php://stderr', "$method failed (Telegram code ".(int)($reply['error_code'] ?? 0).")\n");
        exit(1);
    }
    return $reply['result'];
}

$base = rtrim(cfg('webapp_url'), '/');
$info = telegram('getWebhookInfo');
$hook = $base.'/webhook.php';
if (!empty($info['last_error_date'])) {
    $message = (string)($info['last_error_message'] ?? '');
    $reason = match (true) {
        preg_match('/response from the webhook: (\d{3})/i', $message, $match) === 1 => 'HTTP '.$match[1],
        stripos($message, 'timeout') !== false => 'timeout',
        stripos($message, 'SSL') !== false => 'TLS',
        default => 'delivery error',
    };
    echo 'Last Telegram delivery error before repair: '.$reason.' '.gmdate('c', (int)$info['last_error_date'])."\n";
}
if (!in_array($info['url'] ?? null, ['', $base.'/index.php', $hook], true)) {
    file_put_contents('php://stderr', "Webhook belongs to another deployment. Skipping.\n");
    exit(1);
}
if (getenv('RESTORE_DEFAULT_MENU') === '1' && setting_get('menu_style') === 'inline') {
    setting_set('menu_style', 'keyboard');
}
$updates = ['message','callback_query'];
telegram('setWebhook', [
    'url'=>$hook, 'secret_token'=>cfg('webhook_secret'),
    'allowed_updates'=>json_encode($updates), 'drop_pending_updates'=>'false',
]);
$info = telegram('getWebhookInfo');
if (($info['url'] ?? null) !== $hook ||
    (!empty($info['allowed_updates']) && array_diff($updates, $info['allowed_updates']))) {
    file_put_contents('php://stderr', "Webhook registration mismatch\n");
    exit(1);
}
echo "Webhook verified. Pending updates: ".(int)($info['pending_update_count'] ?? 0)."\n";
telegram('setChatMenuButton', ['menu_button'=>json_encode([
    'type'=>'web_app', 'text'=>'مینی‌اپ', 'web_app'=>['url'=>$base.'/miniapp.php']
])]);
