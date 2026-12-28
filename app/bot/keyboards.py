from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo


def btn_green(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, style="success")


def btn_blue(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, style="primary")


def btn_red(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, style="danger")


def btn_url(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=url)


def btn_webapp(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))


def markup(rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_main_menu(t: dict, is_owner: bool, channel_url: str, miniapp_url: str = "") -> InlineKeyboardMarkup:
    rows = [
        [btn_green(t["menu_create"], "menu:create")],
        [btn_blue(t["menu_manage"], "menu:manage"), btn_blue(t["menu_account"], "menu:account")],
        [btn_blue(t["menu_referral"], "menu:referral"), btn_red(t["menu_support"], "menu:support")],
        [btn_webapp(t["menu_miniapp"], miniapp_url)] if miniapp_url else [btn_blue(t["menu_miniapp"], "menu:miniapp")],
        [btn_url(t["menu_channel"], channel_url)],
    ]
    if is_owner:
        rows.append([btn_red(t["menu_admin"], "admin:stats")])
    return markup(rows)


def render_terms(t: dict) -> InlineKeyboardMarkup:
    return markup([[btn_green(t["btn_accept_terms"], "terms:accept")]])


def render_products(t: dict, products: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    rows = [[btn_blue(title, f"prod:view:{pid}")] for pid, title in products]
    rows.append([btn_red(t["btn_back"], "menu:home")])
    return markup(rows)


def render_product_card(t: dict, product_id: int, trial: bool = True) -> InlineKeyboardMarkup:
    return markup([
        [btn_green(t["btn_install"], f"plan:choose:{product_id}")],
        *([[btn_blue(t["btn_trial"], f"trial:start:{product_id}")]] if trial else []),
        [btn_red(t["btn_back"], "menu:create")],
    ])


def render_plan_choose(t: dict, product_id: int, back_data: str, renew: bool = False) -> InlineKeyboardMarkup:
    return markup([
        [btn_green(t["btn_plan_monthly"], f"plan:monthly:{product_id}")],
        *([] if renew else [[btn_blue(t["btn_plan_hourly"], f"plan:hourly:{product_id}")]]),
        [btn_red(t["btn_back"], back_data)],
    ])


def render_monthly_plans(t: dict, plans: list[tuple[int, int, str]], product_id: int = 1) -> InlineKeyboardMarkup:
    # plans: [(plan_id, months, price_str), ...]
    rows = [[btn_green(f"{months} ماهه — {price} تومان", f"plan:pick:{pid}")] for pid, months, price in plans]
    rows.append([btn_red(t["btn_back"], f"plan:choose:{product_id}")])
    return markup(rows)


def render_confirm(t: dict, nonce: str) -> InlineKeyboardMarkup:
    return markup([
        [btn_green(t["btn_confirm_buy"], f"buy:confirm:{nonce}")],
        [btn_red(t["btn_cancel"], "menu:home")],
    ])


def render_back_only(t: dict, data: str = "menu:home") -> InlineKeyboardMarkup:
    return markup([[btn_red(t["btn_back"], data)]])


def render_instance_list(t: dict, items: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    # items: [(instance_id, label), ...] — two-column grid, back last
    rows = []
    for i in range(0, len(items), 2):
        chunk = items[i:i + 2]
        rows.append([btn_blue(label, f"inst:view:{iid}") for iid, label in chunk])
    rows.append([btn_red(t["btn_back"], "menu:home")])
    return markup(rows)


def render_instance_detail(t: dict, instance_id: int, status: str, can_convert: bool, can_renew: bool = False) -> InlineKeyboardMarkup:
    rows = [[btn_blue("بررسی وضعیت", f"inst:status:{instance_id}")]]
    if status == "running":
        rows.append([btn_blue(t["btn_restart"], f"inst:restart:{instance_id}"),
                     btn_red(t["btn_stop"], f"inst:stop:{instance_id}")])
    elif status == "stopped":
        rows.append([btn_green(t["btn_start"], f"inst:start:{instance_id}")])
    if can_renew:
        rows.append([btn_green("تمدید اشتراک", f"inst:convert:{instance_id}")])
    if can_convert:
        rows.append([btn_green(t["btn_convert"], f"inst:convert:{instance_id}")])
    rows.append([btn_blue(t["btn_logs"], f"inst:logs:{instance_id}")])
    if status != "provisioning":
        rows.append([btn_red(t["btn_delete"], f"inst:delete:{instance_id}")])
    rows.append([btn_red(t["btn_back"], "menu:manage")])
    return markup(rows)


def render_topup_presets(t: dict, amounts: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for i in range(0, len(amounts), 2):
        rows.append([btn_green(f"{int(a):,} تومان", f"topup:amt:{a}") for a in amounts[i:i + 2]])
    rows.append([btn_blue(t["btn_topup_custom"], "topup:custom")])
    rows.append([btn_red(t["btn_back"], "menu:account")])
    return markup(rows)


def render_payment_admin(t: dict, payment_id: int) -> InlineKeyboardMarkup:
    return markup([[
        btn_green(t["btn_approve"], f"payment:approve:{payment_id}"),
        btn_red(t["btn_reject"], f"payment:reject:{payment_id}"),
    ]])


def render_admin(t: dict) -> InlineKeyboardMarkup:
    return markup([
        [btn_blue("کاربران", "admin:users"), btn_blue("ربات‌های کاربران", "admin:bots")],
        [btn_blue("جستجوی کاربر یا ربات", "admin:search"), btn_blue("ارسال همگانی", "bc:home")],
        [btn_blue(t["btn_pending_payments"], "admin:payments")],
        [btn_blue("📊 دعوت‌ها و پورسانت‌ها", "admin:affiliates")],
        [btn_blue("فروش، پلن‌ها و تنظیمات", "admin:settings")],
        [btn_blue("سلامت سرویس‌ها", "admin:health"), btn_blue("راهنمای مینی‌اپ", "admin:webapp")],
        [btn_blue("گزارش عملیات", "admin:audit"), btn_blue("به‌روزرسانی", "admin:stats")],
        [btn_red(t["btn_back"], "menu:home")],
    ])
