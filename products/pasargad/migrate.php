<?php
require 'bootstrap.php';
$db = Pasargad\Support\Db::instance();
(new Pasargad\Support\Migrator($db))->migrate();
pasargad_seed_config_defaults();
if (!$db->tableExists('users')) exit(1);
