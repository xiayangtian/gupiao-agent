# 智能问答回答富结构展示 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改答案持久化契约的前提下，使智能问答助手回答能安全突出核心结论、比较内容与风险，并在窄屏可读。

**Architecture:** 新增独立的聊天 Markdown 表示模块，使用现有 vendor `markdown-it` 解析 token，仅对明确识别的 Markdown 标题/段落和表格添加固定白名单语义类；原始 `AnswerRun.content` 保持不变。仅聊天助手的历史、流式和完成态路径调用新模块，财报问答面板继续使用原始渲染器；上涨/下跌颜色只来自结构化行情事实，风险使用橙色标签。

**Tech Stack:** 原生 JavaScript、项目 vendor `markdown-it`、现有 CSS tokens、pytest + Node.js 前端测试、browser-goblin。

**Spec:** `docs/superpowers/specs/2026-10-22-chat-rich-answer-presentation-design.md`

## Global Constraints

- `AnswerRun.content` 仍为 Markdown/文本；不迁移历史答案，不持久化渲染 HTML。
- 助手正文中任意模型 HTML/脚本继续安全转义；不得将任意 HTML 插入 DOM。
- 只增强智能问答助手回答；不改变用户消息、非聊天财报问答面板、自动财报分析报告、导出格式、来源/核验/状态契约。
- 结论区块采用中性色视觉强调；股票上涨/正向红色、下跌/负向绿色只应用于本轮可映射的可信结构化行情变化，并同时显示“上涨/下跌”等文字；风险/限制用橙色并带文字标签，颜色不能作为唯一信息。
- 比较内容桌面并列、手机纵向阅读；窄屏页面不得产生横向溢出，表头与数据的可访问关联必须保留。
- 保持直接简答简洁，不为缺失内容生成空区块；不增加依赖，不请求真实 Provider，不包含图片或记忆。
- 变更 CSS 或用户可见界面前，按项目流程使用 `ui-ux-pro-max` 和 `ui-styling`；验收使用真实浏览器 desktop/tablet/mobile，并报告 URL、视口和错误。
- 开始编码前创建全局任务台账条目，并将本方案登记为 `实施中`、记录分支名；在验证、合并和完成等生命周期边界回写实际证据。
- 未通过适用验证不得合入本地 `main`；不得推送远端。合并前检查主工作区的改动，不纳入、覆盖或清理用户文件。

---

## File Map

| File | Responsibility |
| --- | --- |
| `webapp/static/chat_answer_presentation.js` | 新增聊天专用 Markdown 渲染器；识别允许的结论、风险、比较标题/段落，给表格单元格生成响应式标签；不解析或允许模型 HTML。 |
| `webapp/static/index.html` | 在 `app.js` 前加载新模块，沿用项目静态资源版本参数。 |
| `webapp/static/app.js` | 将新渲染器接入聊天助手历史、普通消息、流式内容和完成态；保留 `renderMarkdown` 供非聊天页面使用。 |
| `webapp/static/chat_rendering.js` | 仅在已验证结构化行情变化上附加正/负向文字标签与 CSS 类；不得从自然语言推测方向。 |
| `webapp/static/style.css` | 增加结论/风险/比较和结构化行情语义样式、移动端表格重排及焦点/窄屏布局；沿用现有设计 token。 |
| `tests/unit/test_chat_answer_presentation_js.py` | 新增 Node 驱动的渲染器单测，覆盖语义识别、表格标签及 HTML/URL 安全。 |
| `tests/unit/test_chat_rendering_js.py` | 增加聊天路径接线及结构化行情方向标记回归。 |
| `docs/FEATURE-CATALOG.md` | 仅在功能合入 `main` 后更新对应功能入口、合并短 SHA、关键不变量和验证入口。 |
| `README.md` | 仅在功能合入后同步用户可见的智能问答展示能力说明。 |
| `docs/superpowers/DESIGN-REGISTRY.md` | 按生命周期更新本设计的实施中/已实现状态和实际证据。 |

## Task 1: 新增安全的聊天 Markdown 语义渲染器

**Files:**
- Create: `webapp/static/chat_answer_presentation.js`
- Modify: `webapp/static/index.html`
- Test: `tests/unit/test_chat_answer_presentation_js.py`

