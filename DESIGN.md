---
version: alpha
name: PrismQuant
description: 市场分析、量化研究与交易终端共用的视觉标尺。
colors:
  canvas: "#F3F3F3"
  canvas-dark: "#202020"
  navigation: "#F3F3F3"
  navigation-dark: "#202020"
  surface: "#FFFFFF"
  surface-dark: "#272727"
  elevated: "#E8E8E8"
  elevated-dark: "#383838"
  subtle: "#F1F1F1"
  subtle-dark: "#2E2E2E"
  dialog: "#FFFFFF"
  dialog-dark: "#303030"
  popup: "#FFFFFF"
  popup-dark: "#303030"
  divider: "#DEDEDE"
  divider-dark: "#3A3A3A"
  outline-hover: "#808080"
  outline-hover-dark: "#828282"
  outline: "#CDCDCD"
  outline-dark: "#525252"
  text: "#1E1715"
  text-dark: "#EBEEF1"
  secondary: "#484542"
  secondary-dark: "#CACDD1"
  muted: "#616161"
  muted-dark: "#B2B6BA"
  highlight: "#0470E6"
  highlight-dark: "#0088FF"
  primary-hover: "#035FC5"
  primary-down: "#034FAD"
  primary: "#0469DA"
  primary-dark: "#0469DA"
  accent: "#045FC5"
  accent-dark: "#61B5FF"
  selected: "#DFEDFC"
  selected-dark: "#173D60"
  glass-selection: "#94C9FF"
  glass-selection-dark: "#10548A"
  glass-panel-dark: "#202020"
  glass-secondary: "#263445"
  glass-secondary-dark: "#E0E5ED"
  glass-muted: "#344155"
  glass-muted-dark: "#D0D7E1"
  glass-accent: "#004B94"
  glass-accent-dark: "#C2E4FF"
  gain: "#007558"
  gain-dark: "#2ECC9A"
  loss: "#BF2442"
  loss-dark: "#FF6879"
  warn: "#905400"
  warn-dark: "#F6BD65"
  on-primary: "#FFFFFF"
typography:
  micro:
    fontFamily: MiSans
    fontSize: 11px
    fontWeight: 500
    lineHeight: 1.35
  caption:
    fontFamily: MiSans
    fontSize: 12px
    fontWeight: 500
    lineHeight: 1.35
  body:
    fontFamily: MiSans
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: MiSans
    fontSize: 14px
    fontWeight: 500
    lineHeight: 1.4
  heading:
    fontFamily: MiSans
    fontSize: 16px
    fontWeight: 600
    lineHeight: 1.35
  value:
    fontFamily: Cascadia Mono
    fontSize: 20px
    fontWeight: 600
    lineHeight: 1.25
  title:
    fontFamily: MiSans
    fontSize: 24px
    fontWeight: 600
    lineHeight: 1.25
  brand:
    fontFamily: MiSans
    fontSize: 28px
    fontWeight: 600
    lineHeight: 1.2
  hero:
    fontFamily: Cascadia Mono
    fontSize: 32px
    fontWeight: 600
    lineHeight: 1.2
rounded:
  small: 4px
  medium: 6px
  dialog: 10px
spacing:
  fine: 2px
  unit: 4px
  gap: 8px
  inset: 12px
  section: 16px
  group: 24px
  large: 32px
