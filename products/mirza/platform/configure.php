<?php
// Apply the platform adapter once. The seller registers the webhook after the public checks.
chdir('/var/www/mirza');
$slug = getenv('URL_PATH');
$token = getenv('TELEGRAM_BOT_TOKEN');
if (!is_file('/opt/mirza/ready')) {
    $me = json_decode(@file_get_contents("https://api.telegram.org/bot{$token}/getMe", false,
        stream_context_create(['http'=>['timeout'=>10]])), true);
    if (empty($me['result']['username'])) throw new RuntimeException('Telegram getMe failed');
    $vars = ['database_url'=>getenv('DB_HOST'), 'database_name'=>getenv('DB_NAME'),
        'username_db'=>getenv('DB_USER'), 'password_db'=>getenv('DB_PASS'), 'API_KEY'=>$token,
        'admin_number'=>getenv('TELEGRAM_ADMIN_ID'), 'domain_name'=>getenv('DOMAIN').'/'.$slug,
        'username_bot'=>$me['result']['username']];
    $config = file_get_contents('/opt/mirza/template');
    foreach ($vars as $key=>$value) $config = str_replace("'{".$key."}'", var_export($value, true), $config);
    file_put_contents('config.php', $config);
    foreach (glob('app/assets/*.js') as $file) {
        $js = file_get_contents($file);
        $js = str_replace(['"/app/', '"/api"', '"/fonts/'], ['"/'.$slug.'/app/', '"/'.$slug.'/api"', '"/'.$slug.'/app/fonts/'], $js);
        file_put_contents($file, $js);
    }
    foreach (glob('app/assets/*.css') as $file) {
        file_put_contents($file, str_replace('url(/app/', 'url(/'.$slug.'/app/', file_get_contents($file)));
    }
    $shell = str_replace('<head>', '<head><script src="./js/platform-storage.js"></script>',
        file_get_contents('/opt/mirza/shell'));
    $notice = '<footer dir="rtl" style="text-align:center;padding:1rem 0 6rem;font-size:12px">'
        . 'نسخهٔ تغییر‌یافته از <a href="https://github.com/mahdiMGF2/mirzabot">MirzaBot</a> · '
        . '<a href="https://github.com/hadi-karimi00/botsaz/tree/main/products">کد منبع و مجوز</a></footer>';
    file_put_contents('app/index.php', str_replace('</body>', $notice.'</body>', $shell));
    // Require Telegram's secret header before processing a request. Traefik appends the client IP.
    $auth = <<<'AUTH'
if (!hash_equals(hash('sha256', $APIKEY . '_faoxima_webhook_secret'), $_SERVER['HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN'] ?? '')) {
    http_response_code(403);
    exit;
}
$forwarded = explode(',', $_SERVER['HTTP_X_FORWARDED_FOR'] ?? $_SERVER['REMOTE_ADDR']);
$_SERVER['REMOTE_ADDR'] = trim(end($forwarded));
if (!checktelegramip()) { http_response_code(403); exit; }
AUTH;
    $index = file_get_contents('/opt/mirza/webhook');
    $a = strpos($index, '#-----------telegram_ip_ranges');
    $b = strpos($index, 'if ($is_bot)');
    if ($a === false || $b === false) throw new RuntimeException('Unknown upstream webhook');
    file_put_contents('index.php', substr($index,0,$a).$auth."\n".substr($index,$b));
    require 'db/bootstrap.php';
    $check = $pdo->prepare("SELECT 1 FROM admin WHERE id_admin=? AND rule='administrator'");
    $check->execute([$vars['admin_number']]);
    if (!$check->fetchColumn()) throw new RuntimeException('Missing administrator');
    touch('/opt/mirza/ready');
}
