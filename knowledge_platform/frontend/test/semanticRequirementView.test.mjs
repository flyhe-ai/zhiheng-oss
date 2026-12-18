import test from 'node:test';
import assert from 'node:assert/strict';
import {manualNextSteps} from '../src/semanticRequirementView.ts';

test('可复用需求直接进入下一项人工开发，不显示模型和重复步骤', () => {
  assert.deepEqual(manualNextSteps('reuse', [
    '核对开发依据', '调用 Auto Ontology 与规划模型', '独立样例验证', '登记待审候选',
  ]), []);
});

test('缺少证据时保留人工核查步骤并移除模型前置', () => {
  assert.deepEqual(manualNextSteps('needs_evidence', [
    '核实退款成功时间与渠道覆盖', '配置模型后生成方案', '补齐证据后再开发日汇总',
  ]), ['核实退款成功时间与渠道覆盖', '补齐证据后再开发日汇总']);
});
