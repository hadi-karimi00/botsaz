<?php
require_once 'src/bootstrap.php';
require_once 'src/schema.php';
if (!db()->query("SHOW TABLES LIKE 'settings'")->fetchColumn()) install_schema(db());
require 'src/loader.php';
cron_key();
