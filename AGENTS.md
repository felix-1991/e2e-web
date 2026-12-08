# Repository Engineering & Parity Guidelines (`e2e-web`)

本文档定义 `e2e-web` 的定位、与上游 `../e2e`（Node.js）比对时的明确排除范围，以及代码架构约束。每次与上游对照或新增功能前均应先遵守本规范。

## 1. 明确非目标（与上游 `../e2e` 比对时的排除项）

以下能力仅服务于上游商业化托管服务或 Node.js 运行时，**不在 `e2e-web` 支持范围内，后续全量比对扫描时应直接跳过，不得重新引入**：

1. **云端/商业托管浏览器供应商与租约治理**：
   - 上游 `packages/web/src/sweep.ts`（孤儿租约批量清扫 `releaseEach` / `SweepOutcome`）、`leases.ts` 商业租约池生命周期与计费回收机制。
   - 云端租约扩展能力（如租约自带远端容器下载读取 `remote_dir`/`remote_read` 自动透传、云端服务端录屏 `record` 回调自动接管）。
   - 各商业云浏览器厂商独立适配包（如 Browserbase、Steel、Kernel、Browserless 等）。
   - 说明：本 SDK 仅聚焦**本地 Playwright 浏览器**与**通用 CDP 连接**（`cdp_url` / 宿主自定义上下文连接）。
2. **非同步 Python SDK 职责的宿主/平台层**：
   - Node.js 测试运行器、用例发现/调度器、CLI 入口与交互式 Reporter UI。
   - 移动端引擎（iOS / Android）、商业云报告上传与 MCP 调试服务。

## 2. Pythonic 风格与模块化架构规范

- **Pythonic API**：统一使用 `snake_case`、秒（`float`）作为超时单位、`dataclass`、清晰的 `E2EError` 错误码与可读诊断。
- **拒绝大文件与超长函数**：
  - 按单一职责拆分子模块，禁止堆积超大单文件（单个 Python 模块控制在 **≤ 480 行**）。
  - 避免冗长过程式函数，保持函数短小清晰（单个函数控制在 **≤ 65 行**）。
  - 拆分重构时通过顶层模块与 `__init__.py` 保持公开 API 100% 向后兼容。

## 3. 验证基线

- 常规单元测试：`.venv/bin/pytest -q -m "not browser"`
- 全量真实 Chromium/CDP 回归：`E2E_WEB_BROWSER_TESTS=1 .venv/bin/pytest -q`
- 静态检查：确保所有 `src/e2e_web/*.py` 无未定义符号、无超限文件与超长函数。