**Interfaces:**
- Produces browser global `window.ChatAnswerPresentation.render(markdown: string): string`。
- 在 Node.js 中通过 CommonJS 导出同一 `render` 接口，使用仓库内 `webapp/static/vendor/markdown-it.min.js`，不引入 npm/Python 依赖。
- 输入为 Markdown 字符串；输出为由 markdown-it 和固定语义白名单产生的 HTML 字符串。`html:false`、`linkify:true` 与现有 `renderMarkdown` 一致。

- [ ] **Step 0: 启动已授权的实施生命周期**

用户选择开始实现后、修改任何代码或测试前，创建全局任务台账条目，登记项目、目标和当前状态；同时把 `DESIGN-REGISTRY.md` 本条更新为 `实施中` 并记录 `feat/chat-rich-answer-rendering`。没有用户开始实施确认时停在计划，不执行本步骤。

- [ ] **Step 1: 写渲染器失败测试**

在 `tests/unit/test_chat_answer_presentation_js.py` 添加 `RENDERER_JS` 常量、Node runner 及可执行的 `render(markdown)` 测试 helper，并编写下列用例：

```python
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RENDERER_JS = ROOT / "webapp/static/chat_answer_presentation.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="前端渲染回归测试需要 Node.js")


def _run_node(source: str) -> dict:
    completed = subprocess.run([NODE, "-e", source], cwd=ROOT, check=True, capture_output=True, text=True)
    return json.loads(completed.stdout)


def render(markdown: str) -> str:
    result = _run_node(
        f"const r=require({json.dumps(str(RENDERER_JS))});"
        f"console.log(JSON.stringify({{html:r.render({json.dumps(markdown)})}}));"
    )
    return result["html"]


def test_renderer_wraps_conclusion_and_risk_sections():
    result = render("## 核心判断\n\n维持谨慎观察。\n\n## 风险与限制\n\n披露样本不完整。")
    assert 'chat-answer-section--conclusion' in result
    assert 'chat-answer-section--risk' in result
    assert '核心判断' in result and '维持谨慎观察' in result
    assert '风险与限制' in result and '披露样本不完整' in result


def test_renderer_labels_table_cells_and_marks_comparison():
    result = render("## 对比\n\n| 指标 | 甲公司 | 乙公司 |\n| --- | --- | --- |\n| 毛利率 | 40% | 35% |")
    assert 'chat-answer-section--comparison' in result
    assert 'chat-answer-table--comparison' in result
    assert 'data-label=\"甲公司\"' in result
    assert 'data-label=\"乙公司\"' in result


def test_renderer_keeps_direct_answers_plain_and_escapes_untrusted_html():
    result = render("市盈率是价格与每股收益之比。\n\n<img src=x onerror=alert(1)>")
    assert 'chat-answer-section' not in result
    assert '&lt;img src=x onerror=alert(1)&gt;' in result
    assert '<img src=x' not in result
```

另加 URL 协议用例：渲染 `[恶意](javascript:alert(1))` 时，输出不得含 `href=\"javascript:`；普通引用链接仍应输出正常 `href`。调用实际 vendor markdown-it，不使用仅断言源码字符串的替身。

- [ ] **Step 2: 运行新测试确认失败**

Run: `python3 -m pytest -q tests/unit/test_chat_answer_presentation_js.py`

Expected: FAIL，原因是新模块或接口尚不存在。

- [ ] **Step 3: 实现纯 allowlist token 渲染模块**

实现 UMD/CommonJS 包装；创建 markdown-it renderer 时设置 `html:false`、`linkify:true`。对解析 token 进行白名单分类：

- 结论别名：`核心判断`、`核心结论`、`研究结论`、`综合结论`、`结论`。
- 比较别名：`对比`、`比较`、`同业比较`。
- 风险别名：`反向信号`、`风险`、`风险与限制`、`限制`、`限制与未解事项`、`未知与未解事项`。
- 其他已约定分析标签（如 `关键数据`、`支持证据`、`研究范围与问题`、`子问题与证据`）只作为普通语义组，不误套结论/风险颜色。
- 支持上述标签作为 Markdown 标题，以及单独成段的 `**核心判断：**` / `风险与限制：` 形式；去除首尾空白和可选标题冒号后，只精确匹配白名单。用户文本不能提供 CSS 类名。
- 为识别出的标签组添加 `section` 开/闭 token；标题组在下一个同级或更高级标题前关闭，段落标签组在下一个已识别标签/标题前关闭，末尾组在文档结尾关闭。未识别的普通文本不强制包卡片。
- 对表格 token 为 `th`/`td` 建立 `data-label` 与表头的关联。处于比较语义组，或表头首列为白名单维度词（`指标`、`项目`、`维度`、`科目`、`期间`、`情景`）且至少有两个比较列时，给 table 添加 `chat-answer-table--comparison`；其他表格只添加通用响应式表类。
- 使用固定 `class`/`data-label` 值，不读取原始 HTML attribute；Markdown 原始 HTML保持转义。

