s/!empty($user\['register'\])/is_numeric($user['register'] ?? null) \&\& (int) $user['register'] > 0/
s/a\.id_admin = u\.id/a.id_admin COLLATE utf8mb4_unicode_ci = u.id COLLATE utf8mb4_unicode_ci/g
/^\$Pathfiles = rtrim/c\$Pathfiles = dirname(__DIR__, 2) . '/';
/^require_once 'func.php';/i\chdir(__DIR__);
/^\$ManagePanel = new ManagePanel();/i\chdir(__DIR__);
