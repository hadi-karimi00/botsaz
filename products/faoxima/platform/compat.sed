s/!empty($user\['register'\])/filter_var($user['register'] ?? null, FILTER_VALIDATE_INT) > 0/
s/a\.id_admin = u\.id /a.id_admin = BINARY u.id /g
/^\$Pathfiles = rtrim/c\$Pathfiles = dirname(__DIR__, 2) . '/';
/^require_once 'func.php';/i\chdir(__DIR__);
/^\$ManagePanel = new ManagePanel();/i\chdir(__DIR__);
