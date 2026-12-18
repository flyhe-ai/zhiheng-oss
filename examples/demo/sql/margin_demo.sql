-- Synthetic review example only. Costs and revenue are fictional fields.
SELECT SUM(order_amt - cost_order_pop_amt) / NULLIF(SUM(order_amt), 0) AS margin_rate
FROM dws_ec.dws_trade_order_detail
WHERE order_create_type <> 10 AND order_status IN (12, 13, 14, 21) AND pay_status = 3;
