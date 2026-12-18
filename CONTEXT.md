# 知衡演示域
商品、订单、支付和退款组成示例交易流程。演示环境的审核状态只用于验证流程。

**示例渠道 Root Order**: 用户在商城创建的根订单，发生在 示例渠道 履约拆分之前。
**示例渠道 Child Order**: 示例渠道 根据供应链拆分结果形成的履约子订单。
**Supply-Chain Root Order**: 供应链系统为 示例渠道 提交创建的根订单。
**Supply-Chain Child Order**: 供应链根订单按供应商、仓库或配送拆出的子订单。
**Supplier Root Order**: 供应链系统向最终供应商提交的根订单。
**Supplier Child Order**: 最终供应商在其根订单下产生的子订单。