components:
  switch:
    backgroundColor: "{colors.highlight}"
  switch-dark:
    backgroundColor: "{colors.highlight-dark}"
  button-hover:
    backgroundColor: "{colors.primary-hover}"
  button-pressed:
    backgroundColor: "{colors.primary-down}"
  button:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label}"
    padding: "{spacing.inset}"
    rounded: "{rounded.small}"
    height: 32px
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.body}"
    padding: "{spacing.section}"
  field:
    backgroundColor: "{colors.subtle}"
    textColor: "{colors.secondary}"
    typography: "{typography.body}"
    padding: "{spacing.inset}"
    rounded: "{rounded.small}"
    height: 40px
  login:
    backgroundColor: "{colors.dialog}"
    textColor: "{colors.text}"
    typography: "{typography.title}"
    padding: "{spacing.group}"
    rounded: "{rounded.medium}"
  glass-panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.glass-secondary}"
    typography: "{typography.body}"
    rounded: "{rounded.medium}"
  glass-panel-dark:
    backgroundColor: "{colors.glass-panel-dark}"
    textColor: "{colors.glass-secondary-dark}"
    typography: "{typography.body}"
    rounded: "{rounded.medium}"
  glass-caption:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.glass-muted}"
    typography: "{typography.caption}"
  glass-caption-dark:
    backgroundColor: "{colors.glass-panel-dark}"
    textColor: "{colors.glass-muted-dark}"
    typography: "{typography.caption}"
  glass-nav:
    backgroundColor: "{colors.glass-selection}"
    textColor: "{colors.glass-accent}"
    typography: "{typography.label}"
    rounded: "{rounded.medium}"
  glass-nav-dark:
    backgroundColor: "{colors.glass-selection-dark}"
    textColor: "{colors.glass-accent-dark}"
    typography: "{typography.label}"
    rounded: "{rounded.medium}"
  tab:
    backgroundColor: "{colors.selected}"
    textColor: "{colors.accent}"
    typography: "{typography.body}"
    padding: "{spacing.gap}"
    rounded: "{rounded.medium}"
    height: 36px
  price-up:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.gain}"
    typography: "{typography.value}"
    padding: "{spacing.unit}"
  price-down:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.loss}"
    typography: "{typography.value}"
    padding: "{spacing.unit}"
  warning:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.warn}"
    typography: "{typography.caption}"
    padding: "{spacing.gap}"
  metric:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.hero}"
    padding: "{spacing.inset}"
  heading:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    typography: "{typography.heading}"
    padding: "{spacing.inset}"
  unit:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
    typography: "{typography.micro}"
    padding: "{spacing.fine}"
  brand:
    backgroundColor: "{colors.dialog}"
    textColor: "{colors.text}"
    typography: "{typography.brand}"
    padding: "{spacing.large}"
  button-dark:
    backgroundColor: "{colors.primary-dark}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label}"
    padding: "{spacing.inset}"
    rounded: "{rounded.small}"
    height: 32px
  panel-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.text-dark}"
    typography: "{typography.body}"
    padding: "{spacing.section}"
  field-dark:
    backgroundColor: "{colors.subtle-dark}"
    textColor: "{colors.secondary-dark}"
    typography: "{typography.body}"
    padding: "{spacing.inset}"
    rounded: "{rounded.small}"
    height: 40px
  login-dark:
    backgroundColor: "{colors.dialog-dark}"
    textColor: "{colors.text-dark}"
    typography: "{typography.title}"
    padding: "{spacing.group}"
    rounded: "{rounded.medium}"
  tab-dark:
    backgroundColor: "{colors.selected-dark}"
    textColor: "{colors.accent-dark}"
    typography: "{typography.body}"
    padding: "{spacing.gap}"
    rounded: "{rounded.medium}"
    height: 36px
  price-up-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.gain-dark}"
    typography: "{typography.value}"
    padding: "{spacing.unit}"
  price-down-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.loss-dark}"
    typography: "{typography.value}"
    padding: "{spacing.unit}"
  warning-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.warn-dark}"
    typography: "{typography.caption}"
    padding: "{spacing.gap}"
  metric-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.text-dark}"
    typography: "{typography.hero}"
    padding: "{spacing.inset}"
  heading-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.text-dark}"
    typography: "{typography.heading}"
    padding: "{spacing.inset}"
  unit-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.muted-dark}"
    typography: "{typography.micro}"
    padding: "{spacing.fine}"
  brand-dark:
    backgroundColor: "{colors.dialog-dark}"
    textColor: "{colors.text-dark}"
    typography: "{typography.brand}"
    padding: "{spacing.large}"
  workspace:
    backgroundColor: "{colors.canvas}"
  rail:
    backgroundColor: "{colors.navigation}"
  hover:
    backgroundColor: "{colors.elevated}"
  menu:
    backgroundColor: "{colors.popup}"
  separator:
    backgroundColor: "{colors.divider}"
  field-edge:
    backgroundColor: "{colors.outline}"
  field-edge-hover:
    backgroundColor: "{colors.outline-hover}"
  workspace-dark:
    backgroundColor: "{colors.canvas-dark}"
  rail-dark:
    backgroundColor: "{colors.navigation-dark}"
  hover-dark:
    backgroundColor: "{colors.elevated-dark}"
  menu-dark:
    backgroundColor: "{colors.popup-dark}"
  separator-dark:
    backgroundColor: "{colors.divider-dark}"
  field-edge-dark:
    backgroundColor: "{colors.outline-dark}"
  field-edge-hover-dark:
    backgroundColor: "{colors.outline-hover-dark}"
