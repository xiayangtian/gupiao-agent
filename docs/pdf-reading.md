# PDF 原文大屏阅读

2026-12-02，已实现，代码已合入本地 main `da4c9df`。本地 main 实施，用户已要求自主完成设计、开发和本地更新。

财报分析页的 PDF 预览与历史记录的 PDF 原文共用浏览器内全屏阅读控制。点击“全屏阅读”后预览占满浏览器内容区，顶部保留报告名称与“退出全屏”。复用原 iframe，不重设 URL、不移动或重建预览节点，保留阅读位置及浏览器 PDF 缩放/翻页控件。

空白预览不可展开。支持退出按钮、页面接收到的 Escape 和路由切换退出；PDF 插件可能独立接管键盘，此时使用顶部退出按钮。展开后限制页面滚动、使工具栏可键盘访问，关闭后恢复入口焦点。窄屏同样占满可用视口。

实施及验证：新增共用 `pdf_viewer.js`，在现有 HTML、CSS、app.js 接入两个入口；验证展开/退出不改变 iframe URL、空预览禁用及焦点恢复，并在实际浏览器核对两个页面与退出后的布局。通过后合入本地 main、同步 README/功能目录并按脚本更新服务。


## 验收结果

- `.venv/bin/python -m pytest tests/unit/test_pdf_viewer_js.py tests/unit/test_analysis_workflow_js.py tests/unit/test_chat_rendering_js.py -q`：108 passed。
- `node --check webapp/static/pdf_viewer.js`、`node --check webapp/static/app.js`、`git diff --check` 通过。CSS 检查工具存在25条原有重复选择器提示，与 HEAD 基线逐项一致，未新增结构问题。
- 实际浏览器：历史记录农业银行2026年一季报从预览展开到1280×720完整视口；财报页农业银行2025年报同样填满视口，URL在展开/退出前后不变。Chrome原生阅读器正文、页码和缩放工具可见，翻到第2/16页后退出再展开仍保留第2页。退出按钮、页面 Escape、焦点恢复、切换路由清理已验证。内置浏览器可核对面板尺寸，PDF正文的视觉验收使用Chrome完成。
- 已核对本项目 PID、命令行与工作目录，运行 `restart.sh -f` 更新服务。`status.sh` 返回健康，PID30605，启动19:49:45晚于前端代码修改19:45:30；刷新后确认两个入口均存在。未推送远端。
