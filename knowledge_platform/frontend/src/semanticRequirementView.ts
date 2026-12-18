export function manualNextSteps(status: string, steps: string[] = []): string[] {
  if (status === 'reuse') return [];
  return steps.filter(step => !/auto ontology|规划模型|调用模型|配置模型|模型生成/i.test(step));
}
