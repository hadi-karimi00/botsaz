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