- [ ] **Step 4: 加载模块并运行渲染器测试**

在 `index.html` 确认 vendor markdown-it 与 `chat_rendering.js` 已先加载，再加入 `/static/chat_answer_presentation.js?v=__APP_VERSION__`，位置必须早于 `app.js`。运行：

`python3 -m pytest -q tests/unit/test_chat_answer_presentation_js.py`

Expected: 所有安全、标题、段落标签、表格单元关联和普通直答用例通过。

- [ ] **Step 5: 检查语法与补充负向用例**

运行 `node --check webapp/static/chat_answer_presentation.js`，并补测未知标题不获得风险/结论类、无表头或单列表不会误标比较表。Expected: 语法通过，所有分类只来自白名单。

- [ ] **Step 6: 提交 Task 1**

```bash
git add webapp/static/chat_answer_presentation.js webapp/static/index.html tests/unit/test_chat_answer_presentation_js.py
git commit -m "feat(chat): add safe semantic answer renderer"
```

## Task 2: 只接入聊天回答并标注可信行情方向

**Files:**
- Modify: `webapp/static/app.js`
- Modify: `webapp/static/chat_rendering.js`
- Test: `tests/unit/test_chat_rendering_js.py`

**Interfaces:**
- 在 `app.js` 定义 `renderChatAnswerMarkdown(text: string): string`：新模块可用时调用 `ChatAnswerPresentation.render(text)`，否则回退至原有 `renderMarkdown(text)`。
- `renderMarkdown` 和 `appendQa` 保持原行为；用户消息仍走 `escapeHtml`。
- `ChatRendering.renderInlineMarketFacts(run)` 仍只消费现有 `run.facts`；方向样式只作用于由该结构化数据可计算的变化值。

- [ ] **Step 1: 写聊天接线与行情方向失败测试**

在 `tests/unit/test_chat_rendering_js.py` 增加测试：

1. 调用 `appendAssistantRun` 渲染历史/完成态答案时，生成的助手正文包含 `ChatAnswerPresentation.render` 输出。
2. `appendChatMsg(..., 'assistant', ...)` 走聊天 renderer；`appendChatMsg(..., 'user', '<img>')` 仍转义为文本。
3. 流式 `delta` 每次更新通过同一聊天 renderer 更新 `.chat-msg.assistant.streaming`，完成态仍由 `appendAssistantRun` 使用同一 renderer。
4. 非聊天 `appendQa` 与 `renderMarkdown` 不调用 `ChatAnswerPresentation`。
5. `renderInlineMarketFacts` 对结构化序列中正变化输出带“上涨”文字和正向类的元素，对负变化输出带“下跌”文字和负向类，零/缺测不获正负类；把相同词语仅写在模型正文中不得生成方向类。

- [ ] **Step 2: 运行回归测试确认失败**

Run: `python3 -m pytest -q tests/unit/test_chat_rendering_js.py -k 'answer_presentation or market_direction'`

Expected: 新增行为断言失败；既有测试仍可运行。

- [ ] **Step 3: 接入助手历史、普通消息和流式输出**

新增 `renderChatAnswerMarkdown`，并仅在以下智能问答助手路径调用：`appendChatMsg` 的 assistant 分支、恢复/部分答案渲染、`appendAssistantRun`、SSE `delta` 对应的 `assistantEl`。对 SSE 的中间文本用新 renderer 输出；`done` 仍移除临时流式节点并通过 `appendAssistantRun` 最终渲染。保留 `ChatRendering.normalizeAssistantMarkdown` 的先行归一化、旧答案兼容、citation/run 状态/研究步骤插入顺序。不要改 `appendQa`、普通报表 Markdown 和用户消息路径。

- [ ] **Step 4: 为结构化行情变化加标签和方向类**

在 `chat_rendering.js` 已用 Facts 计算相邻期间/上一交易日变化的位置，按数值符号输出固定方向类，并在可见文本中输出“上涨”“下跌”或“持平”；缺少前值、单位/口径不匹配或变化无法计算时使用中性文本和类。不得对单纯的金额、公司名称、摘要文字或模型自由文本做方向分类。保留完整数字、单位、期间及来源信息。

