<?php
// Run in a disposable, empty sim_pg_test database with a staged config.php.
// Replace external transports only. All accounting, callbacks and DB queries are real.
require 'src/bootstrap.php';
if (PHP_SAPI !== 'cli' || cfg('db_name') !== 'sim_pg_test' || cfg('db_host') !== '127.0.0.1') exit(2);
require 'src/schema.php';
install_schema(db());
require 'src/loader.php';

function check_flow($value, $label) {
    if (!$value) throw new RuntimeException($label);
    echo "OK $label\n";
}
function tg_raw($token,$method,$params) {
    global $calls,$rich;
    $calls[]=[$method,$params];
    return ['ok'=>$method!=='sendRichMessage' || $rich,'result'=>['message_id'=>1],'error_code'=>400];
}
function pg_http($method,$path,$body=null,$token=null,$form=false) {
    global $trial,$admin,$timeout,$posts;
    $code=200;
    if ($token !== '') throw new RuntimeException('missing key auth');
    if ($method==='POST') $posts[]=$path;
    if ($path==='/api/user') {
        $trial=$body+['subscription_url'=>'/sub/test'];
        $data=null; $code=0;
    } elseif (str_starts_with($path,'/api/user/')) $data=$trial;
    elseif (str_starts_with($path,'/api/admin-roles?')) $data=['roles'=>[]];
    elseif ($path==='/api/admin-role') $data=['id'=>12];
    elseif (str_starts_with($path,'/api/admins?')) $data=['admins'=>$admin?[$admin]:[]];
    elseif ($path==='/api/admin') {
        $admin=$body+['role'=>['id'=>12,'is_owner'=>false]];
        $data=$admin;
        if ($timeout) $code=0;
    } else throw new RuntimeException($path);
    return ['ok'=>$code===200,'status'=>$code,'data'=>$data,'error'=>'mock failure'];
}
$owner=(int)cfg('admin_id'); $uid=random_int(100000,999999); $staff=$uid+1;
$rich=true; $posts=[]; $admin=null; $timeout=true;
upsert_user($owner,'owner','owner');
upsert_user($uid,'buyer','buyer');
q('UPDATE users SET balance=2000000 WHERE user_id=?',[$uid]);
q("INSERT INTO products(plan,name,price) VALUES (1,'Test',100000)");
$pid=(int)db()->lastInsertId();
check_flow(!buy_with_wallet($uid,$pid)['ok'],'unconfigured store refuses debit');
admin_apply_input('pg_url',$owner,$owner,'panel.example.com',1);
admin_apply_input('pg_key',$owner,$owner,'mock-api-key-12345',2);
admin_apply_input('pg_trial',$owner,$owner,'۲ ۲۰۰ ۶',3);
setting_set('test_enabled','1'); setting_set('test_limit','1');
check_flow(pg_trial_ready(),'owner setup');
show_home($uid,$uid,'buyer');
admin_callback('admin_panel',$owner,$owner,0);
check_flow(count(array_filter($calls,fn($c)=>$c[0]==='sendRichMessage'))===2,'rich dashboards');
$rich=false; show_home($uid,$uid,'buyer');
check_flow(end($calls)[0]==='sendMessage','classic fallback');
check_flow(!create_test_request($uid)['ok'],'trial timeout');
check_flow(create_test_request($uid)['url']==='https://panel.example.com/sub/test','trial recovery');
create_test_request($uid);
check_flow($posts===['/api/user'] && $trial['data_limit']===209715200 && $trial['group_ids']===[2] &&
 abs($trial['expire']-time()-21600)<5 && (int)get_user($uid)['test_count']===1,'one capped user, no admin');
q('UPDATE products SET pg_enabled=1,pg_days=30,pg_data_gb=5,pg_max_users=10,price=100000 WHERE id=?',[$pid]);
$order=buy_with_wallet($uid,$pid)['order_id'];
admin_callback('order_reply_'.$order,$staff,$staff,1);
admin_callback('order_reject_'.$order,$staff,$staff,1);
check_flow(count($posts)===1 && (int)get_user($uid)['balance']===1900000,'no stock delivery or delegate approval');
admin_callback('order_reject_'.$order,$owner,$owner,1);
admin_callback('order_reject_'.$order,$owner,$owner,1);
check_flow((int)get_user($uid)['balance']===2000000,'refund exactly once');
$order=create_card_order($uid,$pid);
check_flow(!pg_create_reseller_for_order($owner,$order)['ok'],'cannot approve before receipt');
check_flow(attach_order_receipt($order,$uid,'fake'),'card receipt');
admin_callback('order_reply_'.$order,$owner,$owner,1);
check_flow(scalar('SELECT status FROM orders WHERE id=?',[$order])==='pg_error','ambiguous create');
check_flow(!reject_order($order,$owner),'cannot refund after unacknowledged creation');
admin_callback('order_reply_'.$order,$owner,$owner,1);
admin_callback('order_reply_'.$order,$owner,$owner,1);
$panel=one('SELECT * FROM panels WHERE order_id=?',[$order]);
check_flow($panel && count(array_keys($posts,'/api/admin'))===1,'only one admin across retries');
check_flow(!str_contains($panel['details'],$admin['password']) && str_contains(pg_panel_details($panel),$admin['password']),'encrypted password recovery');
check_flow($admin['data_limit']===5368709120 && $admin['role_id']===12,'restricted reseller quota');
foreach ($calls as [$method,$params]) {
    if (str_contains($params['text']??'', $admin['password'])) {
        check_flow($params['chat_id']===$uid && $params['protect_content']==='true','private delivery');
        $delivered=true;
    }
}
check_flow(!empty($delivered),'password sent');
