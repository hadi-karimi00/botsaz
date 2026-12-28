// Included inside the upstream webapp closure. All actions use its router.
const symbols = {
    panels: 'M3 4h18v13H3z M8 21h8M12 17v4',
    shop: 'M3 10l2-6h14l2 6M4 13v8h16v-8M3 10q3 5 6 0 3 5 6 0 3 5 6 0M10 21v-6h4v6',
    orders: 'M4 7l8-4 8 4v10l-8 4-8-4z M4 7l8 4 8-4M12 11v10M8 5l8 4',
    wallet: 'M20 8H5a2 2 0 010-4h13v4M3 6v12q0 2 2 2h15V8M21 12h-6v4h6z',
    tests: 'M9 3h6M10 3v7L4 19q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8',
    support: 'M3 14v-2a9 9 0 0118 0v5q0 4-7 4M3 12h4v6H5q-2 0-2-2zM21 12h-4v6h4z',
    referral: 'M3 8h18v4H3zM5 12v9h14v-9M12 8v13M12 8C1 8 7-3 12 8M12 8C23 8 17-3 12 8',
    account: 'M16 7a4 4 0 11-8 0 4 4 0 018 0M4 21a8 7 0 0116 0',
    admin: 'M12 2l9 4v5q0 7-9 11Q3 18 3 11V6zM8 12l3 3 5-6',
    adminCoupons: 'M3 5h18v5a2 2 0 000 4v5H3v-5a2 2 0 000-4zM9 15l6-6M9 9h.1M15 15h.1',
    adminFlags: 'M3 7h6m4 0h8M3 17h9m4 0h5M9 7a2 2 0 104 0 2 2 0 10-4 0M12 17a2 2 0 104 0 2 2 0 10-4 0',
    adminRisk: 'M12 3L2 21h20zM12 10v4m0 3v.1',
    adminAudit: 'M5 3h14v18H5zM9 8h6M9 12h6M9 16h3'
};
function glyph(route) {
    const key = ({adminOrders:'orders',adminUsers:'account',adminPanels:'panels',
        adminPackages:'referral',adminTickets:'support'})[route] || route;
    return `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${symbols[key]}"/></svg>`;
}

function shortcuts(items) {
    return `<div class="actions">${items.map(([route,label,sub]) =>
        `<button type="button" class="shortcut" data-go="${route}">
            ${glyph(route)}<b>${esc(label)}</b><small>${esc(sub)}</small>
        </button>`).join('')}</div>`;
}

function dashboard(d) {
    const u = d.user;
    return `<section class="hero balance">
        <div class="identity"><b>سلام، <bdi>${esc(u.first_name || 'دوست عزیز')}</bdi></b>
        <span>${u.is_admin ? 'مدیر' : u.is_representative ? 'نمایندهٔ فعال' : 'حساب کاربری'}</span></div>
        <div class="balance-label">موجودی کیف پول</div>
        <div class="amount"><bdi>${fa(u.wallet)}</bdi> <small>تومان</small></div>
        <div class="balance-tools">
            <button type="button" data-go="wallet">${glyph('wallet')} کیف پول</button>
            <button type="button" data-go="shop">${glyph('shop')} فروشگاه</button>
        </div>
    </section>
    ${u.is_admin ? '<button class="manage" data-go="admin" type="button">'+glyph('admin')+' پنل مدیریت <span>ورود ‹</span></button>' : ''}
    ${d.panels.alerts ? `<button class="manage warning" type="button" data-go="panels">${glyph('adminRisk')}
        ${fa(d.panels.alerts)} پنل نیاز به تمدید دارد <span>بررسی ‹</span></button>` : ''}
    <div class="section-title">حساب نمایندگی</div>
    ${shortcuts([
        ['panels','پنل‌های من',fa(d.panels.count)+' پنل'],
        ['orders','سفارش‌ها',fa(u.orders_count)+' سفارش'],
        ['tests','تست کانفیگ','ساخت کاربر تست'],
        ['support','پشتیبانی',d.tickets.open ? fa(d.tickets.open)+' تیکت باز' : 'ارسال تیکت'],
        ['referral','دعوت دوستان',fa(d.referral.invited)+' دعوت'],
        ['account','حساب من',fa(u.loyalty)+' امتیاز']
    ])}`;
}

function adminActions(d) {
    return `<div class="section-title">ابزارهای مدیریت</div>
        <input id="findAction" type="search" autocomplete="off" aria-label="جستجو در ابزارهای مدیریت" placeholder="جستجو در ابزارهای مدیریت…">
        ${shortcuts([
            ['adminOrders','سفارش‌ها',fa(d.orders.awaiting)+' در انتظار'],
            ['adminUsers','کاربران',fa(d.users)+' کاربر'],
            ['adminPanels','پنل‌ها',fa(d.panels)+' پنل'],
            ['adminPackages','بسته‌ها','مدیریت فروشگاه'],
            ['adminCoupons','کدهای تخفیف',fa(d.coupons.total)+' کد'],
            ['adminTickets','تیکت‌ها',fa(d.tickets.open)+' تیکت باز'],
            ['adminFlags','تنظیمات','فعال‌سازی امکانات'],
            ['adminRisk','نیازمند تمدید',fa(d.risk.length)+' مورد'],
            ['adminAudit','گزارش عملیات','تاریخچهٔ تغییرات']
        ])}
        <p hidden role="status" id="noAction">ابزاری با این نام پیدا نشد.</p>`;
}

document.addEventListener('input', ({target}) => {
    if (target.id !== 'findAction') return;
    const normalize = s => s.replace(/ي/g,'ی').replace(/ك/g,'ک').replace(/[\s\u200c]/g,'');
    const query = normalize(target.value);
    const buttons = target.nextElementSibling.querySelectorAll('.shortcut');
    for (const btn of buttons) btn.hidden = !normalize(btn.textContent).includes(query);
    document.getElementById('noAction').hidden = [...buttons].some(btn => !btn.hidden);
});

function adminStats(d) {
    const metrics = [
        ['adminOrders','کل سفارش',d.orders.total],
        ['adminOrders','در انتظار',d.orders.awaiting],
        ['adminOrders','اجرا شده',d.orders.applied],
        ['adminOrders','ناموفق',d.orders.failed],
        ['adminTickets','تیکت باز',d.tickets.open],
        ['adminCoupons','کد فعال',d.coupons.active]
    ];
    return `<div class="stats metrics">${metrics.map(([route,label,count]) =>
        `<button type="button" class="stat" data-go="${route}"><b>${fa(count)}</b><span>${label}</span></button>`
    ).join('')}</div>`;
}
