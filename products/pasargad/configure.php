<?php
declare(strict_types=1);
$slug = (string)getenv('URL_PATH');
$domain = (string)getenv('DOMAIN');
$token = (string)getenv('TELEGRAM_BOT_TOKEN');
$owner = (int)getenv('TELEGRAM_ADMIN_ID');
$password = (string)getenv('DB_PASS');
$username = (string)getenv('BOT_USERNAME');
if (!preg_match('/^u-[a-f0-9]{20}$/D', $slug) || !filter_var($domain, FILTER_VALIDATE_DOMAIN, FILTER_FLAG_HOSTNAME)
    || !$token || $owner < 1 || !$password || !preg_match('/^[a-zA-Z0-9_]{5,32}$/D', $username)) {
    throw new RuntimeException('Invalid tenant configuration');
}
$config = require 'config.example.php';
$config['bot_token'] = $token;
$config['bot_username'] = $username;
$config['webhook_secret'] = hash('sha256', $token . '_faoxima_webhook_secret');
$config['crypto_key'] = hash_hmac('sha256', 'pasargad:' . $slug, $password);
$config['super_admins'] = [$owner];
$config['notifications']['admin_chat'] = $owner;
$config['notifications']['support_link'] = '';
$config['base_url'] = "https://$domain/$slug";
// Do not connect a new tenant to the sample server.
$config['panel']['base_url'] = 'https://panel.invalid';
if (!file_put_contents('config.php', "<?php\nreturn " . var_export($config, true) . ";\n", LOCK_EX)) {
    throw new RuntimeException('Unable to write configuration');
}
