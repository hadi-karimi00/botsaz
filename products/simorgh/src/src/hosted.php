<?php
declare(strict_types=1);

// Called only for the two home menus. Leave HTML prompts, receipts and reports intact.
function hosted_home(int $chat, ?int $old, string $text, string $markup, bool $admin): bool
{
    $rows = json_decode($markup, true)['inline_keyboard'] ?? [];
    if (!$rows || setting_get('menu_style') !== 'inline') return false;
    $title = $admin ? 'مدیریت '.store_name() : store_name();
    $emoji = ['type'=>'custom_emoji','custom_emoji_id'=>'5368324170671202286','alternative_text'=>'👍'];
    $blocks = [['type'=>'heading','size'=>2,'text'=>[$emoji, ' '.$title]]];
    $body = trim(html_entity_decode(strip_tags($text), ENT_QUOTES | ENT_HTML5, 'UTF-8'));
    if (!$admin) {
        $user = get_user($chat);
        $blocks[] = ['type'=>'paragraph','text'=>$body];
        $data = ['اعتبار کیف پول'=>money($user['balance']).' تومان',
                 'پنل فعال'=>scalar("SELECT COUNT(*) FROM panels WHERE user_id=? AND status='active'",[$chat])];
    } else {
        $data = ['کاربران'=>scalar('SELECT COUNT(*) FROM users'),
                 'سفارش‌های تکمیل‌شده'=>scalar("SELECT COUNT(*) FROM orders WHERE status='completed'"),
                 'تیکت‌های باز'=>scalar("SELECT COUNT(*) FROM tickets WHERE status='open'")];
        if ((int)cfg('admin_id') === $chat) {
            array_unshift($rows, [btn_web('مدیریت در مینی‌اپ',miniapp_url().'?owner=1','success')]);
        }
    }
    $cells = [];
    foreach ($data as $key=>$value) {
        $cells[] = [['text'=>$key,'align'=>'right','valign'=>'middle'],
                    ['text'=>(string)$value,'align'=>'center','valign'=>'middle']];
    }
    $blocks[] = ['type'=>'table','is_compact'=>true,'is_striped'=>true,'cells'=>$cells];
    foreach ($rows as $row) {
        foreach ($row as &$b) $b['style'] ??= 'primary';
        unset($b);
        $blocks[] = ['type'=>'buttons','buttons'=>$row];
    }
    foreach ([true,false] as $custom) {
        if (!$custom) $blocks[0]['text'] = ($admin ? '🛠 ' : '🪶 ').$title;
        $r = tg_raw(cfg('bot_token'), 'sendRichMessage', ['chat_id'=>$chat,
            'rich_message'=>json_encode(['is_rtl'=>true,'blocks'=>$blocks], JSON_UNESCAPED_UNICODE)]);
        if (!empty($r['ok'])) {
            if ($old) delete_message($chat,$old);
            return true;
        }
        if (($r['error_code'] ?? 0) === 404) return false;
        if (($r['error_code'] ?? 0) !== 400) return true; // No duplicates on timeout or rate limit.
    }
    return false;
}

function hosted_owner(int $uid, string $method): void
{
    // A forwarded login link or a delegated chat admin role never authorizes management.
    if ($uid !== (int)cfg('admin_id') || empty($_SERVER['HTTP_X_TELEGRAM_INIT_DATA'])) {
        json_out(['error'=>'فقط مالک فروشگاه دسترسی دارد.'],403);
    }
    if ($method === 'POST') {
        $body = miniapi_body();
        switch ($body['action'] ?? '') {
            case 'create':
                $plan = $body['plan'] ?? null;
                $name = is_string($body['name'] ?? null) ? trim($body['name']) : '';
                $price = $body['price'] ?? null;
                if (!is_int($plan) || !plan_is_active($plan) || $name === '' || mb_strlen($name)>100 ||
                    !is_int($price) || $price < 1 || $price > 1000000000) {
                    json_out(['error'=>'نام، مدت و قیمت محصول را بررسی کنید.'],422);
                }
                q('INSERT INTO products (plan,name,price,panel_limit,created_at) VALUES (?,?,?,1,?)',
                    [$plan,$name,$price,now()]);
                break;
            case 'price':
                $price = $body['price'] ?? null;
                if (!is_int($price) || $price < 1 || $price > 1000000000) json_out(['error'=>'قیمت معتبر نیست.'],422);
                $updated = q('UPDATE products SET price=? WHERE id=? AND price=?',
                    [$price,(int)($body['id'] ?? 0),(int)($body['previous'] ?? -1)]);
                if (!$updated->rowCount()) json_out(['error'=>'قیمت تغییر کرده است. صفحه را تازه کنید.'],409);
                break;
            case 'test':
                if (!is_bool($body['enabled'] ?? null)) json_out(['error'=>'مقدار نامعتبر'],422);
                setting_set('test_enabled', $body['enabled'] ? '1' : '0');
                break;
            case 'chat':
                $page = $body['page'] ?? '';
                if (!in_array($page,['admin_panels','admin_services','admin_shop','admin_finance',
                    'admin_store','admin_support','admin_report','admin_users','admin_tickets','admin_orders'],true)) json_out(['error'=>'بخش نامعتبر'],422);
                admin_callback($page,$uid,$uid,0);
                json_out(['ok'=>true]);
                break;
            default: json_out(['error'=>'عملیات نامعتبر'],422);
        }
    } elseif ($method !== 'GET') json_out(['error'=>'روش نامعتبر'],405);

    json_out([
        'plans'=>plan_durations(true),
        'users'=>scalar('SELECT COUNT(*) FROM users'),
        'active'=>scalar("SELECT COUNT(*) FROM panels WHERE status='active'"),
        'tickets'=>scalar("SELECT COUNT(*) FROM tickets WHERE status='open'"),
        'revenue'=>scalar("SELECT COALESCE(SUM(amount),0) FROM orders WHERE status='completed'"),
        'products'=>rows("SELECT p.id,p.name,p.price,p.pg_enabled,
            (SELECT COUNT(*) FROM panel_stock s WHERE s.product_id=p.id AND s.status='available') stock
            FROM products p ORDER BY p.id DESC"),
        'orders'=>rows("SELECT o.amount,o.status,p.name FROM orders o LEFT JOIN products p ON p.id=o.product_id
            ORDER BY o.created_at DESC LIMIT 10"),
        'test'=>test_enabled(),
    ]);
}
