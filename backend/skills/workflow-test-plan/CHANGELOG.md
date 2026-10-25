# CHANGELOG

## 1.2.0 (2026-10-25)
- 编译 TestSpec 时接收冻结检查计划中依赖页面证据的检测规则：authorized_actions 覆盖规则触发动作，规则前置条件写入 preconditions。
- 明确规则不进入 TestSpec 断言或场景，不得为规则改写用户目标断言。

## 1.1.0 (2026-10-24)
- 按 TestSpec/Assertion 契约重写：边界、定位器规则、分步完成标准、反模式、输出清单。
- 新增 references/assertion-selection.md 与 examples/good-testspec.md。
