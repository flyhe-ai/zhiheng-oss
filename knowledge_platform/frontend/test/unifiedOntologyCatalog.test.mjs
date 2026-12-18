import test from 'node:test';
import assert from 'node:assert/strict';
import {unifiedOntologyCatalog,catalogCardMatches} from '../src/ontologyCatalogView.mjs';

const ref={id:'ec_order', label:'电商订单', asset_type:'entity',domain:'trade', physical:{table:'ec.orders'}, definition:{aliases:['订单主表']}};
const live={semantic_id:'biz:demopay_order', name:'示例支付订单',kind:'entity',revision_id:'r1',content_hash:'h1',search_terms:['dwd_ec.dwd_trade_df_demopay_order_detail','示例支付交易明细']};

test('授权生效定义在同一目录优先显示，下线或无权访问时从目录移出',()=>{
  const both=unifiedOntologyCatalog([ref],[live]);
  assert.deepEqual(both.map(x=>x.id),[live.semantic_id,ref.id]);
  assert.equal(both[0].live.revision_id,'r1');
  assert.equal(both[1].live,undefined);
  assert.ok(catalogCardMatches(both[0],'示例支付','entity','all'));
  assert.ok(catalogCardMatches(both[0],'r1','all','all'));
  assert.ok(catalogCardMatches(both[0],'dwd_trade_df_demopay_order_detail','entity','all'));
  assert.ok(catalogCardMatches(both[0],'示例支付交易明细','entity','all'));
  assert.ok(catalogCardMatches(both[1],'ec.orders','entity','trade'));
  assert.ok(catalogCardMatches(both[1],'订单主表','entity','all'));
  assert.deepEqual(unifiedOntologyCatalog([ref],[]).map(x=>x.id),[ref.id]);
});

test('精确语义标识去重并保留参考别名；同名不同标识单独展示',()=>{
  const sameId={...live,semantic_id:ref.id};
  const rows=unifiedOntologyCatalog([ref],[sameId,{...live,name:ref.label}]);
  assert.equal(rows.length,2);
  assert.equal(rows[0].label,sameId.name);
  assert.equal(rows[0].reference,ref);
  assert.ok(catalogCardMatches(rows[0],ref.label,'entity','trade'));
  assert.equal(rows[1].reference,undefined);
  assert.equal(rows[1].domain,undefined);
  assert.ok(!catalogCardMatches(rows[1],'','entity','trade'));
  assert.ok(catalogCardMatches(rows[1],'','entity','unspecified'));
});

test('缺参考模型时仍可展示九类生效项，参考指标仍在分析目录',()=>{
  const revisionKinds=['entity','property','identity','relation','lifecycle','rule','action','metric','dimension'];
  const published=revisionKinds.map(kind=>({...live,kind,semantic_id:'biz:'+kind}));
  const result=unifiedOntologyCatalog([{id:'ec_gmv',asset_type:'metric'}],published);
  assert.equal(result.length,9);
  assert.deepEqual(result.filter(item=>catalogCardMatches(item,'','concept','all')).map(i=>i.id),['biz:rule']);
  assert.equal(unifiedOntologyCatalog(undefined,published).length,9);
  assert.deepEqual(unifiedOntologyCatalog(),[]);
});

test('明确绑定的参考实体沿用原属性、关系来源和业务域；模型版本变化时分开显示',()=>{
  const entity={id:'ec_user',asset_type:'entity',label:'电商用户',domain:'user',
    properties:[{field:'user_id'}],action_ids:['preview-user']};
  const published={kind:'entity',semantic_id:'biz:ec_user',name:'电商用户',revision_id:'rev',
    reference_asset_id:'ec_user',reference_model_hash:'source-version'};
  const [card]=unifiedOntologyCatalog([entity],[published],'source-version');
  assert.equal(card.id,'biz:ec_user');
  assert.equal(card.reference,entity);
  assert.equal(card.domain,'user');
  assert.equal(unifiedOntologyCatalog([entity],[published],'source-version').length,1);
  assert.equal(unifiedOntologyCatalog([entity],[published],'changed').length,2);
  const other={...published,semantic_id:'biz:another_user'};
  assert.equal(unifiedOntologyCatalog([entity],[published,other],'source-version').length,3);
});
