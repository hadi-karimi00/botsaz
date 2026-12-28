<?php
// Only the presentation call in each entry menu is replaced. Keep upstream
// permission checks, statistics, callback payloads and the original fallback.
foreach (['FullMenu'=>'mainMenu','AdminController'=>'showHome','AdminDashboard'=>'showDashboard'] as $class=>$method) {
    $file = "src/Bot/$class.php";
    $source = file_get_contents($file);
    $start = strpos($source, "function $method(");
    $end = strpos($source, ' function ', $start + 10);
    $needle = '$this->bot->sendMessage($chatId, ';
    $call = strpos($source, $needle, $start);
    if (!$start || !$call || !$end || $call >= $end) throw new RuntimeException("Unexpected menu: $class");
    $replace = 'require_once ' . var_export(__DIR__ . '/Rich.php', true) . ";\n        "
             . '\\BotsazRich::send($this->bot, $chatId, ';
    file_put_contents($file, substr_replace($source, $replace, $call, strlen($needle)));
    passthru('php -l ' . escapeshellarg($file), $status);
    if ($status) exit($status);
}

$assets = 'assets/webapp/';
$js = file_get_contents($assets.'app.js');
function section(string $from, string $to, string $content, string $after): void {
    global $js;
    $anchor = strpos($js, $after);
    $start = strpos($js, $from, $anchor);
    $end = strpos($js, $to, $start);
    if (!$anchor || !$start || !$end) throw new RuntimeException("Unexpected webapp layout: $after");
    $js = substr_replace($js, $content."\n", $start, $end-$start);
}
section('<section class="hero">', '${d.panels.count > 0 ?', '${dashboard(d)}', 'views.home =');
section('<div class="section-title"><span>⚡', '${d.recent_orders.length ?', '', 'views.home =');
section('<div class="stats">', '${d.risk.length ?', '${adminStats(d)}${adminActions(d)}', 'views.admin =');
$js = str_replace('function tile(', file_get_contents(__DIR__.'/dashboard.js')."\nfunction tile(", $js);
$js = str_replace(['🛠 پنل مدیریت','<span>درآمد</span>', "btn.classList.toggle('is-active', name === state.route);"],
    ['مدیریت نمایندگی‌ها','<span>درآمد (تومان)</span>', "btn.classList.toggle('is-active', name === state.route); btn.setAttribute('aria-current', name === state.route ? 'page' : 'false');"], $js);
file_put_contents($assets.'app.js', $js);
file_put_contents($assets.'app.css', file_get_contents(__DIR__.'/theme.css'), FILE_APPEND);
$html = file_get_contents($assets.'index.html');
$html = str_replace(['maximum-scale=1.0, user-scalable=no, ', 'asset=app.css"', 'asset=app.js"', '</main>'],
    ['', 'asset=app.css&amp;v=1.1.0"', 'asset=app.js&amp;v=1.1.0"', '</main><footer>پاسارگاد · <bdi>v1.1.0</bdi></footer>'], $html);
file_put_contents($assets.'index.html', $html);
