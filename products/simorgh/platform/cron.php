<?php
require_once 'src/bootstrap.php';
$_GET['key'] = setting_get('cron_key');
require getcwd().'/cron.php';
