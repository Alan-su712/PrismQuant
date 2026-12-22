# PrismQuant Desktop · Apple Pro Design System (`DESIGN.md`)

> 面向 Windows 11 原生 Avalonia 11 + Skia 渲染管线的 **Apple macOS Sequoia Pro App（Final Cut Pro / Apple Stocks / Linear）** 设计美学规范。所有桌面端视图、工具栏、卡片、数据表与动效均须严格遵守本规范。

---

## 1. 设计哲学（Design Principles）

1. **克制与层次（Restraint & Depth）**：告别高饱和霓虹、粗重外框与大块色块；依靠精细的中性石墨明度阶梯、1px 极细半透明玻璃折射边（`8%–16%` 白色高光）以及呼吸留白建立秩序。
2. **数据绝对主角（Data First, Chrome Recedes）**：工具栏与控件边框永远退居二线，让 K 线、盘口深度、期权链 Greeks、策略指标与实盘盈亏成为唯一视觉焦点。
3. **120fps 物理丝滑，零布局抖动（Fluid Motion, Zero Jitter）**：所有界面过渡、抽屉展开、分段滑块与按压回弹均采用 `RequestAnimationFrame` 驱动的 120fps 阻尼曲线；**严禁对重型滚动/网格页面施加 `TranslateTransform` 水平或垂直位移造成抽动**。
4. **中文与数字排版绝对纯净（Crisp Typography）**：中文与界面标题统一使用清晰无衬线主字体（`MiSans / Microsoft YaHei UI / Segoe UI`），绝不在含中文的 KPI 或段落上叠加 `mono` 防止等宽字体回退锯齿；纯价格、涨跌幅、公式代码严格使用等宽数字右对齐。

---

## 2. 色彩系统（Apple Pro Dark / Light Tokens）

| 语义层 | Token | Dark 色值 | 用途 |
| :--- | :--- | :--- | :--- |
| 窗口底层 | `SurfaceBaseBrush` | `#520B0D12` | 主画布透视亚克力底层 |
| 侧轨与顶栏 | `SurfaceSidebarBrush` | `#6E0D1017` | 42px 顶栏、64px 左侧轨、底部抽屉头 |
| 卡片容器 | `SurfaceCardBrush` | `#66151923` | 标准 Bento 面板卡片 |
| 抬升交互面 | `SurfaceElevatedBrush` | `#84202636` | 悬停态、分段槽滑块、二级卡片 |
| 沉底微槽 | `SurfaceSubtleBrush` | `#4C0E121B` | Segmented Control 底槽、输入框内槽 |
| 纤细折射边 | `BorderSubtleBrush` | `#1EFFFFFF` | 默认 1px 玻璃高光边（克制通透） |
| 悬停折射边 | `BorderHoverBrush` | `#36FFFFFF` | 指针悬停时柔和提亮 |
| 主强调蓝 | `AccentBlueBrush` | `#0A84FF` | Apple System Blue（主按钮、激活态） |
| 语义上涨绿 | `GainBrush` | `#30D158` | Apple System Green（上涨、盈利、运行中） |
| 语义下跌红 | `LossBrush` | `#FF453A` | Apple System Red（下跌、亏损、急停） |
| 语义警示琥珀 | `WarnBrush` | `#FF9F0A` | Apple System Orange（预警、模拟锁） |

---

## 3. 控件美学标准（Component Standards）

1. **工具栏（Toolbar · 38–42px）**：
   - 严禁平铺一排粗边框独立按钮；
   - 同类切换项必须收纳进 **Apple Segmented Control（`Border.apple-seg-track`）**：内部沉底深槽 + `CornerRadius=8` + `Padding=2` + 内部选中项使用纯润圆角高亮块（`Button.apple-seg-active`）与柔和未选项（`Button.apple-seg`），**彻底禁用 FluentAvalonia 原生浅粉蓝 `accent` 类**。
2. **顶栏平衡（Balanced Chrome）**：
   - 品牌 Logo + `PrismQuant` 位于独立叠加层 **100% 物理正居中**，不被左右工具栏宽度差异挤偏；
   - 顶栏不重复放置左侧导航已有的页面切换按钮，保持极致清爽。
3. **圆角与间距（8pt Grid）**：
   - 面板卡片 `CornerRadius=10`，子容器/分段槽 `CornerRadius=8`，按钮/胶囊 `CornerRadius=6`；
   - 面板间距统一 `8px`，卡片内边距 `12px, 10px`。
4. **零留白与信息饱满**：
   - 任意停靠面板不得出现超过 30% 的无意义空黑区域（例如美股 L1 盘口下方必须衔接逐笔成交 Tape 与极速下单票，策略面板下方衔接权益与持仓/风控审计）。

---

## 4. 120fps 动效规范（Motion Choreography）

| 交互场景 | 动效方法 (`MotionEngine`) | 曲线与时长 | 约束 |
| :--- | :--- | :--- | :--- |
| 页面/子模块切换 | `PlayPageEntrance` / `PlayTabCrossFade` | 120fps `CubicEaseOut` 纯透明度溶解 (`0.18 → 1.0`, `165ms`) | **严格零位移 (`Translate=0`)**，杜绝重型网格抽动 |
| 底部抽屉展开/收起 | `PlayDrawerHeight` | 120fps 阻尼缓动高度 (`0 ↔ 230px`, `210ms`) | 伴随平滑淡入，不瞬跳 |
| 分段槽切换反馈 | `PlayTactileSpring` | 120fps 微缩回弹 (`Scale 0.975 → 1.0`, `140ms`) | 不改动按钮背景，零闪烁 |
| 通知中心 / 联想面板 | `RequestAnimationFrame` | 185ms/125ms 渐进展开 + `FrostedGlassCapture` 真毛玻璃 | 严禁 Win32 `PopupRoot` 闪烁 |
| 数据跳动反馈 | `AnimateNumericValue` | 平滑插值滚动数字 | 避免整块控件重绘 |
