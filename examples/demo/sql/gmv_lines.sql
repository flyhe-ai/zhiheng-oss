-- Synthetic candidate for comparison only. Not the trial template.
SELECT SUM(order_amt) AS gmv
FROM dwd_ec.dwd_trade_df_order_sku_detail
WHERE order_create_type <> 10 AND pay_status = 3;
