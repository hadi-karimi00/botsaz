<?php
declare(strict_types=1);
foreach (['DOMAIN','URL_PATH','TELEGRAM_BOT_TOKEN','TELEGRAM_ADMIN_ID','BOT_USERNAME','DB_HOST','DB_NAME','DB_USER','DB_PASS'] as $key) {
    if (!getenv($key)) throw new RuntimeException("Missing $key");
}
$slug = getenv('URL_PATH');
if (!preg_match('/^u-[a-f0-9]{20}$/D', $slug)) throw new RuntimeException('Invalid path');
$token = getenv('TELEGRAM_BOT_TOKEN');
$config = [
    'bot_token'=>$token, 'bot_username'=>getenv('BOT_USERNAME'), 'admin_id'=>(int)getenv('TELEGRAM_ADMIN_ID'),
    'db_host'=>getenv('DB_HOST'), 'db_name'=>getenv('DB_NAME'), 'db_user'=>getenv('DB_USER'), 'db_pass'=>getenv('DB_PASS'),
    'webhook_secret'=>hash('sha256', $token.'_faoxima_webhook_secret'),
    'app_secret'=>hash_hmac('sha256', 'simorgh/'.$slug, getenv('DB_PASS')),
    'webapp_url'=>'https://'.getenv('DOMAIN').'/'.$slug, 'store_name'=>'سیمرغ',
];
if (!file_put_contents('config.tmp', "<?php\nreturn ".var_export($config,true).";\n") ||
    !rename('config.tmp','config.php') || !touch('installed.lock')) throw new RuntimeException('Cannot save config');
