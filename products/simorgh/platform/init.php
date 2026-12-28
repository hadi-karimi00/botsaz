<?php
require_once 'src/bootstrap.php';
require_once 'src/schema.php';
if (!db()->query("SHOW TABLES LIKE 'settings'")->fetchColumn()) install_schema(db());
require 'src/loader.php';
if (setting_get('menu_style') === '') setting_set('menu_style', 'inline');
cron_key();