- [ ] **Step 5: 运行聚焦渲染回归**

Run: `python3 -m pytest -q tests/unit/test_chat_answer_presentation_js.py tests/unit/test_chat_rendering_js.py`

Expected: 新模块安全用例、聊天路径隔离、历史/流式/完成态与结构化方向用例通过；若旧测试暴露非聊天渲染改变，修正接线范围，不放宽旧断言。

- [ ] **Step 6: 运行 JS 语法检查并提交 Task 2**

```bash
node --check webapp/static/app.js
node --check webapp/static/chat_rendering.js
git add webapp/static/app.js webapp/static/chat_rendering.js tests/unit/test_chat_rendering_js.py
git commit -m "feat(chat): use rich renderer for assistant answers"
```

## Task 3: 实施响应式视觉层级与浏览器验收

**Files:**
- Modify: `webapp/static/style.css`
- Test: `tests/unit/test_chat_answer_presentation_js.py`（结构输出回归）
- Browser QA: local app at a dedicated localhost port

- [ ] **Step 1: 依据视觉验收先建立浏览器检查清单**

启动 CSS 修改前，应用 `ui-ux-pro-max` 与 `ui-styling` 复核现有设计 token 与聊天容器；核对普通直答、长分析、研究结论、比较表、反向信号/风险、结构化行情表、引用链接和 partial 状态。禁止引入新 CSS 框架/依赖。记录 desktop/tablet/mobile 的关注点：标题层级、对比可读性、页面宽度、键盘焦点、色彩对比与状态文字。

- [ ] **Step 2: 建立可验证的样式失败条件**

扩充渲染器测试以确保核心结论、风险、比较分别输出稳定语义类，方向类同时含可见文字。浏览器样本在 `.chat-history` 内通过实际 `appendAssistantRun` 路径加入，不调用提交问题或真实 Provider；包含以下固定内容：`## 核心判断`、三列表格（指标/两家公司）、`## 风险与限制`、引用链接、上涨/下跌结构化行情值。

- [ ] **Step 3: 实现桌面与移动端样式**

在 `style.css` 的聊天样式区增加局部选择器：

- 核心结论：中性背景/边线和清晰标题层级，不使用股票方向红色代替结论强弱。
- 风险、反向信号、限制：橙色边线/淡色背景、可见文字标签；前景色满足 WCAG AA 正常文本至少 4.5:1，不只用图标/颜色表达。
- 比较：桌面使用清楚的表格/并列结构；窄屏按 `data-label` 将每行重排为纵向字段，保持标签与值对应、引用可聚焦、不产生页面级横向溢出。只有在必要时对无法重排的通用长表使用受限容器宽度，不改变页面宽度。
- 结构化行情方向：上涨使用对比度合格红色，下跌使用对比度合格绿色；“上涨/下跌”文字始终可见，零值/缺值中性。
- 对比小屏布局优先使用现有变量、断点和间距体系；加入 `:focus-visible` 保持可见焦点；不隐藏风险、数据列、表头关系或来源内容。

- [ ] **Step 4: 在隔离端口运行真实浏览器 QA**

从当前 feature worktree 启动本地应用到确认空闲的 localhost 端口；不得重启已指向根工作区的 8000 服务。先 GET `/api/health` 确认测试服务来自本 worktree，再打开聊天页。使用 browser-goblin 对 desktop、tablet、mobile 执行 `browser_qa`；再通过确定性聊天 fixture 验证实际助手 renderer 的 DOM/可访问性树、桌面比较并列、移动端纵向标签值、链接键盘焦点、控制台/页面错误、失败网络请求和 `scrollWidth <= clientWidth`。不发送真实聊天请求，不触发 Provider。

- [ ] **Step 5: 根据发现修复并重跑相关验证**

任何由本次 CSS 或 DOM 结构引入的溢出、焦点不可见、表格表头关联丢失、颜色对比不足、控制台异常或失败请求，均修复后重新跑受影响视口和单测。保留 QA URL、视口和发现记录，不将截图/认证状态/browser artifacts 加入仓库。

- [ ] **Step 6: 运行静态检查并提交 Task 3**

Run: `git diff --check`

Expected: 无空白错误；browser QA 的三个视口均无页面级横向溢出、无由变更引入的控制台或页面错误，实际发现如实记录。

```bash
git add webapp/static/style.css tests/unit/test_chat_answer_presentation_js.py
git commit -m "style(chat): emphasize answer sections responsively"
```

## Task 4: 集成回归、文档证据与本地合并

