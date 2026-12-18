import test from 'node:test';
import assert from 'node:assert/strict';
import {gmvTimeViews} from '../src/gmvTimeViews.ts';

const base={id:'ec_gmv',business_status:'approved',aggregation:'sum',table:'dws_ec.dws_trade_order_detail',
  measure:'order_amt',event_time:'order_time',partition_column:'data_dt',filters:['order_create_type <> 10']};
const today={id:'mgi_fa0938ec3d255413c58f691061da5b6d',label:'当日GMV',directory_only:true,origin:'metabase_card',business_status:'approved',
  tables:['demo_channel.t_order_info'],measure:'SUM(order_fee)',content_hash:'25534e9b0270d8e51e5ed2b50183c990d2f1de8c5b3b5133db18938acbc4d959',
  evidence:[{path:'card-9003.json',locator:'dataset_query',sha256:'aab9d671d1f29407046dd9c497c2effd8fe37a13ed9e012e3ae43cb6bbb792dc'}],
  source_sql:'select\nsum(order_fee) as order_fee\nfrom demo_channel.t_order_info\nwhere order_time >= substr(now(),1,10)\nand root_order_no is null\nand enable = 1'};

test('只展示当前目录可见且已上架的报表，用上架版本的金额和条件解释时间视图',()=>{
  const [group]=gmvTimeViews([base,{...today,source_changed:true,label:'当日营业概况'}]);
  assert.equal(group.family,'order_fee');
  assert.match(group.scope,/SUM\(order_fee\)/);
  assert.match(group.scope,/root_order_no is null AND enable = 1/);
  assert.deepEqual(group.reports.map(r=>[r.label,r.perspective,r.source_changed]),[['当日营业概况','当日汇总',true]]);
  assert.deepEqual(gmvTimeViews([base]),[]);
  assert.deepEqual(gmvTimeViews([today]),[]);
  assert.deepEqual(gmvTimeViews([base,{...today,business_status:'pending'}]),[]);
});

test('新版来源须重核，另一来源的同名同编号卡不继承核对结论',()=>{
  const newEvidence=[{...today.evidence[0],sha256:'f'.repeat(64)}];
  const [changed]=gmvTimeViews([base,{...today,evidence:newEvidence,content_hash:'new'}]);
  assert.equal(changed.family,'unreviewed');
  assert.doesNotMatch(changed.scope,/order_fee/);
  assert.deepEqual(gmvTimeViews([base,{...today,id:'another-source',evidence:newEvidence}]),[]);
  const [newBase]=gmvTimeViews([{...base,filters:[]},today]);
  assert.equal(newBase.comparison,'基础口径待重新比对');
});

test('日分布单列商品行口径，小时对照与当日汇总共用订单口径',()=>{
  const daily={...today,id:'mgi_c181b8321bf94878dad319fa673475c5',label:'电商GMV日分布情况',
    tables:[base.table],measure:'SUM(b.num)',source_sql:'SELECT SUM(b.num) FROM (SELECT SUM(CAST(order_amt AS DOUBLE)) AS num FROM dws_ec.dws_trade_order_detail) b',
    content_hash:'f2b16f969f00499b87e085c412476abafcb709286c90627ae4e0600e70b1b4ba',
    evidence:[{path:'card-9001.json',locator:'dataset_query',sha256:'1e0dd003c7e9c2ea4d25826f852545dc290815d807a1bb89d4a3947212737155'}]};
  const hourly={...today,id:'mgi_f506b6c4d5648a3bb34e01d338875787',label:'分小时GMV',
    source_sql:"select case when date(order_time) = date(now()) then '今日' else '昨日' end as data_day\n,hour(order_time) as hour\n,sum(order_fee) as order_fee\nfrom demo_channel.t_order_info\nwhere order_time >= substr(DATE_SUB(now(),INTERVAL 1 DAY),1,10)\nand root_order_no is null\nand enable = 1\ngroup by 1,2",
    content_hash:'bdf6e6fe3087ca75e902b379b53b11627a9f0a59de3c09d4325dbf7a680d68b9',
    evidence:[{path:'card-9002.json',locator:'dataset_query',sha256:'a1fb36fd1abef73aa6552d44ccce4fc27219ab72931029633c2b1d2de896d9c8'}]};
  const groups=gmvTimeViews([today,hourly,daily,base]);
  assert.deepEqual(groups.map(group=>group.family),['line_amount','order_fee']);
  assert.equal(groups[0].comparison,'订单范围有差异');
  assert.match(groups[0].scope,/order_amt/);
  assert.deepEqual(groups.map(group=>group.reports.map(r=>r.perspective)),[['按月对照每日金额'],['分小时对照','当日汇总']]);
  assert.equal(gmvTimeViews([base,{...daily,source_sql:''}])[0].family,'unreviewed');
});
