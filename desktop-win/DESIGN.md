# 桌面界面

以[仓库根目录设计规范](../DESIGN.md)为唯一标尺。开发前先读该文件与[视觉检查技能](../tools/skills/prismquant-design/SKILL.md)。

- [界面标尺与调色](PrismQuantDesktop/Services/WorkstationTheme.cs)提供逻辑尺寸、画刷和绘图颜色。
- [公共控件样式](PrismQuantDesktop/Themes/WorkstationStyles.axaml)和[控件工厂](PrismQuantDesktop/Services/UiFactory.cs)负责模板、排版和焦点。
- [动效引擎](PrismQuantDesktop/Services/MotionEngine.cs)处理过渡、中断与减少动效。
- [离线视觉验收](../tests/desktop-terminal/VisualChecks.cs)用独立目录、内存响应和原生窗口生成截图。

页面变更须按技能实际渲染。保留窗口缩放、侧栏收展、键盘导航、隐匿与锁屏。
