"""Bounded, local evidence selection. Unknown assets are never called absent."""
import re


def assess(requirement, catalog, source_tables, excluded_tables, allowed_tables):
    text=requirement.casefold()
    metrics=catalog['items']
    gmv=next(m for m in metrics if m['id']=='ec_gmv')
    result={'status':'unsupported','selected_metric':None,'match_basis':'bounded_rules',
            'gaps':[],'next_steps':[],'evidence':[],
            'source_tables':source_tables,'excluded_tables':excluded_tables,
            'model_calls':0,'warehouse_queries':0,'graph_writes':0,
            'retrieval_origin':'local_versioned_definitions',
            'scope':'受控本地规则与版本证据检索；未执行语义向量召回、线上表探查或自动接入'}
    if 'gmv' in text or '成交额' in text or '商品成交金额' in text:
        result.update(status='ready',selected_metric=gmv,evidence=gmv['evidence'],
                      next_steps=['核对开发依据','人工确认对象、字段和关系','独立样例验证','受控真实只读对账','登记待审候选'])
    else:
        result['gaps']=[{'code':'unsupported_requirement','message':'当前开发器仅支持电商原始 GMV 日汇总；该需求不能套用 GMV。'}]
        result['next_steps']=['确认业务对象与指标定义','查找数据来源、字段及证据','完成对应开发与验证契约后再生成']
        if re.search(r'(?:抽取|解析).*本体',text):
            result.update(status='ontology_ready',gaps=[],next_steps=['核对DWD/DWS元数据范围',
                '人工整理对象、属性和关系；需要时再生成候选草稿','校验来源与结构后登记待审；不生成指标SQL'])
    def block(status,code,message,steps,**details):
        result.update(status=status,gaps=[{'code':code,'message':message,**details}],next_steps=steps)
    if re.search(r'净\s*gmv|净成交额|仅已支付|只算支付|支付成功gmv|(?<!不)扣(?:除)?退款',text):
        block('needs_confirmation','metric_definition_change','需求涉及现有 GMV 口径变更，需要先澄清并确认。',
              ['展示原口径与新要求的差异','确认金额、退款和支付范围及下游影响','业务确认后建立新版本及验证基准'])
    elif re.search(r'退款金额|成功退款|退款成功',text):
        refund=next(m for m in metrics if m['id']=='ec_refund_amount')
        result.update(selected_metric=refund,evidence=refund['evidence'])
        block('needs_evidence','refund_success_time_unverified','成功退款流水金额口径已选；退款成功时间与渠道覆盖待核实，refund_time 是申请时间。',
              ['核实退款成功时间与渠道覆盖','保留逐笔退款粒度并验证有效成功状态','补齐证据后再开发日汇总'])
    elif re.search(r'类目|品类|按商品|每个商品|按用户|每个用户|用户数|订单量|订单数|毛利|转化率|渠道|店铺|租户',text):
        result['selected_metric']=None
        block('needs_evidence' if 'gmv' in text else 'unsupported','dimension_mapping_unverified' if 'gmv' in text else 'unsupported_requirement',
              '该需求超出原始 GMV 单表日汇总范围；维度映射、关联基数或新指标尚未验证。',
              ['确认对象、指标及统计粒度','核实维度映射与关联是否重复计款','补齐对应 SQL 与独立验收契约'])
    # Chinese characters are Unicode word characters: \b misses “使用dws_ec…”.
    mentioned={'ec:'+name for name in re.findall(r'(?<![a-z0-9_])((?:dwd_ec|dws_ec|dim_ec|ods_[a-z0-9_]+)\.[a-z_][a-z0-9_]*)(?![a-z0-9_])',text)}
    unknown=sorted((set(source_tables)|mentioned)-allowed_tables-set(excluded_tables))
    excluded_requested=sorted(mentioned&set(excluded_tables))
    if excluded_requested:
        result.update(selected_metric=None,evidence=[])
        block('needs_evidence','excluded_source_requested','需求引用已排除来源；须核实替代来源、身份、去重与时间，不直接生成SQL。',
              ['移除已排除表','核实允许的DWD/DWS替代来源及业务证据','确认后再开发和独立验收'],assets=excluded_requested)
    elif unknown:
        result.update(selected_metric=None,evidence=[])
        block('needs_discovery','unregistered_asset','所选表尚未登记为本开发器的受控来源，不能据此判断线上表不存在。',
              ['先查目录及已有 SQL，核实物理表是否存在','表已存在：补元数据、字段及版本证据',
               '源系统有数据：设计 ODS 接入及 DWD/DWS 加工','源系统也未采集：形成采集需求并暂停生成'],
              assets=unknown,physical_existence='unknown')
    elif re.search(r'底层表.*(?:没有|缺失)|缺表|未接入|源系统.*没有|没有采集|不存在|找不到表',text):
        block('needs_discovery','source_availability_unknown','需求声明数据缺口；源系统及数仓可用性尚未核实。',
              ['核实已有目录和 SQL','核实源系统是否采集所需数据','有来源则规划 ODS → DWD → DWS；无来源则形成采集需求'],
              physical_existence='unknown')
    elif not set(source_tables)-set(excluded_tables) or 'ec:dws_ec.dws_trade_order_detail' in excluded_tables:
        block('needs_evidence','required_source_excluded','GMV 主计算来源被排除，不能生成该查询。',['恢复允许的来源范围或重新确认开发范围'])
    result['basis']=[]
    metric=result['selected_metric']
    if metric:
        result['basis']=[{'label':label,'value':value} for label,value in [
            ('指标',metric['label']),('业务对象',metric['entity']),('来源表',metric['table']),
            ('粒度','订单商品行；实际唯一性待核实' if metric['id']=='ec_gmv' else '逐笔退款流水；渠道覆盖待核实'),
            ('金额/计量字段',metric['measure']),('业务时间',metric['event_time']),
            ('快照分区',metric['partition_column']),('过滤规则','；'.join(metric['filters'])),
            ('单位',metric['unit']),('审核状态',metric['business_status'])]]
    return result
