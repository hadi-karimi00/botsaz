<?php
declare(strict_types=1);

final class BotsazRich {
    public static function send($bot, int $chatId, string $text, array $options): array {
        $lines = explode("\n", $text);
        $title = match (true) {
            str_contains($lines[0], 'منوی اصلی') => 'منوی اصلی نماینده',
            str_contains($lines[0], 'داشبورد') => 'داشبورد مدیریتی',
            default => 'پنل مدیریت نمایندگی‌ها',
        };
        $blocks = [['type'=>'heading', 'size'=>2, 'text'=>"پاسارگاد • $title"]];
        $rows = [];
        $flush = static function () use (&$blocks, &$rows) {
            if ($rows) {
                $blocks[] = ['type'=>'table', 'is_compact'=>true, 'is_striped'=>true, 'cells'=>$rows];
                $rows = [];
            }
        };
        foreach (array_slice($lines, 1) as $line) {
            $line = trim(html_entity_decode(strip_tags($line), ENT_QUOTES | ENT_HTML5, 'UTF-8'));
            if ($line === '' || preg_match('/^[┌└═]|^👇/u', $line)) continue;
            $line = preg_replace('/^[│• ]+/u', '', $line);
            $pair = explode(': ', $line, 2);
            if (count($pair) === 2 && mb_strlen($pair[0]) <= 35) {
                $rows[] = [['text'=>$pair[0], 'align'=>'right'], ['text'=>$pair[1], 'align'=>'center']];
            } else {
                $flush();
                $blocks[] = ['type'=>'paragraph', 'text'=>$line];
            }
        }
        $flush();
        $sections = str_contains($title, 'پنل مدیریت') ? [
            0 => 'فروش و مدیریت پنل',
            3 => 'ارتباط با مشتریان و تنظیمات',
            6 => 'گزارش‌ها و راهنما',
            8 => 'ابزارهای نمایندگی',
        ] : [];
        foreach ($options['reply_markup']['inline_keyboard'] ?? [] as $index => $buttons) {
            if (isset($sections[$index])) {
                $blocks[] = ['type'=>'heading', 'size'=>3, 'text'=>$sections[$index]];
            }
            foreach ($buttons as &$button) {
                $button['style'] = isset($button['web_app']) ? 'success' : 'primary';
            }
            unset($button);
            $blocks[] = ['type'=>'buttons', 'buttons'=>$buttons];
        }
        $result = $bot->call('sendRichMessage', ['chat_id'=>$chatId,
            'rich_message'=>['is_rtl'=>true, 'blocks'=>$blocks]]);
        if (in_array($result['error_code'] ?? 0, [400, 404], true)) {
            return $bot->sendMessage($chatId, $text, $options);
        }
        return $result;
    }
}