**Files:**
- Modify after successful local-main merge: `docs/FEATURE-CATALOG.md`
- Modify after successful local-main merge when user-visible wording requires it: `README.md`
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`

- [ ] **Step 1: 运行本次功能的聚焦验证**

Run:

```bash
python3 -m pytest -q \
  tests/unit/test_chat_answer_presentation_js.py \
  tests/unit/test_chat_rendering_js.py \
  tests/unit/test_chat_supplement_ui.py
node --check webapp/static/chat_answer_presentation.js
node --check webapp/static/app.js
node --check webapp/static/chat_rendering.js
git diff --check
```

Expected: 上列聚焦测试和语法/空白检查通过。另执行 browser-qa desktop/tablet/mobile 并保存实际 URL、视口、控制台/页面错误和网络失败结果；不运行真实 Provider 测试。

- [ ] **Step 2: 核对用户工作区和合并目标**

读取 `git status --short`、`git diff --stat` 与 `git diff --cached --stat`，分别检查当前主工作区和 feature worktree。主工作区的既有修改、未跟踪 `data/`、`reports/` 与用户阅读副本不得 stage、覆盖或清理。若无法不触碰这些内容安全合并，停止在已验证 feature 分支并报告阻塞，不强制合并。

- [ ] **Step 3: 将已验证功能合入本地 main**

仅当聚焦测试与浏览器 QA 通过且合并无冲突时，按项目集成流程 fast-forward 合入本地 `main`；不 push 远端。合并后记录实际短 SHA，并重跑上述聚焦测试、JS 语法检查和 `git diff --check`。

- [ ] **Step 4: 更新功能导航与用户说明**

合并后更新 `docs/FEATURE-CATALOG.md` 中智能问答条目，记录实际合并短 SHA、变化目的、Markdown/安全不变量及测试入口。若 README 当前对智能问答输出/使用方式有说明，同步更新对应段落；不在 feature 分支或合并前写入已合入能力说明。

- [ ] **Step 5: 记录真实交付状态**

在 `DESIGN-REGISTRY.md` 中将本条更新为 `已实现`，记录真实合并短 SHA、实际验证命令与结果、browser QA URL/视口及服务状态。若本地 Web 服务已配置且可安全重启，合并验证后自动重启并检查健康状态/最新代码；若未配置、无法安全重启或 health 检查失败，写明原因与当前状态，不得声称新代码已加载。验证通过并合并后删除本地已合并 feature 分支；若 worktree 含用户/忽略数据则保留并按项目流程脱离分支，不删除远端分支。

- [ ] **Step 6: 复核交付证据**

Run: `python3 -m pytest -q tests/unit/test_design_registry.py`

Expected: 设计登记链接与状态契约通过；再用 `git status --short` 确认只保留允许的用户内容/阅读副本，没有 browser artifacts 或测试临时文件。

## 完成判据

- 结论、比较、风险/限制在分析/研究答案中按适用性区分；普通直答不增加空区块或装饰。
- 只有白名单 Markdown 标签及安全解析 token 能生成语义区块；任意 HTML 与脚本不能进入 DOM。
- 历史、流式、完成态助手回答使用同一聊天 renderer；用户消息及非聊天财报问答渲染不变。
- 桌面比较并列、移动纵向阅读；事实表保留可访问标签关联且无页面级横向溢出。
- 股票方向语义仅由可计算的结构化行情事实提供，颜色同时配文字；风险/限制使用带标签的橙色提示。
- 聚焦测试与 browser QA 通过后才合入本地 `main`；功能目录、README（如受影响）、设计台账有真实交付证据。

## 自审

- **设计覆盖：** 安全 Markdown/旧答案（Task 1、2）；结论/比较/风险与空状态（Task 1、3）；可信红绿和橙色文字标签（Task 2、3）；历史/流式/研究答案（Task 2）；直接简答和非聊天范围隔离（Task 2）；响应式、键盘、对比度及溢出（Task 3）；实际浏览器、文档、合并/服务状态（Task 4）。
- **不在本计划：** 图片检索、长期记忆、真实 Provider 请求、自动生成财报报告、导出格式和 API/持久化迁移。
- **接口一致性：** 浏览器与 Node 共用 `ChatAnswerPresentation.render(markdown)`；`renderChatAnswerMarkdown(text)` 负责运行时 fallback；`ChatRendering.renderInlineMarketFacts(run)` 继续接收既有结构化 `run`，不引入自由文本分类。
