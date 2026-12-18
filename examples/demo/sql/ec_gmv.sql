-- Synthetic example. No live query or connection.
CREATE TABLE dws_ec.dws_trade_order_detail (
 order_amt DECIMAL(18,2) COMMENT '商品行金额',
 order_time TIMESTAMP COMMENT '下单时间',
 order_create_type INT COMMENT '订单类型',
 tenant_id STRING COMMENT '租户',
 first_category_id STRING COMMENT '一级分类'
) PARTITIONED BY (data_dt STRING COMMENT '快照日期');