---

# PrismQuant 终端设计规范

## Overview

面向同时观察市场、检验策略和管理风险的用户。进入页面先能找到标的、时间、资金模式和来源，再看到主图或主表，最后才是更多参数。主操作在数据附近，常用操作位置固定。行情、模拟、实盘、授权和进程心跳各自说明。文档头部是跨端令牌，桌面实现见 [界面标尺与主题](desktop-win/PrismQuantDesktop/Services/WorkstationTheme.cs) 和 [原生样式](desktop-win/PrismQuantDesktop/Themes/WorkstationStyles.axaml)。新增或修改界面先执行[设计技能](tools/skills/prismquant-design/SKILL.md)。

| 依据 | 在项目里的取舍 |
| --- | --- |
| [SaltUI 桌面组件](https://github.com/Moriafly/SaltUI/tree/8da6660535bfefcb2443c0382e8607163afe0b7a/ui2/src) | 侧栏、分组、行、图标及页签文字由官方桌面组件绘制，窗口接收点击、键盘及无障碍输入。开关和选择图标按源组件适配。桌面圆角分 4、6、10 三级，列表行最小 32、图标 20、间距 12、左右留 16。|
| [苹果布局](https://developer.apple.com/design/human-interface-guidelines/layout)和[动效](https://developer.apple.com/design/human-interface-guidelines/motion) | 依阅读顺序给信息排序。相关项对齐，次要参数按需展开。反馈可以中断，支持减少动效。 |
| [谷歌布局密度](https://m3.material.io/foundations/layout/grids-spacing/density)和[可用窗口尺寸](https://developer.android.com/develop/ui/compose/layouts/adaptive/use-window-size-classes) | 依据内容可用宽高改变分栏，保留选择、输入和滚动位置。触屏扩大命中区，不能把整张宽表缩到手机宽度。 |
| [微软布局](https://fluent2.microsoft.design/layout)和[动效](https://fluent2.microsoft.design/motion) | 桌面采用 4 步长，同类操作共用尺寸。按下反馈留在控件内部，布局与焦点保持稳定。 |
| [碳设计间距](https://carbondesignsystem.com/elements/spacing/overview/)和[数据表](https://carbondesignsystem.com/components/data-table/usage/) | 密集表格用统一行高和表头、列轴、完整末行。2 只用于微调，分组优先留白。 |
| [协作软件的间距规范](https://atlassian.design/foundations/spacing/)和[令牌](https://atlassian.design/foundations/tokens/) | 以 8 为常规间距，让所有页面引用同名语义值。 |
| [蚂蚁布局](https://ant.design/docs/spec/layout-cn)和[栅格](https://ant.design/components/grid-cn/) | 24 栏描述区域比例，分隔带固定，图表吃掉剩余空间。分屏中的自定义比例与最小可读宽度优先。 |

原生窗口的导航与转场参考[微软导航控件](https://learn.microsoft.com/en-us/windows/apps/design/controls/navigationview)、[标题栏](https://learn.microsoft.com/en-us/windows/apps/design/basics/titlebar-design)和[页面切换](https://learn.microsoft.com/en-us/windows/apps/design/motion/page-transitions)。对照[微软示例库的主窗](https://github.com/microsoft/WinUI-Gallery/blob/main/WinUIGallery/MainWindow.xaml)和[实用工具的引导页](https://github.com/microsoft/PowerToys/blob/main/src/settings-ui/Settings.UI/SettingsXAML/OOBE/Views/OobeShortcutGuide.xaml)，结合苹果的[侧栏](https://developer.apple.com/design/human-interface-guidelines/sidebars)与[首次使用](https://developer.apple.com/design/human-interface-guidelines/onboarding)原则，把常用入口、当前选择与可跳过的演示分开。

## Colors

无后缀为浅色，`-dark` 为深色。桌面按 `WorkstationTheme.Apply` 的画刷名引用，图形绘制用同源 `Tone.Ink`。常规文字在实际底色上的对比度至少 4.5∶1，关键轮廓和大字至少 3∶1。透明和悬停态要按混合后的背景复核。

| 用途 | 令牌 | 规则 |
| --- | --- | --- |
| 画布、导航、面板 | `canvas / navigation / surface` | 只在层次变化时换底色，正文和图表统一铺底。 |
| 表头、浮层与分隔 | `subtle / elevated / dialog / popup / divider / outline / outline-hover` | 分割两个可独立滚动的区域才用细线。 |
| 信息 | `text / secondary / muted` | 主数值、字段名、说明三级。未知显示“—”并注明原因，保留真实的零。 |
| 操作 | `primary / on-primary / accent / selected` | 蓝底白字用于主按钮，链接、焦点和当前项改用文字蓝与选中底。 |
| 行情与风险 | `gain / loss / warn` | 配合正负号、买卖文字、风险状态，按市场约定读涨跌。不得仅凭颜色区分模式。 |

## Typography

中文使用界面字体，桌面默认 `MiSans`，缺字按用户设置与系统回退。数字、代码和时间使用 `FontMono` 的等宽数字。数字旁的中文优先选用当前界面字体。新建绘图控件沿用现有字形解析，禁止写死系统字体。切换后按实际排版的字形检查，控件的字体名称不能单独作为证据。价格、小数和单位右对齐，同一列小数位一致，标题与对应数据列同轴。

| 用途 | 字阶（逻辑像素） |
| --- | --- |
| 短单位、角标 | `Micro` 11，仅用于辅助信息 |
| 标注、正文、表单 | `Caption` 12、`Body` 13、`Label` 14 |
| 分组标题和常规指标 | `Heading` 16、`Value` 20 |
| 对话框标题、品牌和首要数值 | `Title` 24、`Brand` 28、`Hero` 32 |

常规字重 400，操作 500，选中和核心数字 600。每个区域只设一个最高层级。高频刷新不改变列宽，放大文本优先换行、换栏或局部滚动。金额、风险提示、模式、关键操作禁止省略。

## Layout

以可用逻辑像素排版，桌面随系统缩放，网页用样式像素。间距引用 `UiScale` 或等价的样式变量，禁止在页面随意填写间距、字号、圆角或控件尺寸。新增尺度需先写入此处和共享实现，说明使用场景并补验证。分隔线 1、绘图路径、行情坐标、拖动距离和按内容测得的列宽不属于间距。

| 关系 | 间距 |
| --- | --- |
| 紧邻的图标与辅助标记、同组小项 | `Fine` 2、`Unit` 4 |
| 控件之间、单元格内侧 | `Gap` 8、`Inset` 12 |
| 面板内边距、分组、表单上下留白 | `Section` 16、`Group` 24、`Large` 32 |

桌面 24 栏先扣除导航、工具区与间隔。总览主图和持仓占 16 栏，行情与风控占 8 栏。账户指标横贯两列。登录用 11/13 双栏。研究台按主分析与辅助分布拆分。切换页签不改变公共区域高度。表格密度与窗口大小分开管理。

| 可用宽度 | 布局行为 |
| --- | --- |
| 小于 600 | 登录收为单栏，保留小标志、节点和错误位。移动网页用单栏、抽屉与局部滚动，保留风险操作和全部数据入口。 |
| 600 至 839 | 登录展示双栏。网页可放导航轨和一块主内容，详情按需打开。 |
| 840 至 1199 | 网页视内容启用双栏。桌面主窗最小 1160 × 720，使用 56 宽导航轨和临时抽屉。 |
| 1200 至 1599 | 宽屏让主图优先增长。原生窗口从 1280 起可显式展开 184 宽侧栏，留下表格宽度。 |
| 至少 1600 | 侧栏默认展开为 184 宽，图标与名称同行。顶栏给次级工具补文字。标志和名称仍按窗口几何中心对齐，左右区域互不挤压。 |

高度不够先收起次要信息，局部滚动时保留表头和操作。登录最小 320 × 360，短屏允许纵滚。桌面主窗和网页移动视口分开验收。

## Elevation & Depth

终端共用一层窗口材质。行情、交易与研究台按工具区、主图、数据区分组，连续读数共用一块底。设置中同类行共享一块底，展开项不重复套框。只在浮层、抽屉、确认框使用层级阴影和遮罩。不要套卡、发光描边或给每个指标单独画框。品牌波纹仅在登录插图，停稳后不持续刷新。切换浅色时检查表头、坐标轴、提示、图例和表格空态。

## Shapes

主窗工作区两侧留 8，上下留 4。数据面板、设置分组、导航选中背景、登录输入和菜单项用 `Medium` 6，同级数据区留 4 或 8，设置分组留 8 或 12。设置分类栏上下贯通，通用页内容最宽 1280，分隔线从文字列开始，分组用材质区分层级。桌面标准按钮、日期选择器和分段按钮统一用 `Medium` 6，相邻持仓页签留 `Gap` 8。状态点、步骤序号和开关滑块可用圆形。输入框保留 2 像素焦点线。主导航上下接齐标题栏和状态栏，外框无圆角和外边距。主导航和设置分类使用 14 像素文字，各行均无描边，页签点击无外框，键盘聚焦用淡底和色点，横向页签用底线和字色，侧栏用滑动底色和窄条，悬停不能抹掉选中态。悬停与按压只移动字形，切换时图标回弹，关闭动效时直接就位。图表交易两排工具共底，右侧报价和委托分组间隔 8，短窗口收至 4。

## Components

账户栏单行高 32，入口最小宽 88，收起时独占底部一行和 1 像素分隔线。页签用底线标明选择，禁止用漂浮按钮组覆盖表格。工作区达到 1280 × 600 时，研究分类改为左侧列表，持续监看的市场和引擎指标改列在右侧。尺寸不足时改回横排。

桌面命令栏首项只留控件内距，设置组内用留白替代行分隔线，深浅外观统一在设置中切换。总览的市场页签与持仓标题沿同一左边线排列，底部工具栏首项只留按钮内距。持仓区宽度达到 840 且页签与账户摘要能完整显示时，持仓表和权重图分栏，相隔 8。窄窗仍可通过集中度页签查看。底部指数只用指数本身的报价，超过 90 秒或缺少时间时标记时钟。

主窗口字号可选 100%、110%、120%、125%，控件同步缩放，布局断点按缩放后宽度判断。高对比度提高文字对比并使用不透明工作区。主导航与设置分类的点击动效限定在图标区域，遵循减少动效设置。设置分类文字和矢量图标始终使用同一原生绘制层。跨市场看板的地球在 500 毫秒内平滑转过两个经线间隔，同时放大 12% 后复原。

桌面使用 SaltUI 桌面配色。设置分类栏宽 196，主搜索紧凑宽 248、展开宽 320。高亮用于图形，文字与白字实心按钮另用对比度更高的强调色。卡片细线用深色 #1AE1E6EB、浅色 #268C8C8C。弹层圆角 10。开关为 46 × 26，滑动 20，关态底色为 #42E1E6EB、#568C8C8C。开关沿用系统拖动和键盘操作，位移 200 毫秒，关态为空心圆，开态为短竖线，开态底色深浅主题分别为 #BDCDDC 和 #486887，开态标记分别为 #354962 和 #FFFFFF。竖向滚动条的滑块靠视口右边缘，内容间距留在滚动区域内。指标条共用一块底，表格选中行在两侧内缩 4。

桌面发布先用 9.5 版 Gradle 和 25 版 JDK 运行 `desktop-win/salt-ui/build.ps1`，再发布桌面项目。随包的 SaltUI 3.1.0 只接收静态导航文字、图标标识、主题和位置。绘制异常时显示原生按钮，业务操作和急停始终由桌面端处理。


- 亚克力和云母共用窗口底层。以下不透明度按深色、浅色排列，满值为 255。根层 `SurfaceBaseBrush` 为 88、152，侧栏为 12、48，`SurfacePageBrush` 透明。亚克力深度可从 0 调到 100，默认 50，每步 5。仅亚克力模式将根层深、浅色不透明度分别调整为 38 至 138、102 至 202，系统模糊半径保持不变。浅色亚克力工作区叠加不透明度 176 的 `WorkspaceTintBrush`，防止暗背景压低对比度。系统不支持时窗口回退到实色。选择纯色时面板与分组不透明。
- 云母数据面板 `SurfacePanelBrush` 使用 #303030、#FFFFFF，不透明度 112、144。标题条 `SurfaceBarBrush` 使用白色，不透明度 8、108。分组 `SurfaceGroupBrush` 使用白色，不透明度 12、144。
- 工作台面板沿用中圆角，轮廓 `PaneOutlineBrush` 使用同一组半透明细线。面板标题与正文共底，工具区使用 `SurfaceBarBrush`。
- 纯色下根层为 #202020、#F3F3F3，页面为 #202020、#F3F3F3，数据面板为 #272727、#FAFAFA，标题条为 #272727、#FAFAFA，分组为 #272727、#FAFAFA。
- 亚克力数据面板 `SurfacePanelBrush` 使用白色，不透明度为 8、144，标题条为 8、108，设置分组为 12、144，轮廓 `BorderGroupBrush` 透明。常规输入 `SurfaceFieldBrush` 为 66、124，悬停 `SurfaceHoverBrush` 为 24、14，选中 `SurfaceSelectedBrush` 为 96、108。玻璃上的次要文字、注释与强调色分别用 `#E0E5ED / #263445`、`#D0D7E1 / #344155` 与 `#C2E4FF / #004B94`。焦点、弹层和交易确认保留高对比底，监控展开时不得透出下层读数。
- 桌面菜单参考苹果的[弹出按钮](https://developer.apple.com/design/human-interface-guidelines/pop-up-buttons)、[材质](https://developer.apple.com/design/human-interface-guidelines/materials)和[动效](https://developer.apple.com/design/human-interface-guidelines/motion)。菜单外圆角 10，选项行两侧各留 4（`MenuInset`），勾选图标独立占位，当前项与悬停用单层浅底，键盘焦点与按下用强调底色。弹出时在 210 毫秒内从 96% 展开至原尺寸，内容不透明度从 65% 到 100%，系统窗口尺寸保持不变。减少动效时直接呈现最终状态。
- 桌面弹层使用系统亚克力，`SurfacePopupGlassBrush` 深浅色不透明度为 128、158。日期输入复用该底色。进度条底轨 `MeterTrackBrush` 使用次要文字色，不透明度 48，填充和底轨等高，端点使用 `Small` 4。标题栏下不显示全局加载条。
- 关于页横幅左侧为产品与平台名，右侧为玻璃棱镜和折射光。版本信息紧邻横幅，版本和构建时间取自当前程序集。入口按应用信息、外部资源纵向分组，更新表单按需展开。页脚的 SaltUI 源码链接与版权行紧贴。更多在设置内容区内打开，按运行组件、系统、设备和操作分组，隐匿时关闭并禁用详情，提供返回入口。环境检测仅展示运行版本、窗口实际材质及本次同会话的只读节点检查，禁止输出配置路径或凭据。

- 产品标志固定使用 `UiFactory.MakePrismLogo`。保留原始 `SquircleOuter` 连续曲率超椭圆、深色底、蓝色细描边和三面棱镜。禁止拆掉外框、换成普通圆角矩形或把桌面快捷方式箭头画进图标。登录大标志 96，单栏 32，居中标题栏 24，均为等比矢量。登录在品牌名下展示 `Lumen OS 2.0` 和程序集版本，统一取自 `UiFactory.ProductLine`。
- 登录默认 768 × 480，表单最大宽 320。用户名、密码、显示密码、记住用户名、登录和就地错误。节点与锁屏语义以服务器响应为准，禁止虚设验证项。窄窗不挤压输入区。
- 标题栏 48，页面工具栏最小 44，普通表单 40，页签 36，常用按钮 32，密集表行 28，复选框最小 24。触屏主要操作命中范围至少 48 × 48。固定工具在不同页面对齐。
- 搜索和筛选使用 `UiFactory.MakeSearch`。左侧放大镜，右侧空闲时显示快捷键，有内容时显示清除键。常规高度 32，密集工具栏 28，命令面板 40，圆角 6。`SearchSurface` 常态、悬停和聚焦均不描边，禁用系统底边高亮。聚焦时用底色与放大镜变色提示。聚焦不改变布局，清除后保留焦点。中文输入法、键盘选项和主动查询必须可用。
- 首次设置和使用引导共用 `GuideFrame`。左侧只呈现当前决策，右侧使用可操作的本地样例，底部保留前进、返回与步骤导航。首次设置的底部操作组居中，进入和离开欢迎动画时平滑移位，字体声明仅展示当前选择。保护设置须经服务端回读。预览不改变权限。
- 最大化时用当前屏幕的工作区裁定内容边缘。大屏模式使用完整屏幕，退出恢复进入前的窗口状态。
- 工具按钮的弹层与按钮间隔 4，长列表的滚动区域延伸到弹层右缘。新闻标题只在请求翻译后发送给 Google 翻译，译文与来源标识一起显示。
- 首次设置先选语言。市场和券商选择只决定初始页面与连接设置入口，不授予交易权限。项目声明与免责声明在保存前展示。欢迎词按笔画长度渐进绘制，减少动效时直接显示终帧，复看不写偏好。
- 创意工坊使用设置分组和本地行情缓存。安装前列出模组来源与只读范围，安装后默认停用，卸载时说明保留原文件。模组不得执行脚本或访问账户。
- 参考[盈透桌面图表工作区](https://www.interactivebrokers.com/campus/trading-lessons/ibkr-desktop-introduction-to-charts/)的自选、图表与委托分区。交易页主图中列有 600 可用宽度时，自选独占左列。空间不足时底部持仓向左延伸。用明度和留白区分面板，分隔条保留拖动热区，默认不画横竖线。面板与渠道按钮的内外圆角共用 `UiScale.Medium`，用父容器裁切。设置页仅在编辑或提示异常时保留底部操作区。
- 主图优先于辅助图。表头和数值共用列轴，空表有状态，有数据时末行完整可达。一级报价不虚构多档。深度、价格时点和单位跟随渠道与产品，行情源不得代替账户来源。
- 资金授权、急停、解锁、下单和高风险更改保持显式确认。账户、模式、交易标的和方向应可辨。实盘授权和引擎运行证据分列。锁屏和隐匿立即停止数字绘制，不能用动画推迟保护。
- 登录、引导保存、页面请求和图表共用 `ActivityIndicator`，参考[五柱波形节奏](https://github.com/tobiasahlin/SpinKit)。手动刷新立即反馈，自动进入等待超过 160 毫秒再显示，定时轮询不打断阅读。结束、离树时停止，减少动效时保留静态状态。
- 按下约 90 毫秒，释放 210，页面上移 8 并在 290 毫秒内淡入，页签内容横移最多 8，时长 240 毫秒，指示线 270，导航指示 245，数值移入 320。切换页面与功能时，页面和页签首帧不透明度 90%，前八个可见分组以 92% 不透明度上移 4，时长 230 毫秒，依次错开 32 毫秒，最多延后 96 毫秒。展开箭头旋转 210 毫秒。轮询不得重播分组入场。只移动变化位，立即提交实际读数，不生成中间价格。高频表格保持静止。登录波纹只入场一次。复用 `MotionEngine` 和帧回调。切页、连续点击、离树和减少动效必须能安全结束。参考[数字过渡](https://github.com/barvian/number-flow)与[图标反馈](https://github.com/pqoqubbw/icons)，原生客户端直接绘制。
- 网页同步根节点主题和配色元数据，跨标签页用存储事件同步。可跳到主内容，键盘焦点可见，固定滚动条占位，表格局部滚动。仅首屏以下的重内容按需渲染并预留尺寸。逐项列出过渡属性，响应 `prefers-reduced-motion`。清空节点用 `replaceChildren()`，保持原数据集合不变。

## Do's and Don'ts

1. 改动前读本文和技能，核对既有控件、数据含义、深浅色及初始截图。保留原有输入和安全门槛。
2. 复用标尺和动态画刷，图表手绘颜色与界面共源。不要从其他系统照搬第二套色表、栅格、字号或动效时长。
3. 每次修改后实际渲染。检查正常、空态、错误和快速切换，逐张看首末行、文字裁切、对齐、留白、焦点和图表权重。发现问题就修并用同样数据重新截图。检查命令、尺寸和交付要求见[技能](tools/skills/prismquant-design/SKILL.md)。
