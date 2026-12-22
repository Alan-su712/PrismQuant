#!/usr/bin/env python3
"""
PrismQuant 桌面端 8 国语言外置资源包构建器。
数据源：
1. Web 看板现有 1,323 条人工多语言资产（i18n.js zh-CN + en_backend_rules.json + ja/ko/de/fr/es.json）
2. 桌面端既有精确英译（LocaleService.ExactDict + LocaleDictionary.ExtraExact）
3. 本文件内精编的专业金融术语表（完整覆盖 LivePositionsView / MarketTerminalView /
   QuantEngineView / AlphaForgeRigorPanel / EngineDockDrawer / TilingWorkspaceHost /
   FirstRunSetupWindow / MainWindow 全部新增界面 × 7 目标语言）

输出至 desktop-win/PrismQuantDesktop/Assets/Locales/{zh-TW,en-US,ja-JP,ko-KR,de-DE,fr-FR,es-ES}.json
（纯 Content 外置按需懒加载，零 DLL 膨胀）
"""
from __future__ import annotations

import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "quant_system" / "dashboard"
WEB_LOCALES = WEB_DIR / "locales"
DESKTOP_DIR = ROOT / "desktop-win" / "PrismQuantDesktop"
OUT_DIR = DESKTOP_DIR / "Assets" / "Locales"

LANG_ORDER = ["en-US", "zh-TW", "ja-JP", "ko-KR", "de-DE", "fr-FR", "es-ES"]
WEB_LANG_MAP = {
    "ja-JP": "ja",
    "ko-KR": "ko",
    "de-DE": "de",
    "fr-FR": "fr",
    "es-ES": "es",
}

# 额外台湾繁体高频金融用语修正（叠加在 en_backend_rules.json 的 zhtw_phrases + s2t 之上）
EXTRA_ZHTW_PHRASES: list[tuple[str, str]] = [
    ("账户", "帳戶"), ("帐户", "帳戶"), ("软件", "軟體"), ("默认", "預設"),
    ("设置", "設定"), ("数据", "資料"), ("缓存", "快取"), ("刷新", "重新整理"),
    ("委托", "委託"), ("模拟", "模擬"), ("信息", "資訊"), ("搜索", "搜尋"),
    ("支持", "支援"), ("内存", "記憶體"), ("网络", "網路"), ("日志", "日誌"),
    ("点击", "點擊"), ("窗口", "視窗"), ("链接", "連結"), ("在线", "線上"),
    ("离线", "離線"), ("盈利", "獲利"), ("亏损", "虧損"), ("自选", "自選"),
    ("券商", "券商"), ("仓位", "倉位"), ("持仓", "持倉"), ("实时", "即時"),
    ("买入", "買入"), ("卖出", "賣出"), ("做多", "做多"), ("做空", "做空"),
    ("杠杆", "槓桿"), ("滑点", "滑價"), ("回测", "回測"), ("盘口", "盤口"),
    ("成交", "成交"), ("净值", "淨值"), ("止损", "止損"), ("止盈", "止盈"),
    ("风控", "風控"), ("预警", "預警"), ("告警", "告警"), ("熔断", "熔斷"),
    ("急停", "急停"), ("隐私", "隱私"), ("隐匿", "隱藏"), ("同步", "同步"),
    ("重置", "重設"), ("加载", "載入"), ("拉取", "取得"), ("过滤", "篩選"),
    ("终端", "終端"), ("引擎", "引擎"), ("科研", "研究"), ("总览", "總覽"),
    ("实盘", "實盤"), ("作战墙", "作戰牆"), ("板块", "板塊"), ("预测", "預測"),
    ("合约", "合約"), ("下单", "下單"), ("启动", "啟動"), ("停止", "停止"),
    ("确认", "確認"), ("取消", "取消"), ("重试", "重試"), ("保存", "儲存"),
    ("切换", "切換"), ("收起", "收合"), ("展开", "展開"), ("最大化", "最大化"),
    ("还原", "還原"), ("关闭", "關閉"), ("拆分", "分割"), ("布局", "版面"),
    ("外观", "外觀"), ("语言", "語言"), ("界面", "介面"), ("组件", "元件"),
    ("文件", "檔案"), ("目录", "目錄"), ("进程", "程序"), ("线程", "執行緒"),
    ("用户", "使用者"), ("密码", "密碼"), ("管理员", "管理員"), ("权限", "權限"),
    ("授权", "授權"), ("凭据", "憑證"), ("密钥", "金鑰"), ("金库", "金庫"),
    ("标普", "標普"), ("纳指", "那指"), ("英伟达", "輝達"), ("亚马逊", "亞馬遜"),
    ("谷歌", "Google"), ("苹果", "蘋果"), ("微软", "微軟"), ("特斯拉", "特斯拉"),
    ("以太坊", "以太坊"), ("比特币", "比特幣"), ("黄金", "黃金"), ("美债", "美債"),
    ("期权链", "選擇權鏈"), ("期权", "選擇權"), ("期货", "期貨"), ("永续", "永續"),
    ("现货", "現貨"), ("买入持有", "買進持有"), ("墓地", "墓園"), ("尸检", "屍檢"),
    ("盲测", "盲測"), ("过拟合", "過度擬合"), ("未来函数", "未來函數"),
    ("前瞻", "前瞻"), ("只读", "唯讀"), ("快照", "快照"), ("通道", "通道"),
    ("接入", "接入"), ("唤醒", "喚醒"), ("体检", "健檢"), ("对账", "對帳"),
    ("账本", "帳本"), ("插件", "外掛"), ("沙箱", "沙盒"), ("源码", "原始碼"),
    ("心跳", "心跳"), ("波动率", "波動率"), ("集中度", "集中度"), ("购买力", "購買力"),
    ("保证金", "保證金"), ("融资", "融資"), ("浮动盈亏", "未實現損益"),
    ("未实现盈亏", "未實現損益"), ("持仓市值", "持倉市值"), ("持仓均价", "持倉均價"),
    ("持仓数量", "持倉數量"), ("总市值", "總市值"), ("建仓成本", "建倉成本"),
    ("订单", "訂單"), ("委托价", "委託價"), ("挂单量", "掛單量"), ("点差", "價差"),
    ("逐笔", "逐筆"), ("热力图", "熱力圖"), ("热力", "熱力"), ("领涨", "領漲"),
    ("领跌", "領跌"), ("上涨", "上漲"), ("下跌", "下跌"), ("平盘", "平盤"),
    ("半导体", "半導體"), ("金融", "金融"), ("医疗", "醫療"), ("能源", "能源"),
    ("通信", "通訊"), ("消费", "消費"), ("工业", "工業"), ("公用事业", "公用事業"),
    ("房地产", "房地產"), ("芯片", "晶片"), ("航空", "航太"), ("云计算", "雲端運算"),
    ("智驾", "自駕"), ("避险", "避險"), ("国债", "公債"), ("大盘", "大盤"),
    ("示例", "範例"), ("输入", "輸入"), ("检验", "檢驗"), ("实测", "實測"),
    ("拦截", "攔截"), ("通过", "通過"), ("弱", "偏弱"), ("报错", "錯誤"),
    ("请求失败", "請求失敗"), ("暂无", "暫無"), ("等待", "等待"), ("完成", "完成"),
    ("就绪", "就緒"), ("运行", "執行"), ("待机", "待機"), ("健康", "健康"),
    ("正常", "正常"), ("异常", "異常"), ("一致", "一致"), ("漂移", "漂移"),
]

# 精编核心金融词条（顺序：zh-CN -> (en-US, ja-JP, ko-KR, de-DE, fr-FR, es-ES)）
# 注：zh-TW 自动叠加人工覆盖或台湾术语引擎转化
CURATED: dict[str, tuple[str, str, str, str, str, str]] = {
    # ─── 导航、顶栏、通用动作 ────────────────────────────────────────────────
    "总览": ("Overview", "概要", "개요", "Übersicht", "Aperçu", "Resumen"),
    "投资总览": ("Overview", "投資概要", "투자 개요", "Portfolio-Übersicht", "Vue d'ensemble", "Resumen de cartera"),
    "投资总览与策略监控 (Ctrl+1)": ("Overview & Strategy Monitor (Ctrl+1)", "投資概要・戦略モニター (Ctrl+1)", "개요 및 전략 모니터 (Ctrl+1)", "Übersicht & Strategie-Monitor (Ctrl+1)", "Aperçu & suivi des stratégies (Ctrl+1)", "Resumen y monitor de estrategias (Ctrl+1)"),
    "实盘": ("Live", "実口座", "실거래", "Live", "Réel", "Real"),
    "实盘持仓": ("Live Positions", "実口座ポジション", "실거래 포지션", "Live-Positionen", "Positions réelles", "Posiciones reales"),
    "券商与交易所真实实盘持仓与集中度监控 (Ctrl+2)": ("Live broker & exchange positions and concentration (Ctrl+2)", "証券・取引所の実ポジションと集中度 (Ctrl+2)", "증권사·거래소 실포지션 및 집중도 (Ctrl+2)", "Live-Positionen & Konzentration (Ctrl+2)", "Positions réelles et concentration (Ctrl+2)", "Posiciones reales y concentración (Ctrl+2)"),
    "终端": ("Terminal", "端末", "터미널", "Terminal", "Terminal", "Terminal"),
    "市场终端": ("Market Terminal", "マーケット端末", "마켓 터미널", "Marktterminal", "Terminal de marché", "Terminal de mercado"),
    "Market Terminal · 可分屏停靠与色标联动分析台 (Ctrl+3)": ("Market Terminal · Tiling panes & color-linked analysis (Ctrl+3)", "Market Terminal · 分割ドッキング・色連動 (Ctrl+3)", "Market Terminal · 분할 도킹 및 색상 연동 (Ctrl+3)", "Market Terminal · Kachel-Layout & Farb-Sync (Ctrl+3)", "Market Terminal · Panneaux liés par couleur (Ctrl+3)", "Market Terminal · Paneles enlazados por color (Ctrl+3)"),
    "引擎": ("Engine", "エンジン", "엔진", "Engine", "Moteur", "Motor"),
    "量化引擎": ("Quant Engine", "クオンツエンジン", "퀀트 엔진", "Quant-Engine", "Moteur quant", "Motor quant"),
    "Quant Engine · 策略生命周期与风控引擎主控台 (Ctrl+4)": ("Quant Engine · Strategy lifecycle & risk console (Ctrl+4)", "Quant Engine · 戦略ライフサイクル・リスク管理 (Ctrl+4)", "Quant Engine · 전략 수명주기·리스크 콘솔 (Ctrl+4)", "Quant Engine · Strategie- & Risikokonsole (Ctrl+4)", "Quant Engine · Cycle de vie & risques (Ctrl+4)", "Quant Engine · Ciclo de vida y riesgo (Ctrl+4)"),
    "下单": ("Trade", "取引", "주문", "Handel", "Ordres", "Operar"),
    "K 线分析 · MACD/RSI、期权链与完整下单 (Ctrl+5)": ("Charts · MACD/RSI, options chain & full order ticket (Ctrl+5)", "チャート · MACD/RSI・オプション・注文 (Ctrl+5)", "차트 · MACD/RSI·옵션·주문 (Ctrl+5)", "Charts · MACD/RSI, Optionen & Order-Ticket (Ctrl+5)", "Graphiques · MACD/RSI, options & ordres (Ctrl+5)", "Gráficos · MACD/RSI, opciones y órdenes (Ctrl+5)"),
    "合约": ("Perps", "先物", "선물", "Perps", "Perps", "Perps"),
    "Alpha-X 加密合约与 Carry 雷达": ("Alpha-X Crypto Perpetuals & Carry Radar", "Alpha-X 暗号資産無期限・Carry レーダー", "Alpha-X 암호화폐 무기한·캐리 레이더", "Alpha-X Krypto-Perps & Carry-Radar", "Perps crypto Alpha-X & radar Carry", "Perps cripto Alpha-X y radar Carry"),
    "科研": ("Research", "研究", "리서치", "Forschung", "Recherche", "Invest."),
    "AlphaForge 科研": ("AlphaForge Lab", "AlphaForge 研究", "AlphaForge 리서치", "AlphaForge-Labor", "Labo AlphaForge", "Lab AlphaForge"),
    "防过拟合实验室、因子研究与回测 (Ctrl+6)": ("Anti-overfitting lab, factor research & backtests (Ctrl+6)", "過学習防止ラボ・ファクター研究・バックテスト (Ctrl+6)", "과최적화 방지 랩·팩터 연구·백테스트 (Ctrl+6)", "Overfitting-Labor, Faktoren & Backtests (Ctrl+6)", "Labo anti-surapprentissage, facteurs & backtests (Ctrl+6)", "Lab anti-sobreajuste, factores y backtests (Ctrl+6)"),
    "板块": ("Sectors", "セクター", "섹터", "Sektoren", "Secteurs", "Sectores"),
    "12 板块热力图与基本面扫描": ("12-Sector heatmap & fundamentals scanner", "12セクターヒートマップ・ファンダ分析", "12개 섹터 히트맵 및 펀더멘털 스캔", "12-Sektoren-Heatmap & Fundamentaldaten", "Heatmap 12 secteurs & fondamentaux", "Mapa de calor 12 sectores y fundamentales"),
    "预测": ("Predict", "予測", "예측", "Prognose", "Prédiction", "Predicc."),
    "Polymarket Route A 预测市场 (Ctrl+7)": ("Polymarket Route A Prediction Markets (Ctrl+7)", "Polymarket Route A 予測市場 (Ctrl+7)", "Polymarket Route A 예측시장 (Ctrl+7)", "Polymarket Route A Prognosemärkte (Ctrl+7)", "Marchés prédictifs Polymarket Route A (Ctrl+7)", "Mercados predictivos Polymarket Route A (Ctrl+7)"),
    "风控": ("Risk", "リスク", "리스크", "Risiko", "Risque", "Riesgo"),
    "组合风险归因、VaR/压力测试与对账中心 (Ctrl+8)": ("Portfolio risk attribution, VaR/stress & reconciliation (Ctrl+8)", "リスク帰属・VaR/ストレス・照合 (Ctrl+8)", "리스크 귀속·VaR/스트레스·대사 (Ctrl+8)", "Risikoattribution, VaR/Stress & Abgleich (Ctrl+8)", "Attribution risque, VaR/stress & réconciliation (Ctrl+8)", "Atribución de riesgo, VaR/estrés y conciliación (Ctrl+8)"),
    "作战墙": ("Wallboard", "ウォール", "월보드", "Wallboard", "Mur Live", "Muro"),
    "Lumen 作战墙": ("Lumen Wallboard", "Lumen ウォールボード", "Lumen 월보드", "Lumen Wallboard", "Lumen Wallboard", "Lumen Wallboard"),
    "Lumen OS 专属 · 三市场跨资产共振作战墙 (Ctrl+0 · F11)": ("Lumen OS · Cross-market resonance wallboard (Ctrl+0 · F11)", "Lumen OS · 3市場クロスアセット共振ボード (Ctrl+0 · F11)", "Lumen OS · 3시장 교차자산 공진 월보드 (Ctrl+0 · F11)", "Lumen OS · Cross-Market-Wallboard (Ctrl+0 · F11)", "Lumen OS · Mur multi-marchés (Ctrl+0 · F11)", "Lumen OS · Muro multimercado (Ctrl+0 · F11)"),
    "日志": ("Logs", "ログ", "로그", "Logs", "Journaux", "Registros"),
    "系统日志与合规审计记录 (Ctrl+9)": ("System logs & compliance audit trail (Ctrl+9)", "システムログ・コンプライアンス監査 (Ctrl+9)", "시스템 로그 및 컴플라이언스 감사 (Ctrl+9)", "Systemlogs & Compliance-Audit (Ctrl+9)", "Journaux système & audit (Ctrl+9)", "Registros del sistema y auditoría (Ctrl+9)"),
    "设置": ("Settings", "設定", "설정", "Einst.", "Réglages", "Ajustes"),
    "急停": ("E-Stop", "緊急停止", "긴급정지", "Not-Aus", "Arrêt", "Parada"),
    "紧急停止": ("E-Stop", "緊急停止", "긴급정지", "Not-Aus", "Arrêt urg.", "Parada"),
    "交易": ("Trade", "取引", "거래", "Handel", "Trading", "Operación"),
    "系统": ("System", "システム", "시스템", "System", "Système", "Sistema"),
    "全部": ("All", "すべて", "전체", "Alle", "Tous", "Todo"),
    "盈利": ("Gainers", "含み益", "수익", "Gewinner", "Gagnants", "Ganancias"),
    "亏损": ("Losers", "含み損", "손실", "Verlierer", "Perdants", "Pérdidas"),
    "同步": ("Sync", "同期", "동기화", "Sync", "Synchro", "Sincronizar"),
    "刷新": ("Refresh", "更新", "새로고침", "Aktual.", "Actualiser", "Actualizar"),
    "重置布局": ("Reset Layout", "レイアウト初期化", "레이아웃 초기화", "Layout zurücks.", "Réinit. disposition", "Restabl. diseño"),
    "完整下单 →": ("Order Ticket →", "詳細注文 →", "전체 주문 →", "Order-Ticket →", "Ticket complet →", "Ticket completo →"),
    "完整下单票 →": ("Full Ticket →", "詳細注文票 →", "상세 주문 →", "Volles Ticket →", "Ticket complet →", "Ticket completo →"),
    "代码": ("Symbol", "銘柄", "종목", "Symbol", "Symbole", "Símbolo"),
    "名称": ("Name", "名称", "이름", "Name", "Nom", "Nombre"),
    "类型": ("Type", "種別", "유형", "Typ", "Type", "Tipo"),
    "通道": ("Venue", "取引所", "거래소", "Börse", "Plateforme", "Plataforma"),
    "最新": ("Last", "現在値", "현재가", "Letzter", "Dernier", "Último"),
    "涨跌": ("Chg%", "騰落%", "등락%", "Änd.%", "Var.%", "Var.%"),
    "持仓数量": ("Qty", "数量", "수량", "Menge", "Qté", "Cant."),
    "持仓均价": ("Avg Cost", "平均取得", "평균단가", "Ø Preis", "PRU", "Costo prom."),
    "最新市价": ("Mark Price", "時価", "현재가", "Marktpreis", "Cours", "Precio act."),
    "持仓市值": ("Market Value", "評価額", "평가금액", "Marktwert", "Valeur", "Valor mdo."),
    "未实现盈亏": ("Unrealized P&L", "含み損益", "미실현 손익", "Offener G/V", "P&L latent", "G/P no realiz."),
    "占比": ("Weight", "比率", "비중", "Anteil", "Poids", "Peso"),
    "浮动盈亏": ("Open P&L", "含み損益", "평가손익", "Offener G/V", "P&L latent", "G/P abierta"),
    "暂无数据": ("No data", "データなし", "데이터 없음", "Keine Daten", "Aucune donnée", "Sin datos"),
    "隐私模式：一键遮蔽所有账户净值与资金余额": ("Privacy mode: mask all account balances", "プライバシー：残高・資産額を非表示", "프라이버시 모드: 자산·잔고 가리기", "Datenschutz: Salden ausblenden", "Confidentialité : masquer les soldes", "Privacidad: ocultar saldos"),
    "美股 •••••• · 嘉信 ••••••": ("US •••••• · Schwab ••••••", "米国株 •••••• · Schwab ••••••", "미국주식 •••••• · Schwab ••••••", "US •••••• · Schwab ••••••", "US •••••• · Schwab ••••••", "EE.UU. •••••• · Schwab ••••••"),
    "本地引擎在线": ("Local engine online", "ローカルエンジン接続中", "로컬 엔진 온라인", "Lokale Engine online", "Moteur local en ligne", "Motor local en línea"),
    "心跳 离线": ("Ping Offline", "応答なし", "오프라인", "Offline", "Hors ligne", "Sin conexión"),
    "心跳 -- ms": ("Ping -- ms", "応答 -- ms", "핑 -- ms", "Ping -- ms", "Ping -- ms", "Ping -- ms"),
    "模拟盘 --": ("Paper --", "デモ --", "모의 --", "Paper --", "Simul. --", "Paper --"),
    "连接本地量化引擎中…": ("Connecting to local engine...", "ローカルエンジン接続中…", "로컬 엔진 연결 중…", "Verbinde mit lokaler Engine...", "Connexion au moteur local...", "Conectando al motor local..."),
    "连接本地 PrismQuant 引擎…": ("Connecting to PrismQuant engine...", "PrismQuant エンジン接続中…", "PrismQuant 엔진 연결 중…", "Verbinde mit PrismQuant Engine...", "Connexion au moteur PrismQuant...", "Conectando al motor PrismQuant..."),
    "刷新数据…": ("Refreshing data...", "データ更新中…", "데이터 새로고침 중…", "Daten werden aktualisiert...", "Actualisation des données...", "Actualizando datos..."),
    "处理中…": ("Processing...", "処理中…", "처리 중…", "Wird verarbeitet...", "Traitement...", "Procesando..."),
    "当前分类暂无通知记录": ("No notifications in this category", "このカテゴリの通知はありません", "이 분류의 알림이 없습니다", "Keine Meldungen in dieser Kategorie", "Aucune notification ici", "Sin notificaciones aquí"),
    "通知中心（实时成交、风控熔断与价格预警）": ("Notification Center (fills, halts & price alerts)", "通知センター（約定・リスク停止・アラート）", "알림 센터 (체결·차단·가격 알림)", "Meldungszentrum (Fills, Stops & Alarme)", "Centre de notifications (ordres, risques & alertes)", "Centro de notificaciones (ejecuciones y alertas)"),
    "价格异动预警": ("Price alerts", "価格変動アラート", "가격 급변 알림", "Preisalarme", "Alertes de prix", "Alertas de precio"),
    "打开 5 步交互式新手出厂引导向导": ("Open 5-step interactive setup wizard", "5ステップ初期設定ウィザードを開く", "5단계 초기 설정 마법사 열기", "5-Schritte-Einrichtungsassistent öffnen", "Ouvrir l'assistant de configuration", "Abrir asistente de configuración"),
    "呼出 / 收起 Lumen AI Co-Pilot 侧边指挥官抽屉 (Ctrl+J)": ("Toggle Lumen AI Co-Pilot drawer (Ctrl+J)", "Lumen AI Co-Pilot を開閉 (Ctrl+J)", "Lumen AI Co-Pilot 열기/닫기 (Ctrl+J)", "Lumen AI Co-Pilot umschalten (Ctrl+J)", "Afficher/masquer Lumen AI Co-Pilot (Ctrl+J)", "Mostrar/ocultar Lumen AI Co-Pilot (Ctrl+J)"),
    "机构多屏副窗弹出 (Tear-Off) 与工作区预设模板切换": ("Pop-out multi-screen windows & workspace presets", "マルチ画面ポップアウト・テンプレート切替", "다중 모니터 팝아웃 및 프리셋 전환", "Multi-Monitor-Fenster & Layout-Vorlagen", "Fenêtres détachables & modèles", "Ventanas independientes y plantillas"),
    "锁定终端并返回登录门户": ("Lock workstation & return to sign-in", "端末をロックしてログイン画面へ", "터미널 잠금 및 로그인 화면 이동", "Terminal sperren & zum Login", "Verrouiller et retourner à la connexion", "Bloquear y volver al inicio de sesión"),
    "美股盘中": ("US Regular", "米国市場 立会中", "미장 정규장", "US regulär", "US séance", "EE.UU. abierto"),
    "美股盘前": ("US Pre-Mkt", "米国市場 プレ", "미장 프리마켓", "US vorbörslich", "US pré-marché", "EE.UU. premercado"),
    "美股盘后": ("US After-Hrs", "米国市場 アフター", "미장 애프터", "US nachbörslich", "US hors séance", "EE.UU. posmercado"),
    "美股休市": ("US Closed", "米国市場 休場", "미장 휴장", "US geschlossen", "US fermé", "EE.UU. cerrado"),
    "后端离线 · 请检查 8770 端口": ("Backend offline · Check port 8770", "バックエンド停止 · 8770確認", "백엔드 오프라인 · 8770 확인", "Backend offline · Port 8770 prüfen", "Backend hors ligne · Vérifier le port 8770", "Backend sin conexión · Revisar puerto 8770"),
    "桌面端优先保持独立可用": ("Desktop stays responsive independently", "デスクトップは独立して稼働維持", "데스크톱 독립 실행 유지", "Desktop bleibt eigenständig bedienbar", "Bureau autonome et réactif", "Escritorio operativo de forma independiente"),
    "立即拉起全栈引擎": ("Start Engine Now", "エンジン起動", "엔진 즉시 시작", "Engine starten", "Démarrer le moteur", "Iniciar motor"),
    "查看守护日志": ("View Logs", "ログ表示", "로그 보기", "Logs ansehen", "Voir les journaux", "Ver registros"),
    "检测到量化引擎/看板离线 · 桌面守护正在后台自动拉起…": ("Engine/dashboard offline · Guardian is auto-restarting...", "エンジン停止検知 · バックグラウンドで自動復旧中…", "엔진/대시보드 오프라인 · 자동 복구 중…", "Engine offline · Guardian startet neu...", "Moteur hors ligne · Redémarrage auto...", "Motor sin conexión · Reiniciando..."),
    "桌面守护自愈成功": ("Guardian recovered", "自動復旧完了", "자동 복구 완료", "Wiederherstellung OK", "Récupération réussie", "Recuperación exitosa"),
    "桌面守护已自动恢复本地引擎与看板，数据流已无缝重连": ("Local engine and streams restored seamlessly.", "ローカルエンジンとデータ配信を自動復旧しました。", "로컬 엔진과 데이터 스트림이 복구되었습니다.", "Lokale Engine & Streams wiederhergestellt.", "Moteur local et flux rétablis.", "Motor local y flujos restaurados."),
    "风控急停已触发": ("Kill Switch active", "緊急停止が発動", "긴급정지 발동", "Not-Aus aktiv", "Arrêt d'urgence actif", "Parada de emergencia activa"),
    "风控急停已解除": ("Kill Switch cleared", "緊急停止を解除", "긴급정지 해제", "Not-Aus aufgehoben", "Arrêt d'urgence levé", "Parada desactivada"),
    "系统已激活 Kill Switch，全部开仓委托已拦截。": ("Kill Switch active — all new entry orders blocked.", "Kill Switch 有効：新規注文をすべて遮断中。", "Kill Switch 활성 — 모든 신규 주문 차단.", "Kill Switch aktiv — neue Einstiege blockiert.", "Kill Switch actif — nouvelles entrées bloquées.", "Kill Switch activo — nuevas entradas bloqueadas."),
    "系统已恢复正常巡航状态。": ("Normal autopilot trading resumed.", "通常の自動巡航状態に戻りました。", "정상 자동 운항 상태로 복귀했습니다.", "Normaler Autopilot-Betrieb fortgesetzt.", "Fonctionnement normal repris.", "Operación normal reanudada."),
    "后端暂未就绪，桌面端已独立启动并在后台自动拉起引擎与看板": ("Backend starting — desktop launched independently and is auto-connecting.", "バックエンド準備中。デスクトップは先に起動し自動接続します。", "백엔드 준비 중. 데스크톱이 먼저 시작되어 자동 연결됩니다.", "Backend startet — Desktop verbindet automatisch.", "Backend en démarrage — connexion auto.", "Backend iniciando — reconexión automática."),
    "已解锁 PrismQuant 量化工作站": ("PrismQuant Workstation unlocked", "PrismQuant をロック解除しました", "PrismQuant 잠금 해제됨", "PrismQuant entsperrt", "PrismQuant déverrouillé", "PrismQuant desbloqueado"),
    "已切换至专业量化模式": ("Switched to Pro Quant mode", "プロモードへ切替", "전문가 모드 전환됨", "Pro-Quant-Modus aktiv", "Mode Quant Pro activé", "Modo Quant Pro activado"),
    "出厂引导配置已完成": ("Setup completed", "初期設定が完了しました", "초기 설정 완료", "Einrichtung abgeschlossen", "Configuration terminée", "Configuración completada"),
    "引擎实时告警": ("Engine alert", "エンジン警告", "엔진 경고", "Engine-Warnung", "Alerte moteur", "Alerta del motor"),
    "实时成交通知": ("Order filled", "約定通知", "체결 알림", "Ausführung", "Ordre exécuté", "Orden ejecutada"),
    "美股组合持仓变动": ("US position update", "米国株ポジション変動", "미국주식 포지션 변동", "US-Positionsänderung", "Position US mise à jour", "Cambio posición EE.UU."),
    "新手引导模式已开启": ("Beginner Guide Mode Active", "初心者ガイドモード有効", "초보자 가이드 모드 활성", "Einsteiger-Modus aktiv", "Mode débutant actif", "Modo principiante activo"),
    "推荐按顺序完成：5步开箱向导 → 绑定券商/加密 → 配置大模型 → 查看总览风控": ("Suggested flow: Setup Wizard → Connect Broker → Configure LLM → Check Risk", "推奨手順：初期設定 → 証券連携 → LLM設定 → リスク確認", "권장 순서: 설정 마법사 → 거래소 연동 → LLM 설정 → 리스크 확인", "Ablauf: Assistent → Broker verbinden → LLM → Risiko", "Étapes : Assistant → Courtier → LLM → Risque", "Pasos: Asistente → Bróker → LLM → Riesgo"),
    "① 启动 5 步向导": ("① Setup Wizard", "① 5ステップ設定", "① 설정 마법사", "① Assistent", "① Assistant", "① Asistente"),
    "② 渠道设置": ("② Brokers & Venues", "② 証券・取引所", "② 거래소 설정", "② Broker", "② Courtiers", "② Brókers"),
    "③ AI 模型网关": ("③ AI Gateway", "③ AIモデル", "③ AI 게이트웨이", "③ KI-Gateway", "③ Passerelle IA", "③ Pasarela IA"),
    "④ 新手教程": ("④ Quick Guide", "④ チュートリアル", "④ 가이드", "④ Anleitung", "④ Guide", "④ Guía"),
    "切回专业模式": ("Pro Mode", "プロモードへ", "전문가 모드", "Pro-Modus", "Mode Pro", "Modo Pro"),
    "独立交易执行台 (EMS)": ("Standalone EMS Ticket", "独立注文端末 (EMS)", "독립 주문 실행기 (EMS)", "Eigenständiges EMS", "Terminal EMS détaché", "Terminal EMS"),
    "美股期权链 & IV Skew": ("US Options & IV Skew", "米国株オプション & IV", "미국 옵션 & IV Skew", "US-Optionen & IV-Skew", "Options US & IV Skew", "Opciones EE.UU. e IV Skew"),
    "组合风控 & 实时对账": ("Risk & Reconciliation", "リスク & リアルタイム照合", "리스크 & 실시간 대사", "Risiko & Abgleich", "Risque & réconciliation", "Riesgo y conciliación"),
    "机构治理 · Multi-Pod & TCA": ("Multi-Pod & TCA", "機関ガバナンス · TCA", "기관 거버넌스 · TCA", "Multi-Pod & TCA", "Multi-Pod & TCA", "Multi-Pod y TCA"),
    "Lumen 逐帧复盘影院": ("Time-Machine Replay", "コマ送りリプレイ", "프레임 리플레이", "Replay-Kino", "Replay image par image", "Repetición paso a paso"),
    "切换 F11 副屏大屏墙模式 (Wallboard)": ("Toggle F11 Wallboard Mode", "F11 ウォールモード切替", "F11 월보드 모드 전환", "F11 Wallboard umschalten", "Basculer mur F11", "Alternar modo muro F11"),
    "已进入 Lumen F11 大屏墙模式（按 F11 或 Esc 退出）": ("Entered Wallboard mode (F11 or Esc to exit)", "ウォールモード中（F11/Escで終了）", "월보드 모드 진입 (F11/Esc 종료)", "Wallboard aktiv (F11/Esc beendet)", "Mode Wallboard actif (F11/Échap)", "Modo Muro activo (F11/Esc para salir)"),
    "AST 沙箱审计并导入": ("AST Audit & Import", "AST監査して読込", "AST 감사 및 가져오기", "AST prüfen & importieren", "Audit AST & import", "Auditar AST e importar"),
    "设置 · 预测市场设置": ("Settings · Prediction Markets", "設定 · 予測市場", "설정 · 예측시장", "Einst. · Prognosemärkte", "Réglages · Prédiction", "Ajustes · Predicción"),
    "全部系统配置模块": ("All System Settings", "全システム設定", "전체 시스템 설정", "Alle Systemeinstellungen", "Tous les réglages système", "Todos los ajustes"),
    "简体中文": ("简体中文", "简体中文", "简体中文", "简体中文", "简体中文", "简体中文"),

    # ─── 实盘持仓工作台 (LivePositionsView) ──────────────────────────────────
    "实盘账户总览": ("Live Accounts Overview", "実口座ポートフォリオ", "실거래 계좌 총람", "Live-Kontenübersicht", "Comptes réels", "Resumen de cuentas reales"),
    "正在自动探测已配置券商与交易所通道…": ("Auto-detecting configured brokers & exchanges...", "接続済みの証券・取引所を自動検出中…", "연결된 증권사·거래소 자동 감지 중…", "Erkenne konfigurierte Broker & Börsen...", "Détection des courtiers et plateformes...", "Detectando brókers y exchanges..."),
    "等待同步实盘明细…": ("Waiting for live snapshot...", "実口座スナップショット待機中…", "실거래 스냅샷 대기 중…", "Warte auf Live-Snapshot...", "En attente de l'instantané...", "Esperando instantánea real..."),
    "加载账户风控明细…": ("Loading risk details...", "リスク詳細を読み込み中…", "리스크 상세 로딩 중…", "Lade Risikodetails...", "Chargement des risques...", "Cargando detalles de riesgo..."),
    "+ 接入券商": ("+ Connect Broker", "+ 口座連携", "+ 거래소 연결", "+ Broker verbinden", "+ Connecter courtier", "+ Conectar bróker"),
    "刷新券商快照": ("Refresh Snapshot", "スナップショット更新", "스냅샷 새로고침", "Snapshot aktual.", "Actualiser snapshot", "Actualizar captura"),
    "拉取实盘中…": ("Syncing Live...", "実口座取得中…", "실거래 조회 중…", "Lade Live-Daten...", "Synchronisation...", "Sincronizando..."),
    "券商接口未响应或未授权": ("Broker unavailable or unauthorized", "証券API未応答または未認証", "증권사 미응답 또는 미인증", "Broker nicht erreichbar/autorisiert", "Courtier indisponible ou non autorisé", "Bróker sin respuesta o no autorizado"),
    "只读快照": ("Read-Only", "読取専用", "읽기 전용", "Nur Lesen", "Lecture seule", "Solo lectura"),
    "持仓总市值 / 成本": ("Market Value / Cost", "評価額 / 取得額", "평가금액 / 원가", "Marktwert / Kosten", "Valeur / Coût", "Valor / Costo"),
    "现金余额 / 购买力": ("Cash / Buying Power", "現金 / 買付余力", "현금 / 매수력", "Cash / Kaufkraft", "Cash / Pouvoir d'achat", "Efectivo / Poder de compra"),
    "单票与前三集中度": ("Top 1 / Top 3 Weight", "上位1 / 3 集中度", "상위 1 / 3 집중도", "Top-1 / Top-3-Anteil", "Concentration Top 1 / 3", "Concentración Top 1 / 3"),
    "账户模式与风控纪律": ("Account Mode & Guard", "口座種別・規律", "계좌 유형·규율", "Kontotyp & Regeln", "Type de compte", "Tipo de cuenta"),
    "实盘持仓明细": ("Live Holdings", "実口座保有明細", "실거래 보유 종목", "Live-Bestände", "Positions détenues", "Tenencias reales"),
    "过滤标的/平台…": ("Filter symbol/venue...", "銘柄・取引所で絞込…", "종목/거래소 필터…", "Symbol/Börse filtern...", "Filtrer symbole/plateforme...", "Filtrar símbolo/plataforma..."),
    "当前通道暂无实盘持仓（点击右上角「+ 接入券商」配置任意美股券商或加密交易所，或点击「刷新券商快照」）": ("No live positions on this venue. Click '+ Connect Broker' or 'Refresh Snapshot'.", "現在ポジションはありません。「+ 口座連携」または「スナップショット更新」をクリック。", "이 거래소에 보유 포지션이 없습니다. '+ 거래소 연결' 또는 '스냅샷 새로고침'을 누르세요.", "Keine Live-Positionen. Klicken Sie auf '+ Broker verbinden' oder 'Snapshot aktual.'.", "Aucune position réelle. Cliquez sur '+ Connecter courtier' ou 'Actualiser'.", "Sin posiciones reales. Pulse '+ Conectar bróker' o 'Actualizar captura'."),
    "单标的仓位占比 (%)": ("Position Weight (%)", "銘柄別ウェイト (%)", "종목별 비중 (%)", "Positionsgewicht (%)", "Poids par position (%)", "Peso por posición (%)"),
    "暂无实盘持仓分布": ("No position weights", "分布データなし", "비중 데이터 없음", "Keine Verteilung", "Aucune répartition", "Sin distribución"),
    "账户风控体检与预警": ("Account Risk & Alerts", "口座リスク診断・警告", "계좌 리스크 진단·경고", "Konto-Risiko & Alarme", "Risques & alertes du compte", "Riesgo y alertas de cuenta"),
    "实时同步": ("Live synced", "リアルタイム同期", "실시간 동기화", "Live synchronisiert", "Synchronisé", "Sincronizado"),
    "无持仓": ("Flat", "ノーポジ", "미보유", "Keine Pos.", "Aucune pos.", "Sin pos."),
    "当前实盘风控雷达状态健康，无集中度或保证金高危预警。": ("Risk radar is healthy. No concentration or margin warnings.", "リスク状態は健全です。集中度・証拠金警告はありません。", "리스크 상태가 양호합니다. 집중도·증거금 경고가 없습니다.", "Risiko-Status gesund. Keine Konzentrations- oder Margin-Warnungen.", "Radar de risque sain. Aucune alerte de concentration ou marge.", "Radar sano. Sin alertas de concentración o margen."),

    # ─── 市场终端 (MarketTerminalView) ───────────────────────────────────────
    "K 线图表": ("Chart", "チャート", "차트", "Chart", "Graphique", "Gráfico"),
    "自选监控": ("Watchlist", "ウォッチリスト", "관심종목", "Watchlist", "Liste de suivi", "Favoritos"),
    "L1/L2 盘口": ("Order Book", "板情報 (L1/L2)", "호가창 (L1/L2)", "Orderbuch", "Carnet d'ordres", "Libro órdenes"),
    "OPRA 期权链": ("Options Chain", "オプションチェーン", "옵션 체인", "Optionskette", "Chaîne d'options", "Cadena opciones"),
    "逐笔成交 Tape": ("Time & Sales", "歩み値 (Tape)", "체결 내역 (Tape)", "Time & Sales", "Transactions", "Cinta (Tape)"),
    "板块热力扫描": ("Sector Heatmap", "セクターヒートマップ", "섹터 히트맵", "Sektor-Heatmap", "Heatmap secteurs", "Mapa de sectores"),
    "美股盘口与期权": ("US Book & Options", "米国株・板＆オプション", "미국장 호가·옵션", "US-Buch & Optionen", "Carnet & Options US", "Libro y opciones US"),
    "加密微结构订单流": ("Crypto Order Flow", "暗号資産オーダーフロー", "코인 오더플로우", "Krypto-Orderflow", "Flux d'ordres crypto", "Flujo cripto"),
    "多周期三图联动": ("Multi-Timeframe", "複数足3画面連動", "다중 주기 3분할", "Multi-Zeitrahmen", "Multi-unités", "Multitemporal"),
    "● A 蓝组": ("● A Blue", "● A 青", "● A 블루", "● A Blau", "● A Bleu", "● A Azul"),
    "● B 绿组": ("● B Green", "● B 緑", "● B 그린", "● B Grün", "● B Vert", "● B Verde"),
    "● C 琥珀": ("● C Amber", "● C 琥珀", "● C 앰버", "● C Amber", "● C Ambre", "● C Ámbar"),
    "● D 紫组": ("● D Purple", "● D 紫", "● D 퍼플", "● D Lila", "● D Violet", "● D Púrpura"),
    "输入代码回车广播 (TSLA/BTC)": ("Symbol + Enter (TSLA/BTC)", "銘柄+Enterで連動 (TSLA/BTC)", "종목+Enter 동기화 (TSLA/BTC)", "Symbol + Enter (TSLA/BTC)", "Symbole + Entrée (TSLA/BTC)", "Símbolo + Enter (TSLA/BTC)"),
    "当前工作区布局已重置为默认模板": ("Workspace layout reset to default", "レイアウトを初期状態に戻しました", "레이아웃이 기본값으로 초기화되었습니다", "Layout auf Standard zurückgesetzt", "Disposition réinitialisée", "Diseño restablecido"),
    "+ 添加": ("+ Add", "+ 追加", "+ 추가", "+ Hinzuf.", "+ Ajouter", "+ Añadir"),
    "添加自定义代码到自选列表（也支持在任意行上鼠标右键管理）": ("Add symbol to watchlist (right-click any row to manage)", "銘柄をウォッチリストに追加（右クリックで管理）", "관심종목 추가 (우클릭으로 관리)", "Symbol zur Watchlist (Rechtsklick verwaltet)", "Ajouter à la liste (clic droit pour gérer)", "Añadir a favoritos (clic derecho para gestionar)"),
    "过滤或右键自定义自选…": ("Filter or right-click...", "絞込または右クリック…", "필터 또는 우클릭…", "Filtern / Rechtsklick...", "Filtrer / clic droit...", "Filtrar / clic derecho..."),
    "添加自定义自选标的": ("Add Watchlist Symbol", "ウォッチリスト追加", "관심종목 추가", "Symbol hinzufügen", "Ajouter un symbole", "Añadir símbolo"),
    "输入币对如 SUIUSDT / PEPEUSDT": ("e.g. SUIUSDT / PEPEUSDT", "例: SUIUSDT / PEPEUSDT", "예: SUIUSDT / PEPEUSDT", "z.B. SUIUSDT / PEPEUSDT", "ex. SUIUSDT / PEPEUSDT", "ej. SUIUSDT / PEPEUSDT"),
    "输入美股代码如 PLTR / COIN / SMH": ("e.g. PLTR / COIN / SMH", "例: PLTR / COIN / SMH", "예: PLTR / COIN / SMH", "z.B. PLTR / COIN / SMH", "ex. PLTR / COIN / SMH", "ej. PLTR / COIN / SMH"),
    "同时固定置顶到自选顶部": ("Pin to top of watchlist", "リスト先頭に固定", "목록 상단에 고정", "Oben anheften", "Épingler en haut", "Fijar arriba"),
    "加入自选": ("Add to Watchlist", "ウォッチ追加", "관심 등록", "Zur Watchlist", "Ajouter", "Añadir"),
    "添加加密自选标的": ("Add Crypto Pair", "暗号資産ペア追加", "암호화폐 추가", "Krypto-Paar hinzufügen", "Ajouter paire crypto", "Añadir par cripto"),
    "添加美股自选标的": ("Add US Symbol", "米国株銘柄追加", "미국주식 추가", "US-Symbol hinzufügen", "Ajouter action US", "Añadir acción US"),
    "点差 --": ("Spread --", "スプレッド --", "스프레드 --", "Spread --", "Spread --", "Spread --"),
    "拉取盘口中…": ("Loading book...", "板情報取得中…", "호가창 로딩 중…", "Lade Orderbuch...", "Chargement du carnet...", "Cargando libro..."),
    "档位": ("Level", "気配", "호가", "Stufe", "Niveau", "Nivel"),
    "委托价": ("Price", "価格", "가격", "Preis", "Prix", "Precio"),
    "挂单量": ("Size", "数量", "수량", "Menge", "Taille", "Tamaño"),
    "买盘 50%": ("Bids 50%", "買い板 50%", "매수 50%", "Geld 50%", "Achat 50%", "Compra 50%"),
    "卖盘 50%": ("Asks 50%", "売り板 50%", "매도 50%", "Brief 50%", "Vente 50%", "Venta 50%"),
    "实时逐笔成交 (Tape)": ("Live Trades (Tape)", "リアルタイム歩み値", "실시간 체결 (Tape)", "Live-Trades (Tape)", "Transactions live", "Operaciones en vivo"),
    "等待当前时段逐笔成交…": ("Waiting for live prints...", "約定データ待機中…", "체결 데이터 대기 중…", "Warte auf Trades...", "En attente de trades...", "Esperando operaciones..."),
    "量": ("Vol", "出来高", "거래량", "Vol.", "Vol.", "Vol."),
    "极速模拟下单 (PAPER)": ("Quick Paper Ticket", "クイックデモ注文", "빠른 모의 주문", "Schnell-Paper-Order", "Ordre simulé rapide", "Orden paper rápida"),
    "模拟买入 / 做多": ("Paper Buy / Long", "デモ買 / ロング", "모의 매수 / 롱", "Paper Kauf / Long", "Achat / Long simulé", "Compra / Long paper"),
    "模拟卖出 / 做空": ("Paper Sell / Short", "デモ売 / ショート", "모의 매도 / 숏", "Paper Verkauf / Short", "Vente / Short simulé", "Venta / Short paper"),
    "请输入有效的模拟下单金额": ("Enter a valid paper order amount", "有効な注文金額を入力してください", "유효한 주문 금액을 입력하세요", "Gültigen Paper-Betrag eingeben", "Saisissez un montant valide", "Ingrese un monto válido"),
    "最新 Last": ("Last", "現在値", "현재가", "Letzter", "Dernier", "Último"),
    "日成交量": ("Day Vol", "当日出来高", "일일 거래량", "Tagesvol.", "Vol. jour", "Vol. día"),
    "日内": ("Intraday", "日中", "당일", "Intraday", "Intrajour", "Intradía"),
    "主买": ("Buy", "買", "매수", "Kauf", "Achat", "Compra"),
    "主卖": ("Sell", "売", "매도", "Verkauf", "Vente", "Venta"),
    "L1/L2 实时": ("L1/L2 Live", "L1/L2 ライブ", "L1/L2 실시간", "L1/L2 Live", "L1/L2 Live", "L1/L2 Live"),
    "标普500": ("S&P 500", "S&P 500", "S&P 500", "S&P 500", "S&P 500", "S&P 500"),
    "纳指100": ("Nasdaq 100", "NASDAQ 100", "나스닥 100", "Nasdaq 100", "Nasdaq 100", "Nasdaq 100"),
    "美光": ("Micron", "マイクロン", "마이크론", "Micron", "Micron", "Micron"),
    "美债20Y": ("US 20Y Bond", "米国債20Y", "미국채 20Y", "US-Anleihe 20J", "Oblig. US 20A", "Bono US 20A"),
    "黄金ETF": ("Gold ETF", "金ETF", "금 ETF", "Gold-ETF", "ETF Or", "ETF Oro"),
    "罗素2000": ("Russell 2000", "ラッセル2000", "러셀 2000", "Russell 2000", "Russell 2000", "Russell 2000"),
    "帕兰提尔": ("Palantir", "パランティア", "팔란티어", "Palantir", "Palantir", "Palantir"),
    "半导体芯片": ("Semiconductors", "半導体", "반도체", "Halbleiter", "Semi-conducteurs", "Semiconductores"),
    "金融银行": ("Financials", "金融", "금융", "Finanzen", "Finance", "Finanzas"),
    "医疗健康": ("Health Care", "ヘルスケア", "헬스케어", "Gesundheit", "Santé", "Salud"),
    "工业航空": ("Industrials", "資本財", "산업재", "Industrie", "Industrie", "Industria"),
    "传统能源": ("Energy", "エネルギー", "에너지", "Energie", "Énergie", "Energía"),
    "黄金避险": ("Gold Safe-Haven", "金・安全資産", "금 안전자산", "Gold-Hafen", "Or refuge", "Oro refugio"),
    "现货金 ETF": ("Spot Gold ETF", "現物金ETF", "현물 금 ETF", "Spot-Gold-ETF", "ETF or spot", "ETF oro spot"),
    "数字黄金": ("Digital Gold", "デジタルゴールド", "디지털 금", "Digitales Gold", "Or numérique", "Oro digital"),
    "智能合约核心": ("Smart Contracts", "スマートコントラクト", "스마트 컨트랙트", "Smart Contracts", "Smart contracts", "Contratos intelig."),
    "交易所公链": ("Exchange Chain", "取引所チェーン", "거래소 체인", "Börsen-Chain", "Chaîne d'échange", "Cadena de exchange"),
    "预言机基建": ("Oracle Infra", "オラクル基盤", "오라클 인프라", "Oracle-Infra", "Infra oracle", "Infra oráculo"),
    "Move 系公链": ("Move L1", "Move系チェーン", "Move 계열 체인", "Move-Chain", "Chaîne Move", "Cadena Move"),
    "Layer2 龙头": ("Layer-2 Leader", "Layer2主力", "레이어2 선도", "Layer-2-Führer", "Leader Layer 2", "Líder Layer 2"),
    "半导体龙头": ("Semi Leader", "半導体主力", "반도체 대표", "Halbleiter-Führer", "Leader semi-cond.", "Líder semis"),
    "英伟达 AI": ("NVIDIA AI", "NVIDIA AI", "NVIDIA AI", "NVIDIA KI", "NVIDIA IA", "NVIDIA IA"),
    "云计算科技": ("Cloud & AI", "クラウド", "클라우드", "Cloud & Tech", "Cloud & Tech", "Nube y tech"),
    "消费电子": ("Consumer Tech", "家電・端末", "소비자 기기", "Consumer Tech", "High-tech", "Tecnología"),
    "社交与 AI": ("Social & AI", "SNS・AI", "소셜 & AI", "Social & KI", "Social & IA", "Social e IA"),
    "电商与 AWS": ("E-Comm & AWS", "EC・AWS", "커머스 & AWS", "E-Comm & AWS", "E-comm & AWS", "Comercio y AWS"),
    "电动与智驾": ("EV & Autonomy", "EV・自動運転", "EV & 자율주행", "EV & Autonomie", "VE & IA", "VE y autonomía"),
    "美股大盘": ("US Large Cap", "米国株指数", "미국 대형주", "US-Leitindex", "Indice US", "Índice EE.UU."),
    "成长科技": ("Growth Tech", "グロース株", "성장 기술주", "Wachstumstech", "Tech croissance", "Tech crecimiento"),
    "20年美债": ("20Y Treasury", "20年米国債", "20년 미국채", "20J US-Treasury", "Bon US 20A", "Bono US 20A"),
    "利率风向标": ("Rates Proxy", "金利指標", "금리 지표", "Zinsindikator", "Baromètre taux", "Indicador tasas"),
    "比特币永续": ("BTC Perpetual", "BTC 無期限", "BTC 무기한", "BTC-Perp", "Perp BTC", "BTC Perpetuo"),
    "加密大盘": ("Crypto Index", "暗号資産指数", "코인 지수", "Krypto-Index", "Indice crypto", "Índice cripto"),
    "以太坊永续": ("ETH Perpetual", "ETH 無期限", "ETH 무기한", "ETH-Perp", "Perp ETH", "ETH Perpetuo"),
    "加密二哥": ("#2 Crypto", "暗号資産2位", "시가총액 2위", "#2 Krypto", "#2 Crypto", "#2 Cripto"),
    "同步实时行情…": ("Syncing live quotes...", "ライブ市況同期中…", "실시간 시세 동기화 중…", "Synchronisiere Kurse...", "Synchro des cours...", "Sincronizando precios..."),
    "美股 12 板块": ("US 12 Sectors", "米国12セクター", "미국 12섹터", "US 12 Sektoren", "12 secteurs US", "12 sectores US"),
    "加密 12 赛道": ("Crypto 12", "暗号12分野", "코인 12테마", "Krypto 12", "12 secteurs crypto", "12 temas cripto"),
    "跨资产龙头": ("Cross-Asset", "クロスアセット", "교차자산", "Cross-Asset", "Multi-actifs", "Multiactivo"),
    "领涨 --": ("Top + --", "値上 --", "상승 --", "Top + --", "Hausse --", "Alza --"),
    "领跌 --": ("Top - --", "値下 --", "하락 --", "Top - --", "Baisse --", "Baja --"),
    "正在拉取实时行情快照，点击任意板块瓷砖即可联动 K 线与盘口…": ("Loading live quotes. Click any tile to link chart & book.", "市況を取得中。タイルをクリックでチャート連動。", "실시간 시세 수신 중. 타일 클릭 시 차트·호가창 연동.", "Lade Kurse. Kachel anklicken für Chart-Sync.", "Chargement. Cliquez une tuile pour lier le graphique.", "Cargando. Pulse un sector para enlazar gráfico."),

    # ─── 量化引擎主控台 (QuantEngineView) ────────────────────────────────────
    "美股量化引擎 (TradFi)": ("US Quant Engine (TradFi)", "米国株クオンツ (TradFi)", "미국 퀀트 엔진 (TradFi)", "US Quant-Engine (TradFi)", "Moteur Quant US (TradFi)", "Motor Quant US (TradFi)"),
    "加密 Alpha-X 永续引擎": ("Crypto Alpha-X Perp Engine", "暗号資産 Alpha-X エンジン", "암호화폐 Alpha-X 엔진", "Krypto Alpha-X Engine", "Moteur Perp Alpha-X", "Motor Perp Alpha-X"),
    "Polymarket Route A 引擎": ("Polymarket Route A Engine", "Polymarket Route A エンジン", "Polymarket Route A 엔진", "Polymarket Route A Engine", "Moteur Polymarket Route A", "Motor Polymarket Route A"),
    "六层风控与账本安全闸": ("6-Layer Risk & Ledger Gate", "6層リスク・台帳ゲート", "6단계 리스크·원장 게이트", "6-Schicht-Risikogate", "Garde risque 6 niveaux", "Control riesgo 6 capas"),
    "内置核心": ("Built-in Core", "組込コア", "내장 코어", "Kernstrategie", "Noyau intégré", "Núcleo integrado"),
    "影子竞技场": ("Shadow Arena", "シャドウ競技場", "섀도우 아레나", "Shadow-Arena", "Arène shadow", "Arena sombra"),
    "过滤策略名 / 标的…": ("Filter strategy / symbol...", "戦略・銘柄で絞込…", "전략 / 종목 필터…", "Strategie/Symbol filtern...", "Filtrer stratégie/symbole...", "Filtrar estrategia/símbolo..."),
    "重载插件": ("Reload Plugins", "プラグイン再読込", "플러그인 리로드", "Plugins neu laden", "Recharger plugins", "Recargar plugins"),
    "已重载自定义 .py 沙箱策略": ("Reloaded custom .py sandbox strategies", "カスタム .py 戦略を再読込しました", "커스텀 .py 전략 리로드 완료", "Benutzerdef. .py-Strategien geladen", "Stratégies .py rechargées", "Estrategias .py recargadas"),
    "暂无符合条件的策略": ("No matching strategies", "該当する戦略なし", "조건에 맞는 전략 없음", "Keine passenden Strategien", "Aucune stratégie trouvée", "Sin estrategias coincidentes"),
    "策略ID": ("Strategy ID", "戦略ID", "전략 ID", "Strategie-ID", "ID Stratégie", "ID Estrategia"),
    "策略引擎名称": ("Strategy Name", "戦略名", "전략명", "Strategiename", "Nom stratégie", "Nombre estrategia"),
    "池规模": ("Universe", "ユニバース", "유니버스", "Universum", "Univers", "Universo"),
    "仓位 / 止损": ("Cap / Stop", "上限 / 損切", "비중 / 손절", "Limit / Stop", "Plafond / Stop", "Tope / Stop"),
    "组合实时权益曲线 (模拟盘账本)": ("Portfolio Equity Curve (Paper)", "資産推移カーブ（デモ台帳）", "자산 곡선 (모의 원장)", "Kapitalkurve (Paper)", "Courbe d'équité (Paper)", "Curva de capital (Paper)"),
    "运行模拟盘产生日度权益点后自动绘制曲线": ("Equity curve appears once paper snapshots are recorded.", "デモ稼働の記録が蓄積されると自動描画されます。", "모의투자 스냅샷 기록 시 곡선이 표시됩니다.", "Kurve erscheint nach ersten Paper-Snapshots.", "La courbe s'affiche après les premiers snapshots.", "La curva aparece al registrar datos paper."),
    "当前活跃持仓（双击联动看图）": ("Active Positions (dbl-click chart)", "保有建玉（ダブルクリックでチャート）", "활성 포지션 (더블클릭 시 차트)", "Aktive Positionen (Doppelklick Chart)", "Positions actives (double-clic graphique)", "Posiciones activas (doble clic gráfico)"),
    "当前空仓 · 引擎等待策略信号": ("Flat · Awaiting strategy signal", "ノーポジション・シグナル待機中", "무포지션 · 신호 대기 중", "Keine Position · warte auf Signal", "Aucune position · attente signal", "Sin posiciones · esperando señal"),
    "均价": ("Avg", "平均", "평단", "Ø", "PRU", "Prom."),
    "浮盈": ("P&L", "損益", "손익", "G/V", "P&L", "G/P"),
    "选择左侧策略查看风控参数与运行规格": ("Select a strategy to inspect specs", "左の戦略を選択して仕様を確認", "왼쪽 전략을 선택해 사양 확인", "Strategie links wählen", "Sélectionnez une stratégie", "Seleccione una estrategia"),
    "支持一键切换模拟盘运行策略、查看 6 维风控参数并点击标的池胶囊直跳市场终端。": ("Switch active paper strategy, inspect 6D risk guards & click symbols to chart.", "デモ戦略の切替、6次元リスク確認、銘柄クリックでチャートへ。", "모의 전략 전환, 6차원 리스크 확인 및 종목 차트 연동.", "Paper-Strategie wechseln, 6D-Risiko prüfen & Charts öffnen.", "Basculer stratégie paper, voir risque 6D & ouvrir graphiques.", "Cambiar estrategia paper, ver riesgo 6D y abrir gráficos."),
    "最大持仓上限": ("Max Positions", "最大保有数", "최대 보유 수", "Max. Positionen", "Positions max", "Máx. posiciones"),
    "单标的仓位帽": ("Single-Name Cap", "単一銘柄上限", "단일 종목 한도", "Einzelpositions-Limit", "Plafond par titre", "Tope por activo"),
    "日内止损红线": ("Intraday Stop", "日中損切ライン", "일중 손절선", "Intraday-Stop", "Stop intrajournalier", "Stop intradía"),
    "样本历史窗口": ("History Window", "履歴ウィンドウ", "히스토리 창", "Historienfenster", "Fenêtre historique", "Ventana histórica"),
    "防御避险标的": ("Defensive Asset", "防御資産", "방어 자산", "Defensiv-Asset", "Actif défensif", "Activo defensivo"),
    "资产域类别": ("Asset Domain", "資産ドメイン", "자산 도메인", "Asset-Domäne", "Domaine d'actif", "Dominio activo"),
    "策略标的池（点击任意标的直连市场终端蓝组）": ("Universe (click symbol to sync Blue group)", "対象銘柄（クリックで青グループ連動）", "유니버스 (클릭 시 블루 그룹 연동)", "Universum (Klick sync. Blau)", "Univers (clic → groupe Bleu)", "Universo (clic → grupo Azul)"),
    "设为当前运行策略": ("Set Active Strategy", "稼働戦略に設定", "활성 전략으로 설정", "Als aktiv setzen", "Définir active", "Establecer activa"),
    "当前正在运行 ✓": ("Active ✓", "稼働中 ✓", "실행 중 ✓", "Aktiv ✓", "Active ✓", "Activa ✓"),
    "市场终端看图 →": ("Open in Terminal →", "端末で表示 →", "터미널에서 보기 →", "Im Terminal öffnen →", "Ouvrir au terminal →", "Abrir en terminal →"),
    "AlphaForge 体检": ("AlphaForge Check", "AlphaForge 診断", "AlphaForge 점검", "AlphaForge-Check", "Audit AlphaForge", "Chequeo AlphaForge"),
    "实时风控闸与账本对账": ("Risk Gates & Reconciliation", "リスクゲート・照合", "리스크 게이트·대사", "Risikogates & Abgleich", "Gardes & réconciliation", "Controles y conciliación"),
    "策略源码 / 规格明细": ("Source / Specification", "ソース / 仕様", "소스 / 명세", "Quellcode / Spezifikation", "Code / Spécification", "Código / Especificación"),
    "底部日志抽屉 (Ctrl+~)": ("Engine Drawer (Ctrl+~)", "下部ドロワー (Ctrl+~)", "하단 드로어 (Ctrl+~)", "Engine-Drawer (Ctrl+~)", "Tiroir moteur (Ctrl+~)", "Panel motor (Ctrl+~)"),
    "正在拉取六层风控与账本对账结果…": ("Loading 6-layer risk & reconciliation...", "6層リスク・照合結果取得中…", "6단계 리스크·대사 조회 중…", "Lade Risikogates & Abgleich...", "Chargement des contrôles...", "Cargando controles..."),
    "检查项 / 风控闸": ("Check / Gate", "点検項目 / ゲート", "점검 항목 / 게이트", "Prüfung / Gate", "Contrôle / Garde", "Control / Puerta"),
    "实时指标与说明": ("Live Status & Details", "状態・詳細", "실시간 지표·설명", "Status & Details", "Statut & détails", "Estado y detalles"),
    "选择策略后展示其完整参数配置或自定义 .py 源码。": ("Select a strategy to view config or custom .py source.", "戦略選択でパラメータまたは .py ソースを表示。", "전략 선택 시 설정 또는 .py 소스를 표시합니다.", "Strategie wählen für Config / .py-Quellcode.", "Sélectionnez une stratégie pour voir le code .py.", "Seleccione una estrategia para ver config / .py."),
    "Kill Switch 急停总闸": ("Kill Switch Gate", "Kill Switch 緊急停止", "Kill Switch 게이트", "Kill-Switch-Sperre", "Coupe-circuit Kill Switch", "Interruptor Kill Switch"),
    "已熔断": ("HALTED", "停止中", "차단됨", "GESTOPPT", "STOPPÉ", "DETENIDO"),
    "正常放行": ("ARMED / OK", "正常稼働", "정상", "NORMAL", "NORMAL", "NORMAL"),
    "全部开仓委托已硬件级阻断，保留平仓逃生通道": ("All new entries blocked; exits remain allowed.", "新規建玉を完全遮断。決済のみ許可。", "신규 진입 차단됨; 청산만 허용.", "Alle Einstiege gesperrt; Ausstiege erlaubt.", "Entrées bloquées ; sorties autorisées.", "Entradas bloqueadas; salidas permitidas."),
    "系统巡航中 · Alt+Shift+K 可毫秒急停": ("Healthy · Press Alt+Shift+K for instant halt.", "稼働中 · Alt+Shift+K で即時停止。", "운항 중 · Alt+Shift+K 즉시 정지.", "Aktiv · Alt+Shift+K für Not-Aus.", "Actif · Alt+Shift+K pour arrêt immédiat.", "Activo · Alt+Shift+K para parada."),
    "执行模式安全锁": ("Execution Safety Lock", "執行モードロック", "실행 모드 잠금", "Ausführungssperre", "Verrou d'exécution", "Bloqueo de ejecución"),
    "LIVE 实盘": ("LIVE", "実口座", "실거래", "LIVE", "RÉEL", "REAL"),
    "PAPER 模拟": ("PAPER", "デモ", "모의", "PAPER", "SIMUL.", "PAPER"),
    "实盘通道已解封，受六层风控限额约束": ("Live enabled under 6-layer risk caps.", "実取引有効（6層リスク制限下）。", "실거래 활성 (6단계 리스크 제한).", "Live aktiv unter 6-Schicht-Limits.", "Réel actif sous limites 6 niveaux.", "Real activo bajo límites 6 capas."),
    "默认锁定模拟撮合，零真实资金风险": ("Locked to paper mode — zero live capital at risk.", "デモ固定：実資金リスクゼロ。", "모의 체결 잠금 — 실자금 위험 없음.", "Auf Paper gesperrt — kein Echtgeldrisiko.", "Verrouillé en simulation — zéro risque réel.", "Bloqueado en paper — sin riesgo real."),
    "LLM 下单物理隔离": ("LLM Execution Isolation", "LLM注文の物理隔離", "LLM 주문 물리 격리", "LLM-Order-Isolation", "Isolation IA des ordres", "Aislamiento IA órdenes"),
    "已强制隔离": ("Enforced", "強制隔離済", "강제 격리", "Erzwungen", "Imposée", "Forzada"),
    "大模型与 MCP 仅只读复盘，绝无下单/划转写权限": ("LLM & MCP are strictly read-only — zero order permissions.", "LLM/MCP は読取専用、発注権限なし。", "LLM/MCP는 읽기 전용 — 주문 권한 없음.", "LLM & MCP nur lesend — keine Orderrechte.", "LLM & MCP en lecture seule sans droit d'ordre.", "LLM y MCP solo lectura, sin permiso de orden."),
    "组合回撤与时段状态": ("Drawdown & Session", "ドローダウン・市場時間", "낙폭 및 장 상태", "Drawdown & Session", "Drawdown & séance", "Drawdown y sesión"),
    "预警": ("WARN", "警告", "경고", "WARN", "ALERTE", "ALERTA"),
    "健康": ("HEALTHY", "健全", "양호", "GESUND", "SAIN", "SANO"),
    "账本与券商对账健康": ("Ledger Reconciliation", "台帳・証券照合", "원장·증권사 대사", "Kontenabgleich", "Réconciliation", "Conciliación"),
    "一致": ("SYNCED", "一致", "일치", "OK", "SYNC", "OK"),
    "漂移告警": ("DRIFT", "乖離警告", "불일치", "DRIFT", "ÉCART", "DESVÍO"),
    "本地模拟/券商持仓核对一致": ("Local ledger matches broker holdings.", "ローカル台帳と証券残高が一致。", "로컬 원장과 증권사 보유가 일치합니다.", "Lokales Buch entspricht Broker.", "Registre conforme au courtier.", "Registro coincide con bróker."),
    "检测到持仓或现金差异，请核查对账中心": ("Drift detected — inspect reconciliation center.", "差異を検知しました。照合画面を確認。", "불일치 감지 — 대사 센터를 확인하세요.", "Abweichung erkannt — bitte prüfen.", "Écart détecté — vérifier la réconciliation.", "Desvío detectado — revise conciliación."),
    "影子盲测晋升门禁": ("Shadow Promotion Gate", "シャドウ昇格ゲート", "섀도우 승격 게이트", "Shadow-Promotionsgate", "Porte de promotion", "Puerta de promoción"),
    "Ledoit-Wolf HAC z ≥ 1.65 且须人工二次确认方可晋升": ("Requires Ledoit-Wolf HAC z ≥ 1.65 & human approval.", "Ledoit-Wolf z ≥ 1.65 と手動承認が必須。", "Ledoit-Wolf z ≥ 1.65 및 수동 승인 필수.", "Benötigt LW-HAC z ≥ 1.65 & Freigabe.", "Requiert LW-HAC z ≥ 1.65 & validation humaine.", "Requiere LW-HAC z ≥ 1.65 y aprobación humana."),
    "Alpha-X 待机": ("Alpha-X Standby", "Alpha-X 待機", "Alpha-X 대기", "Alpha-X bereit", "Alpha-X veille", "Alpha-X espera"),
    "Route A 巡检中": ("Route A Monitoring", "Route A 監視中", "Route A 감시 중", "Route A überwacht", "Route A actif", "Route A vigilando"),
    "KILL 急停锁定": ("KILL LOCKED", "緊急停止中", "긴급정지 잠금", "NOT-AUS AKTIV", "ARRÊT VERROUILLÉ", "PARADA BLOQUEADA"),
    "模拟盘净值": ("Paper Equity", "デモ資産", "모의 자산", "Paper-Eigenkap.", "Équité Paper", "Capital Paper"),
    "动态约束": ("Dynamic", "動的制約", "동적 제약", "Dynamisch", "Dynamique", "Dinámico"),
    "动态": ("Dynamic", "動的", "동적", "Dynamisch", "Dynamique", "Dinámico"),
    "风控默认": ("Risk Default", "標準設定", "기본값", "Standard", "Défaut", "Predet."),
    "动态全市场标的池": ("Dynamic full-market universe", "動的フルマーケット銘柄", "동적 전체 시장 유니버스", "Dynamisches Gesamtuniversum", "Univers dynamique complet", "Universo dinámico completo"),
    "正在读取自定义 .py 沙箱源码…": ("Loading custom .py source...", "カスタム .py 読込中…", "커스텀 .py 소스 로딩 중…", "Lade .py-Quellcode...", "Chargement code .py...", "Cargando código .py..."),

    # ─── AlphaForge 科研防过拟合实验室 (AlphaForgeRigorPanel) ────────────────
    "防过拟合实验室": ("Anti-Overfit Lab", "過学習防止ラボ", "과최적화 방지 랩", "Overfit-Labor", "Labo anti-overfit", "Lab anti-sobreajuste"),
    "Stage-6 封王红线": ("Stage-6 Gate", "Stage-6 基準", "Stage-6 기준", "Stage-6-Gate", "Seuil Stage-6", "Umbral Stage-6"),
    "AST 尸检墓地拦截": ("AST Graveyard Hits", "AST 墓地ブロック", "AST 무덤 차단", "AST-Friedhof-Treffer", "Blocages AST", "Bloqueos AST"),
    "多重检验有效试验账": ("Effective Trials (N_eff)", "多重検定有効試行数", "다중검정 유효 시행", "Effektive Tests (N_eff)", "Essais effectifs", "Pruebas efectivas"),
    "3 槽位影子竞技场": ("3-Slot Shadow Arena", "3スロット競技場", "3슬롯 섀도우 아레나", "3-Slot-Shadow-Arena", "Arène 3 créneaux", "Arena 3 ranuras"),
    "因子公式防未来函数安检仪 & 法医尸检台": ("Lookahead Scanner & Factor Autopsy", "ルックアヘッド検査＆ファクター剖検", "미래참조 스캐너 & 팩터 부검", "Lookahead-Prüfer & Autopsie", "Scanner futur & autopsie", "Escáner lookahead y autopsia"),
    "通过篡改未来特征为 1e7 / 1e-7 / NaN 实测多截断点前缀不变性，100% 实证零前瞻泄漏并计算 GP2013 闭式最优平滑周期 τ*。": ("Perturbs future bars (1e7/1e-7/NaN) across cutoffs to prove prefix invariance & compute GP2013 optimal τ*.", "未来データを1e7/1e-7/NaNに置換し因果性を検証、GP2013最適τ*を算出。", "미래 데이터를 변조해 인과성 불변을 실증하고 GP2013 최적 τ*를 계산합니다.", "Stört Zukunftsdaten (1e7/1e-7/NaN) für Kausalitätsbeweis & GP2013-τ*.", "Perturbe le futur (1e7/1e-7/NaN) pour prouver la causalité et calculer τ*.", "Altera datos futuros (1e7/1e-7/NaN) para probar causalidad y τ*."),
    "待检验": ("Ready", "未検証", "대기", "Bereit", "Prêt", "Listo"),
    "输入 AlphaForge 因子表达式，如 cs_zscore(ret_5) 或 ts_ema(cs_rank(ret_20), 6)": ("Enter factor expression, e.g. cs_zscore(ret_5) or ts_ema(cs_rank(ret_20), 6)", "ファクター式を入力（例：cs_zscore(ret_5)）", "팩터 수식 입력 (예: cs_zscore(ret_5))", "Faktorformel eingeben, z.B. cs_zscore(ret_5)", "Saisir formule, ex. cs_zscore(ret_5)", "Ingrese fórmula, ej. cs_zscore(ret_5)"),
    "零未来函数实测": ("Test Lookahead", "因果性テスト", "미래참조 테스트", "Lookahead testen", "Tester causalité", "Probar causalidad"),
    "法医尸检 + τ*": ("Autopsy + τ*", "剖検 + τ*", "부검 + τ*", "Autopsie + τ*", "Autopsie + τ*", "Autopsia + τ*"),
    "送入影子竞技场": ("Send to Arena", "競技場へ登録", "아레나 등록", "In Arena senden", "Envoyer en arène", "Enviar a arena"),
    "示例:": ("Examples:", "例:", "예시:", "Beispiele:", "Exemples :", "Ejemplos:"),
    "横截面 5 期动量": ("5-Bar CS Mom", "5期横断モメンタム", "5기 횡단 모멘텀", "5P CS-Mom.", "Mom. CS 5P", "Mom. CS 5P"),
    "排序反转": ("Rank Reversal", "ランク反転", "순위 반전", "Rang-Umkehr", "Inversion rang", "Inversión rango"),
    "风险中性残差": ("Risk-Neutral Resid", "中立残差", "중립 잔차", "Risikoneutr. Res.", "Résidu neutre", "Residuo neutro"),
    "⚠ 未来函数拦截反例": ("⚠ Lookahead Fail Demo", "⚠ リーク検知デモ", "⚠ 미래참조 차단 예시", "⚠ Leak-Gegenbeispiel", "⚠ Démo fuite futur", "⚠ Demo fuga futura"),
    "点击「零未来函数实测」立即在真实面板上执行前缀因果扰动测试与正交增量 IC 评估。": ("Click 'Test Lookahead' to run prefix perturbation & orthogonal IC checks.", "「因果性テスト」を押してリーク検証と直交ICを評価。", "'미래참조 테스트'를 눌러 인과성 및 직교 IC를 평가하세요.", "Klicken Sie 'Lookahead testen' für Kausalität & IC.", "Cliquez sur 'Tester causalité' pour vérifier l'IC orthogonal.", "Pulse 'Probar causalidad' para evaluar IC ortogonal."),
    "点击「法医尸检 + τ*」执行严格样本内 (IS) 失效归因与 Gârleanu-Pedersen (2013) 闭式最优平滑周期求解。": ("Click 'Autopsy + τ*' for strict in-sample attribution & GP2013 closed-form τ*.", "「剖検 + τ*」でインサンプル要因分析とGP2013最適周期を算出。", "'부검 + τ*'로 표본 내 원인 분석 및 GP2013 최적 주기를 계산하세요.", "Klicken Sie 'Autopsie + τ*' für IS-Analyse & GP2013-τ*.", "Cliquez 'Autopsie + τ*' pour l'analyse IS et τ* GP2013.", "Pulse 'Autopsia + τ*' para análisis IS y τ* GP2013."),
    "因果前缀不变性 & 正交增量 IC": ("Prefix Invariance & Ortho IC", "因果不変性・直交IC", "인과 불변성·직교 IC", "Kausalität & Ortho-IC", "Causalité & IC ortho.", "Causalidad e IC orto."),
    "法医尸检报告 & GP2013 闭式 τ*": ("Factor Autopsy & GP2013 τ*", "剖検レポート & GP2013 τ*", "부검 리포트 & GP2013 τ*", "Autopsie & GP2013 τ*", "Rapport d'autopsie & τ*", "Autopsia y GP2013 τ*"),
    "3 槽位物理隔离影子盲测竞技场 (Shadow Paper Arena)": ("3-Slot Isolated Shadow Paper Arena", "3スロット隔離シャドウ競技場", "3슬롯 격리 섀도우 아레나", "Isolierte 3-Slot-Shadow-Arena", "Arène shadow isolée (3 slots)", "Arena sombra aislada (3 ranuras)"),
    "同一时刻同一报价同步虚拟撮合对比基准槽，按 Ledoit-Wolf (2008) HAC z ≥ 1.65 与滑点预算打分；严禁静默实盘晋升。": ("Synchronized paper fills vs benchmark, scored by Ledoit-Wolf HAC z ≥ 1.65. No silent live promotion.", "同一価格でベンチマークと比較、LW HAC z ≥ 1.65 で評価。自動実口座昇格禁止。", "동일 호가 기준 모의 체결 후 LW HAC z ≥ 1.65 평가. 자동 실거래 승격 금지.", "Synchrones Paper-Matching vs. Benchmark (LW-HAC z ≥ 1.65). Kein Auto-Live.", "Simulations synchronisées vs benchmark (LW-HAC z ≥ 1.65). Pas de promo live auto.", "Simulación sincronizada vs benchmark (LW-HAC z ≥ 1.65). Sin promoción auto."),
    "推进影子步进 (+1 Step)": ("Step Arena (+1)", "1ステップ進める (+1)", "스텝 진행 (+1)", "Schritt (+1)", "Avancer (+1)", "Avanzar (+1)"),
    "重算 Ledoit-Wolf 排行": ("Rank (Ledoit-Wolf)", "LW ランク再計算", "LW 순위 재계산", "LW-Ranking neu", "Recalculer rang LW", "Recalcular ranking LW"),
    "暂无入槽挑战者 · 点击上方「送入影子竞技场」将通过防泄漏检验的因子加入 3 槽位盲测": ("No challengers yet — send a verified factor above to enroll.", "まだ登録なし。上の「競技場へ登録」で検証済ファクターを追加。", "등록된 챌린저 없음 — 검증 통과 팩터를 등록하세요.", "Noch keine Kandidaten — geprüften Faktor oben senden.", "Aucun challenger — envoyez un facteur vérifié.", "Sin retadores — envíe un factor verificado."),
    "槽位": ("Slot", "枠", "슬롯", "Slot", "Slot", "Ranura"),
    "挑战者配方/表达式": ("Challenger Formula", "挑戦者式", "도전자 수식", "Formel", "Formule challenger", "Fórmula retador"),
    "步数": ("Steps", "歩数", "스텝", "Schritte", "Étapes", "Pasos"),
    "虚拟净值": ("Shadow Eq", "仮想資産", "가상 자산", "Shadow-EK", "Équité simulée", "Capital sombra"),
    "实测滑点": ("Slippage", "スリッページ", "슬리피지", "Slippage", "Slippage", "Deslizamiento"),
    "晋升门禁": ("Gate", "昇格判定", "승격 게이트", "Gate", "Statut", "Puerta"),
    "安全锁：paper_only=true · live_unlock_allowed=false（仅人类在审批闸门二次确认后方可进入实盘候选）": ("Safety lock: paper_only=true · live_unlock_allowed=false (human approval required).", "安全ロック：paper_only=true · live_unlock_allowed=false（手動承認必須）。", "안전 잠금: paper_only=true · live_unlock_allowed=false (수동 승인 필수).", "Sicherheitssperre: paper_only=true · live_unlock_allowed=false.", "Verrou : paper_only=true · live_unlock_allowed=false (validation humaine).", "Bloqueo: paper_only=true · live_unlock_allowed=false (aprobación humana)."),
    "AST 规范化尸检墓地（Autopsy Graveyard）": ("AST Autopsy Graveyard", "AST 剖検墓地", "AST 부검 무덤", "AST-Autopsie-Friedhof", "Cimetière AST", "Cementerio AST"),
    "AST 尸检墓地当前为空（淘汰的纯噪声因子会自动葬入并 0 算力拦截同构变体）": ("Graveyard is empty — rejected noise factors are hashed here to block clones at zero compute.", "現在空です。淘汰されたノイズ因子は自動登録され同型を即座に遮断。", "비어 있음 — 탈락한 노이즈 팩터를 해시로 저장해 유사 변형을 차단합니다.", "Leer — verworfene Rauschfaktoren werden hier gehasht.", "Vide — les facteurs rejetés y sont hachés.", "Vacío — los factores descartados se indexan aquí."),
    "AST 指纹": ("AST Hash", "AST指紋", "AST 해시", "AST-Hash", "Hash AST", "Hash AST"),
    "证伪根因": ("Failure Cause", "棄却理由", "기각 사유", "Ursache", "Cause", "Causa"),
    "原始表达式": ("Expression", "元式", "원본 수식", "Ausdruck", "Expression", "Expresión"),
    "拦截次数": ("Blocks", "遮断回数", "차단 수", "Treffer", "Blocages", "Bloqueos"),
    "等待后端重载": ("Awaiting reload", "再読込待ち", "리로드 대기", "Warte auf Reload", "En attente", "Esperando recarga"),
    "重启 8770 看板生效": ("Restart port 8770", "8770再起動が必要", "8770 재시작 필요", "Port 8770 neu starten", "Redémarrer 8770", "Reiniciar 8770"),
    "0 / 3 槽位": ("0 / 3 slots", "0 / 3 枠", "0 / 3 슬롯", "0 / 3 Slots", "0 / 3 créneaux", "0 / 3 ranuras"),
    "等权买入持有基准槽": ("Equal-weight buy-and-hold", "等金額バイ＆ホールド基準", "동일비중 매수보유 기준", "Gleichgew. Buy & Hold", "Benchmark équipondéré", "Benchmark equiponderado"),
    "基准对照": ("Benchmark", "基準", "벤치마크", "Benchmark", "Référence", "Referencia"),
    "待人工批": ("Pending Review", "承認待ち", "승인 대기", "Offen", "En attente", "Pendiente"),
    "盲测中": ("Blind Testing", "ブラインド検証中", "블라인드 중", "Im Blindtest", "Test aveugle", "Prueba ciega"),
    "请先输入因子公式": ("Enter a factor formula first", "先にファクター式を入力", "먼저 수식을 입력하세요", "Erst Formel eingeben", "Saisir une formule d'abord", "Ingrese una fórmula primero"),
    "检验中…": ("Testing...", "検証中…", "검증 중…", "Prüfe...", "Test en cours...", "Probando..."),
    "请求失败": ("Request failed", "リクエスト失敗", "요청 실패", "Anfrage fehlgeschlagen", "Échec requête", "Solicitud fallida"),
    "已拦截 · 语法/非法前瞻算子": ("BLOCKED · Invalid/lookahead op", "遮断 · 不正/未来参照", "차단 · 구문/미래참조", "BLOCK · Unzul. Operator", "BLOQUÉ · op. interdit", "BLOQ. · op. inválido"),
    "PASS · 零未来函数通过": ("PASS · Zero Lookahead", "PASS · 因果性合格", "PASS · 미래참조 없음", "PASS · Kein Lookahead", "PASS · Zéro fuite", "PASS · Sin fuga futura"),
    "BLOCK · 检测到未来函数泄漏": ("BLOCK · Lookahead Detected", "BLOCK · 未来参照検知", "BLOCK · 미래참조 감지", "BLOCK · Lookahead erkannt", "BLOQUÉ · Fuite détectée", "BLOQ. · Fuga detectada"),
    "BLOCK · 命中 AST 尸检墓地": ("BLOCK · Matched AST Graveyard", "BLOCK · 墓地ハッシュ一致", "BLOCK · AST 무덤 일치", "BLOCK · Friedhof-Treffer", "BLOQUÉ · Match cimetière", "BLOQ. · Match cementerio"),
    "WEAK · 因果合规但信号偏弱": ("WEAK · Causal but low IC", "WEAK · 因果合格/信号弱", "WEAK · 인과 적합/신호 약함", "WEAK · Kausal, schwach", "FAIBLE · Causal mais faible", "DÉBIL · Causal pero débil"),
    "正在样本内 (IS 前 70% 截段) 执行法医尸检…": ("Running in-sample autopsy (first 70%)...", "インサンプル剖検を実行中 (前半70%)…", "표본 내 부검 실행 중 (앞 70%)…", "Führe IS-Autopsie aus (erste 70%)...", "Autopsie en échantillon (70 %)...", "Ejecutando autopsia IS (70 %)..."),

    # ─── 底部抽屉 & 平铺分屏 (EngineDockDrawer & TilingWorkspaceHost) ───────
    "模拟持仓": ("Paper Positions", "デモ建玉", "모의 포지션", "Paper-Positionen", "Positions Paper", "Posiciones Paper"),
    "活动委托": ("Open Orders", "有効注文", "미체결 주문", "Offene Orders", "Ordres ouverts", "Órdenes abiertas"),
    "成交回报": ("Fills", "約定履歴", "체결 내역", "Ausführungen", "Exécutions", "Ejecuciones"),
    "引擎日志": ("Engine Logs", "エンジンログ", "엔진 로그", "Engine-Logs", "Journaux moteur", "Registros motor"),
    "风控对账": ("Reconcile", "リスク照合", "리스크 대사", "Abgleich", "Réconciliation", "Conciliación"),
    "引擎监控台就绪 · 按 Ctrl+~ 展开/收起": ("Engine console ready · Ctrl+~ to toggle", "エンジン監視準備完了 · Ctrl+~ で開閉", "엔진 콘솔 준비됨 · Ctrl+~ 토글", "Engine-Konsole bereit · Ctrl+~", "Console prête · Ctrl+~", "Consola lista · Ctrl+~"),
    "▲ 展开 (Ctrl+~)": ("▲ Expand (Ctrl+~)", "▲ 開く (Ctrl+~)", "▲ 펼치기 (Ctrl+~)", "▲ Öffnen (Ctrl+~)", "▲ Ouvrir (Ctrl+~)", "▲ Expandir (Ctrl+~)"),
    "▼ 收起 (Ctrl+~)": ("▼ Collapse (Ctrl+~)", "▼ 閉じる (Ctrl+~)", "▼ 접기 (Ctrl+~)", "▼ Einklappen (Ctrl+~)", "▼ Réduire (Ctrl+~)", "▼ Contraer (Ctrl+~)"),
    "订单ID": ("Order ID", "注文ID", "주문 ID", "Order-ID", "ID Ordre", "ID Orden"),
    "当前券商实盘暂无持仓": ("No live broker positions", "実口座ポジションなし", "실거래 보유 없음", "Keine Live-Positionen", "Aucune position réelle", "Sin posiciones reales"),
    "券商": ("Broker", "証券", "증권사", "Broker", "Courtier", "Bróker"),
    "实盘股数": ("Live Qty", "実保有数", "실보유 수량", "Live-Menge", "Qté réelle", "Cant. real"),
    "持仓量": ("Position", "数量", "보유량", "Bestand", "Quantité", "Posición"),
    "成交时间": ("Fill Time", "約定時刻", "체결 시각", "Zeit", "Heure", "Hora"),
    "滑点/备注": ("Slippage / Note", "滑落/備考", "슬리피지/비고", "Slippage / Notiz", "Slippage / Note", "Desliz. / Nota"),
    "实时事件消息": ("Event Message", "イベント内容", "이벤트 메시지", "Ereignis", "Message événement", "Mensaje evento"),
    "加载风控与对账健康态…": ("Loading risk & reconciliation...", "リスク・照合状態取得中…", "리스크·대사 상태 로딩 중…", "Lade Abgleich...", "Chargement...", "Cargando..."),
    "点击切换色标联动组（同色面板实时同步标的与十字光标）": ("Click to cycle link color group (syncs symbol & crosshair)", "色連動グループ切替（銘柄・クロスヘア同期）", "색상 연동 그룹 전환 (종목·십자선 동기화)", "Farbgruppe wechseln (Symbol & Fadenkreuz)", "Changer le groupe de couleur", "Cambiar grupo de color"),
    "左右拆分面板": ("Split Vertically", "左右に分割", "좌우 분할", "Vertikal teilen", "Scinder verticalement", "Dividir verticalmente"),
    "上下拆分面板": ("Split Horizontally", "上下に分割", "상하 분할", "Horizontal teilen", "Scinder horizontalement", "Dividir horizontalmente"),
    "还原分屏布局": ("Restore Split", "分割を復元", "분할 복원", "Teilung wiederher.", "Restaurer", "Restaurar"),
    "最大化聚焦此面板": ("Maximize Pane", "最大化表示", "패널 최대화", "Maximieren", "Agrandir", "Maximizar"),
    "关闭此面板": ("Close Pane", "パネルを閉じる", "패널 닫기", "Schließen", "Fermer", "Cerrar"),

    # ─── 首次启动向导 (FirstRunSetupWindow) ──────────────────────────────────
    "PrismQuant · 首次启动向导": ("PrismQuant · First-Run Setup", "PrismQuant · 初回セットアップ", "PrismQuant · 초기 설정", "PrismQuant · Ersteinrichtung", "PrismQuant · Configuration initiale", "PrismQuant · Configuración inicial"),
    "1. 一体机引擎自检": ("1. Engine Self-Check", "1. エンジン診断", "1. 엔진 자가진단", "1. Engine-Check", "1. Vérification moteur", "1. Autochequeo motor"),
    "2. 选择身份与工作区": ("2. Profile & Workspace", "2. 用途と画面選択", "2. 역할 및 작업공간", "2. Profil & Workspace", "2. Profil & espace", "2. Perfil y espacio"),
    "3. 外观与安全策略": ("3. Theme & Security", "3. 外観・セキュリティ", "3. 테마 및 보안", "3. Design & Sicherheit", "3. Thème & sécurité", "3. Tema y seguridad"),
    "4. 启动量化工作站": ("4. Launch Workstation", "4. ワークステーション起動", "4. 워크스테이션 시작", "4. Starten", "4. Lancer", "4. Iniciar"),
    "本地托管 Python 引擎": ("Managed Local Python Engine", "ローカル管理 Python エンジン", "로컬 관리 Python 엔진", "Lokale Python-Engine", "Moteur Python local", "Motor Python local"),
    "正在检测并自动唤醒本地量化引擎…": ("Detecting & waking local quant engine...", "ローカルエンジンを起動・確認中…", "로컬 퀀트 엔진 확인 및 시작 중…", "Suche & starte lokale Engine...", "Détection et démarrage du moteur...", "Detectando e iniciando motor..."),
    "重试": ("Retry", "再試行", "재시도", "Erneut", "Réessayer", "Reintentar"),
    "稍后配置，直接以新手模拟模式进入": ("Skip — enter Beginner Paper Mode", "スキップしてデモモードで開始", "건너뛰고 모의 모드로 시작", "Überspringen — Paper-Modus", "Passer — mode simulation", "Omitir — modo paper"),
    "启动 PrismQuant 工作站": ("Launch PrismQuant", "PrismQuant を起動", "PrismQuant 시작", "PrismQuant starten", "Lancer PrismQuant", "Iniciar PrismQuant"),
    "欢迎使用 PrismQuant 桌面工作站": ("Welcome to PrismQuant", "PrismQuant へようこそ", "PrismQuant에 오신 것을 환영합니다", "Willkommen bei PrismQuant", "Bienvenue dans PrismQuant", "Bienvenido a PrismQuant"),
    "界面外观与本地安全策略": ("Appearance & Local Security", "外観・ローカル保護", "테마 및 로컬 보안", "Design & lokale Sicherheit", "Apparence & sécurité", "Apariencia y seguridad"),
    "视觉主题": ("Theme", "テーマ", "테마", "Design", "Thème", "Tema"),
    "深色碳墨 (推荐)": ("Dark Carbon (Rec.)", "ダーク（推奨）", "다크 (권장)", "Dunkel (Empf.)", "Sombre (rec.)", "Oscuro (rec.)"),
    "浅色云雾": ("Light Mist", "ライト", "라이트", "Hell", "Clair", "Claro"),
    "界面语言": ("Language", "表示言語", "표시 언어", "Sprache", "Langue", "Idioma"),
    "一切准备就绪": ("All Set", "準備完了", "준비 완료", "Alles bereit", "Tout est prêt", "Todo listo"),
    "运行引擎": ("Engine", "エンジン", "엔진", "Engine", "Moteur", "Motor"),
    "工作区视角": ("Workspace", "ワークスペース", "작업공간", "Workspace", "Espace", "Espacio"),
    "外观与语言": ("Theme & Language", "外観と言語", "테마 및 언어", "Design & Sprache", "Thème & langue", "Tema e idioma"),
    "安全门禁": ("Security", "セキュリティ", "보안", "Sicherheit", "Sécurité", "Seguridad"),
    "快捷提示": ("Tip", "ヒント", "팁", "Tipp", "Astuce", "Consejo"),
    "本地托管量化引擎": ("Local Quant Engine", "ローカルクオンツエンジン", "로컬 퀀트 엔진", "Lokale Quant-Engine", "Moteur quant local", "Motor quant local"),
    "管理员用户名 (如 admin)": ("Admin username (e.g. admin)", "管理者名（例：admin）", "관리자 ID (예: admin)", "Admin-Name (z.B. admin)", "Nom admin (ex. admin)", "Usuario admin (ej. admin)"),
    "设置密码（至少 8 位）": ("Password (min 8 chars)", "パスワード（8文字以上）", "비밀번호 (8자 이상)", "Passwort (mind. 8 Zeichen)", "Mot de passe (8 min.)", "Contraseña (mín. 8)"),
    "确认密码": ("Confirm password", "パスワード確認", "비밀번호 확인", "Passwort bestätigen", "Confirmer le mot de passe", "Confirmar contraseña"),
    "管理员密码长度至少需要 8 位。": ("Password must be at least 8 characters.", "パスワードは8文字以上必要です。", "비밀번호는 8자 이상이어야 합니다.", "Passwort muss mind. 8 Zeichen haben.", "Le mot de passe exige 8 caractères.", "La contraseña debe tener al menos 8 caracteres."),
    "两次输入的管理员密码不一致，请核对。": ("Passwords do not match.", "パスワードが一致しません。", "비밀번호가 일치하지 않습니다.", "Passwörter stimmen nicht überein.", "Les mots de passe diffèrent.", "Las contraseñas no coinciden."),
    "双核原生量化工作站\n市场分析终端 × 量化引擎": ("Dual-Core Quant Workstation\nMarket Terminal × Quant Engine", "デュアルコア端末\nマーケット × クオンツエンジン", "듀얼코어 워크스테이션\n마켓 터미널 × 퀀트 엔진", "Dual-Core Workstation\nTerminal × Quant-Engine", "Station bi-cœur\nTerminal × Moteur Quant", "Estación dual\nTerminal × Motor Quant"),
    "正在唤醒本地 PrismQuant 量化引擎…": ("Starting local PrismQuant engine...", "ローカルエンジンを起動中…", "로컬 엔진 시작 중…", "Starte lokale Engine...", "Démarrage du moteur local...", "Iniciando motor local..."),
    "本地量化引擎与看板已在线 (127.0.0.1)": ("Local engine & dashboard online (127.0.0.1)", "ローカルエンジン稼働中 (127.0.0.1)", "로컬 엔진 온라인 (127.0.0.1)", "Lokale Engine online (127.0.0.1)", "Moteur local en ligne (127.0.0.1)", "Motor local en línea (127.0.0.1)"),
    "引擎仍在初始化中（可继续配置，进入主窗后会自动续连）": ("Engine initializing — continue setup and it will connect automatically.", "初期化中です。このまま設定を続けてください。", "초기화 중입니다. 계속 설정하면 자동 연결됩니다.", "Engine startet noch — automatische Verbindung folgt.", "Initialisation en cours — connexion automatique.", "Inicializando — se conectará automáticamente."),
    "检测到这是你首次启动本机桌面端。已完成零配置安全隔离：所有实盘通道默认上锁，全程可零资金风险体验完整引擎。": ("First launch detected. Zero-config sandbox enabled: live trading locked by default so you can explore risk-free.", "初回起動です。実口座は初期ロックされており安全に試用できます。", "최초 실행입니다. 실거래가 기본 잠금되어 안전하게 체험할 수 있습니다.", "Erster Start erkannt. Live-Handel ist sicher gesperrt.", "Premier lancement. Trading réel verrouillé par défaut.", "Primer inicio. Operaciones reales bloqueadas por defecto."),
    "内置一体机引擎与零依赖运行": ("All-in-One Embedded Engine", "内蔵オールインワンエンジン", "내장 올인원 엔진", "Integrierte Engine", "Moteur embarqué tout-en-un", "Motor integrado todo en uno"),
    "双核专业工作区：市场终端 × 量化引擎": ("Dual Workspaces: Market Terminal × Quant Engine", "2つの専門画面：マーケット × エンジン", "이중 작업공간: 마켓 × 퀀트 엔진", "Doppel-Workspace: Terminal × Engine", "Double espace : Terminal × Moteur", "Doble espacio: Terminal × Motor"),
    "AlphaForge 抗过拟合与零未来函数护城河": ("AlphaForge Anti-Overfitting & Lookahead Guard", "AlphaForge 過学習防止・因果性ガード", "AlphaForge 과최적화 방지·미래참조 차단", "AlphaForge Overfit- & Lookahead-Schutz", "Protection anti-overfit AlphaForge", "Guardia anti-sobreajuste AlphaForge"),
    "选择你的使用身份与默认首屏": ("Choose Your Role & Default Workspace", "用途と初期画面を選択", "역할 및 기본 화면 선택", "Rolle & Startansicht wählen", "Choisissez votre profil", "Elija su perfil y vista"),
    "纯新手模拟护航（推荐首次体验）": ("Beginner Paper Guide (Recommended)", "初心者ガイド（推奨）", "초보자 모의 가이드 (권장)", "Einsteiger-Modus (Empf.)", "Guide débutant (rec.)", "Guía principiante (rec.)"),
    "市场分析与订单流交易员": ("Market Analysis & Order Flow Trader", "マーケット分析・オーダーフロー", "시장 분석 및 오더플로우", "Marktanalyse & Orderflow", "Analyse & flux d'ordres", "Análisis y flujo de órdenes"),
    "专业量化引擎与科研开发者": ("Quant Engineer & Researcher", "クオンツ開発・リサーチャー", "퀀트 엔지니어 및 리서처", "Quant-Entwickler & Forscher", "Ingénieur & chercheur quant", "Ingeniero e investigador quant"),
    "本机 127.0.0.1 默认免密直通，避免繁琐登录弹窗；如电脑为多人共用，也可在此一键开启管理员密码保护。": ("Localhost (127.0.0.1) allows frictionless access by default. Enable admin password protection on shared PCs.", "ローカル(127.0.0.1)は標準でパスワード不要。共有PCでは有効化できます。", "로컬(127.0.0.1)은 기본 무비밀번호이며 공유 PC에서는 잠금을 켤 수 있습니다.", "Localhost (127.0.0.1) ohne Passwort. Optional sperrbar.", "Accès local sans mot de passe. Verrouillage optionnel.", "Acceso local sin contraseña. Protección opcional."),
    "确认以下初始配置，点击下方按钮立即进入 PrismQuant 原生双核工作站。": ("Review your settings and launch PrismQuant Workstation.", "設定を確認して PrismQuant を起動してください。", "설정을 확인하고 PrismQuant를 시작하세요.", "Einstellungen prüfen und PrismQuant starten.", "Vérifiez vos réglages et lancez PrismQuant.", "Revise los ajustes e inicie PrismQuant."),
    "本地引擎守护日志 (backend_managed.log)": ("Engine Guardian Log (backend_managed.log)", "守護ログ (backend_managed.log)", "엔진 가디언 로그 (backend_managed.log)", "Guardian-Log (backend_managed.log)", "Journal gardien (backend_managed.log)", "Registro guardián (backend_managed.log)"),
    "PrismQuant 已留存在后台运行": ("PrismQuant is running in background", "PrismQuant はバックグラウンド稼働中", "PrismQuant 백그라운드 실행 중", "PrismQuant läuft im Hintergrund", "PrismQuant tourne en arrière-plan", "PrismQuant sigue en segundo plano"),
    "弹出独立副窗 · 图表与 EMS 下单台 (红组联动)": ("Pop-out Charts & EMS Ticket (Red link)", "独立ウィンドウ · チャート/EMS", "팝아웃 · 차트 및 EMS 주문", "Pop-out Charts & EMS", "Fenêtre Graphique & EMS", "Ventana Gráficos y EMS"),
    "弹出独立副窗 · 美股期权链与 Greeks 曲面 (红组联动)": ("Pop-out US Options Chain & Greeks (Red link)", "独立ウィンドウ · 米国株オプション", "팝아웃 · 미국 옵션 및 Greeks", "Pop-out US-Optionen & Greeks", "Fenêtre Options US & Greeks", "Ventana Opciones US y Greeks"),
    "弹出独立副窗 · 组合风控 VaR 与实时对账中心": ("Pop-out Portfolio VaR & Reconciliation", "独立ウィンドウ · VaR/照合", "팝아웃 · VaR 및 대사", "Pop-out VaR & Abgleich", "Fenêtre VaR & réconciliation", "Ventana VaR y conciliación"),
    "弹出独立副窗 · Multi-Pod 组合与 Execution Alpha/TCA": ("Pop-out Multi-Pod & Execution Alpha/TCA", "独立ウィンドウ · Multi-Pod/TCA", "팝아웃 · Multi-Pod & TCA", "Pop-out Multi-Pod & TCA", "Fenêtre Multi-Pod & TCA", "Ventana Multi-Pod y TCA"),
    "弹出独立副窗 · Lumen Time-Machine 逐帧复盘影院": ("Pop-out Time-Machine Replay Theater", "独立ウィンドウ · リプレイ", "팝아웃 · 리플레이 극장", "Pop-out Replay-Kino", "Fenêtre Replay", "Ventana Repetición"),
    "已进入新手引导模式，已展开顶部引导条并启动 5 步配置向导": ("Entered Beginner Guide Mode and opened setup wizard.", "初心者ガイドモードを開始しました。", "초보자 가이드 모드를 시작했습니다.", "Einsteiger-Modus & Assistent geöffnet.", "Mode débutant et assistant ouverts.", "Modo principiante y asistente abiertos."),
    "本机 127.0.0.1 免密直通（模拟盘安全锁开启）": ("Passwordless localhost (Paper safety lock ON)", "ローカル直通（デモ保護ON）", "로컬 무비밀번호 (모의 안전잠금 ON)", "Passwortloser Localhost (Paper-Sperre AN)", "Localhost libre (verrou paper actif)", "Localhost libre (bloqueo paper activo)"),
    "为本机工作站启用本地管理员密码保护（开启后下次启动将要求登录，本次自动登录直进主窗）": ("Enable local admin password (required on next launch)", "ローカル管理者パスワードを有効化", "로컬 관리자 비밀번호 활성화", "Lokales Admin-Passwort aktivieren", "Activer mot de passe admin local", "Activar contraseña admin local"),
    "当前策略：本机 127.0.0.1 免密直通（随时可在「设置 → 安全金库与账户」中开启密码与 2FA 保护）。": ("Current: passwordless localhost. Enable password & 2FA anytime in Settings → Security.", "現在：ローカル直通。設定→セキュリティでいつでも保護を有効化可能。", "현재: 로컬 무비밀번호. 설정→보안에서 언제든 2FA를 켤 수 있습니다.", "Aktuell: ohne Passwort. Jederzeit in Einstellungen → Sicherheit änderbar.", "Actuel : libre. Protégeable dans Réglages → Sécurité.", "Actual: libre. Protegible en Ajustes → Seguridad."),
    "顶栏随时切「市场终端 / 量化引擎 / AlphaForge」· 按 Ctrl+~ 随时展开底部委托与日志抽屉": ("Switch Market Terminal / Quant Engine / AlphaForge in the top bar · Ctrl+~ toggles bottom drawer", "上部バーで画面切替 · Ctrl+~ で下部ドロワー開閉", "상단 바에서 화면 전환 · Ctrl+~ 하단 드로어 토글", "Oben zwischen Modulen wechseln · Ctrl+~ Drawer", "Barre haute : changer d'espace · Ctrl+~ tiroir", "Barra superior: cambiar módulo · Ctrl+~ panel"),
    "融合 FlowSurface 风格可分屏停靠 + 4 色标联动看板，与 VeighNa 风格策略生命周期主控台 + Ctrl+~ 实时底部引擎抽屉。": ("Combines tiling color-linked market panes with a strategy lifecycle console and Ctrl+~ live drawer.", "分割・色連動マーケット端末と戦略管理コンソールを統合。", "분할 색상 연동 마켓 터미널과 전략 콘솔을 통합했습니다.", "Kombiniert Kachel-Marktterminal mit Strategie-Konsole.", "Combine panneaux liés et console de stratégies.", "Combina paneles enlazados y consola de estrategias."),
    "内置多截断点前缀不变性安检仪、Purged-WF / CPCV-PBO / DSR 门禁、AST 因子尸检墓地与 3 槽位影子盲测竞技场。": ("Includes prefix-invariance lookahead tests, PBO/DSR gates, AST graveyard & 3-slot shadow arena.", "因果性検査、PBO/DSRゲート、AST墓地、3スロット競技場を内蔵。", "인과성 검사, PBO/DSR 게이트, AST 무덤, 3슬롯 아레나 내장.", "Inkl. Lookahead-Tests, PBO/DSR, AST-Friedhof & Shadow-Arena.", "Inclut tests de causalité, PBO/DSR, cimetière AST et arène.", "Incluye pruebas lookahead, PBO/DSR, cementerio AST y arena."),
    "默认进入「市场终端」并展开顶部新手任务条，全程锁定 $10,000 模拟盘，支持零 API 体验行情与策略演练。": ("Starts in Market Terminal with $10,000 paper mode locked — zero API keys needed.", "マーケット端末・$10,000デモ固定で開始。API不要。", "마켓 터미널·$10,000 모의 고정으로 시작. API 불필요.", "Startet im Terminal mit $10.000 Paper-Konto ohne API-Keys.", "Démarre au Terminal avec 10 000 $ simulés sans clé API.", "Inicia en Terminal con $10,000 paper sin claves API."),
    "默认进入「Market Terminal」多面板停靠工作区（K线 / L1-L2 盘口 / OPRA 期权链 / 12 板块热力图色标联动）。": ("Starts in Market Terminal (Charts, L1/L2 Book, Options Chain & Heatmap).", "Market Terminal で開始（チャート・板・オプション・ヒートマップ）。", "Market Terminal에서 시작 (차트·호가·옵션·히트맵).", "Startet im Market Terminal (Chart, Buch, Optionen, Heatmap).", "Démarre sur Market Terminal (Graphique, carnet, options).", "Inicia en Market Terminal (Gráfico, libro, opciones)."),
    "默认进入「Quant Engine」策略运行主控台 + 底部委托/持仓/日志抽屉，直连 AlphaForge 防泄漏与影子竞技场。": ("Starts in Quant Engine with live drawer and direct AlphaForge Lab access.", "Quant Engine と下部ドロワーで開始。AlphaForge 直結。", "Quant Engine과 하단 드로어로 시작. AlphaForge 직결.", "Startet in Quant Engine inkl. Drawer & AlphaForge.", "Démarre sur Quant Engine avec tiroir & AlphaForge.", "Inicia en Quant Engine con panel y AlphaForge."),
    "市场分析交易员 → 默认开启 Market Terminal 多面板停靠画布": ("Trader → Market Terminal tiling canvas", "トレーダー → Market Terminal", "트레이더 → Market Terminal", "Trader → Market Terminal", "Trader → Market Terminal", "Trader → Market Terminal"),
    "专业量化工程师 → 默认开启 Quant Engine 策略运行台 + AlphaForge": ("Quant Engineer → Quant Engine + AlphaForge", "クオンツ開発 → Quant Engine + AlphaForge", "퀀트 엔지니어 → Quant Engine + AlphaForge", "Quant-Entwickler → Quant Engine + AlphaForge", "Quant → Quant Engine + AlphaForge", "Quant → Quant Engine + AlphaForge"),
    "纯新手模拟护航 → 默认开启 Market Terminal + 新手护航条 + 模拟盘锁定": ("Beginner → Market Terminal + Guide + Paper Lock", "初心者 → 端末 + ガイド + デモ保護", "초보자 → 터미널 + 가이드 + 모의 잠금", "Einsteiger → Terminal + Guide + Paper", "Débutant → Terminal + Guide + Paper", "Principiante → Terminal + Guía + Paper"),
    "进入主窗后随时可在顶栏一键切换全部工作区，这里仅决定你的首屏起点与护航级别。": ("You can switch workspaces anytime from the top bar; this sets your starting view.", "起動後も上部バーからいつでも全画面へ切替可能です。", "실행 후 언제든 상단에서 전환 가능하며 기본 시작 화면만 정합니다.", "Jederzeit oben umschaltbar; dies wählt nur den Start.", "Modifiable à tout moment en haut ; définit la vue initiale.", "Cambiables arriba en cualquier momento; define la vista inicial."),
    "。数据隔离保存在本机用户目录，无需手动配置 Python 环境变量。": (". Isolated in your local user folder — no Python setup needed.", "。ユーザー領域に隔離保存され Python 設定は不要です。", "· 사용자 폴더에 격리 저장되며 Python 설정이 필요 없습니다.", ". Lokal isoliert gespeichert — kein Python-Setup nötig.", ". Isolé en local — aucune configuration Python requise.", ". Aislado en local — sin configurar Python."),
    "> 弹出独立副窗 · 美股期权链与 Greeks": ("> Pop-out US Options & Greeks", "> 独立米国株オプション", "> 팝아웃 미국 옵션/Greeks", "> Pop-out US-Optionen", "> Fenêtre Options US", "> Ventana Opciones US"),
    "> 弹出独立副窗 · 组合风控与实时对账": ("> Pop-out Risk & Reconciliation", "> 独立リスク・照合", "> 팝아웃 리스크·대사", "> Pop-out Risiko/Abgleich", "> Fenêtre Risque/Réconcil.", "> Ventana Riesgo/Concil."),
    "> 弹出独立副窗 · Multi-Pod & TCA 治理台": ("> Pop-out Multi-Pod & TCA", "> 独立 Multi-Pod & TCA", "> 팝아웃 Multi-Pod & TCA", "> Pop-out Multi-Pod/TCA", "> Fenêtre Multi-Pod/TCA", "> Ventana Multi-Pod/TCA"),
    "> 打开通知中心": ("> Open Notifications", "> 通知センターを開く", "> 알림 센터 열기", "> Meldungen öffnen", "> Ouvrir notifications", "> Abrir notificaciones"),
    "> 启动 5 步出厂引导向导": ("> Launch Setup Wizard", "> 初期設定ウィザード", "> 초기 설정 마법사 실행", "> Assistent starten", "> Lancer l'assistant", "> Abrir asistente"),
    "> 呼出 Lumen AI Co-Pilot 指挥官": ("> Open Lumen AI Co-Pilot", "> Lumen AI Co-Pilot を開く", "> Lumen AI Co-Pilot 열기", "> Lumen AI Co-Pilot öffnen", "> Ouvrir Lumen AI Co-Pilot", "> Abrir Lumen AI Co-Pilot"),
    "已最小化至右下角系统托盘继续守护引擎与盯盘，点击此处或托盘图标可随时恢复窗口。": ("Minimized to tray. Engine Guardian remains active — click tray icon to restore.", "トレイに格納中。アイコンからいつでも復元できます。", "트레이로 최소화됨. 아이콘을 눌러 언제든 복원하세요.", "Im Tray minimiert. Klick auf Symbol stellt wieder her.", "Réduit dans la barre. Cliquez l'icône pour restaurer.", "Minimizado en la bandeja. Pulse el icono para restaurar."),
    "... (已截断)": ("... (truncated)", "... (省略)", "... (생략)", "... (gekürzt)", "... (tronqué)", "... (truncado)"),
}

# 繁体中文特殊词条直覆
ZHTW_EXACT_OVERRIDES: dict[str, str] = {
    "防过拟合实验室": "過度擬合防護實驗室",
    "实盘持仓": "實盤持倉",
    "市场终端": "市場終端",
    "量化引擎": "量化引擎",
    "作战墙": "作戰牆",
    "简体中文": "简体中文",
    "繁體中文": "繁體中文",
    "只读快照": "唯讀快照",
    "券商接口未响应或未授权": "券商介面未回應或未授權",
    "L1/L2 盘口": "L1/L2 盤口",
    "OPRA 期权链": "OPRA 選擇權鏈",
    "逐笔成交 Tape": "逐筆成交 Tape",
    "模拟买入 / 做多": "模擬買入 / 做多",
    "模拟卖出 / 做空": "模擬賣出 / 做空",
    "极速模拟下单 (PAPER)": "極速模擬下單 (PAPER)",
}


def has_cjk(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in s)


def parse_web_zh_cn() -> dict[str, str]:
    txt = (WEB_DIR / "i18n.js").read_text(encoding="utf-8")
    m = re.search(r"'zh-CN'\s*:\s*\{", txt)
    if not m:
        return {}
    i = m.end()
    depth = 1
    while i < len(txt) and depth > 0:
        ch = txt[i]
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < len(txt) and txt[i] != q:
                if txt[i] == "\\":
                    i += 1
                i += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    block = txt[m.end():i - 1]
    out: dict[str, str] = {}
    for km in re.finditer(r"([A-Za-z0-9_]+)\s*:\s*'((?:[^'\\]|\\.)*)'", block):
        out[km.group(1)] = km.group(2).replace("\\'", "'").replace("\\n", "\n").strip()
    for km in re.finditer(r'([A-Za-z0-9_]+)\s*:\s*"((?:[^"\\]|\\.)*)"', block):
        out[km.group(1)] = km.group(2).replace('\\"', '"').replace("\\n", "\n").strip()
    return out


def parse_cs_dict(cs_path: pathlib.Path, dict_name: str) -> dict[str, str]:
    txt = cs_path.read_text(encoding="utf-8")
    # 精确定位字段声明本身（避免命中 GetMergedExactDict 等方法名导致字典解析为空）。
    m = re.search(
        r"Dictionary<string,\s*string>\s+" + re.escape(dict_name) + r"\s*=\s*new\([^)]*\)\s*\{",
        txt,
    )
    if not m:
        return {}
    start = m.end() - 1
    depth = 1
    i = start + 1
    while i < len(txt) and depth > 0:
        ch = txt[i]
        if ch == '"':
            i += 1
            while i < len(txt) and txt[i] != '"':
                if txt[i] == "\\":
                    i += 1
                i += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    block = txt[start + 1:i - 1]
    out: dict[str, str] = {}
    for m in re.finditer(r'\["((?:[^"\\]|\\.)*)"\]\s*=\s*"((?:[^"\\]|\\.)*)"', block):
        k = m.group(1).replace('\\"', '"').replace("\\n", "\n")
        v = m.group(2).replace('\\"', '"').replace("\\n", "\n")
        # 修正旧文案“15 项系统配置” -> “16”
        v = v.replace("15 项", "16 项")
        out[k] = v
    return out


def parse_cs_phrases(cs_path: pathlib.Path, field_name: str) -> list[tuple[str, str]]:
    txt = cs_path.read_text(encoding="utf-8")
    m = re.search(rf"{re.escape(field_name)}\s*=.*?\[", txt, re.S)
    if not m:
        return []
    end = txt.find("];", m.end())
    block = txt[m.end():end]
    pairs = re.findall(r'\("((?:[^"\\]|\\.)*)"\s*,\s*"((?:[^"\\]|\\.)*)"\)', block)
    out: list[tuple[str, str]] = []
    for k, v in pairs:
        k2 = k.replace('\\"', '"').replace("\\n", "\n")
        v2 = v.replace('\\"', '"').replace("\\n", "\n")
        # 过滤极易误伤中文整句的 1~2 字粗暴短替换
        if len(k2.strip()) <= 2 and has_cjk(k2):
            continue
        out.append((k2, v2))
    return out


def make_s2t_converter(en_pack: dict):
    phrases = sorted(
        [(s, t) for s, t in (en_pack.get("zhtw_phrases") or []) if isinstance(s, str) and isinstance(t, str)]
        + EXTRA_ZHTW_PHRASES,
        key=lambda x: len(x[0]),
        reverse=True,
    )
    src = en_pack.get("s2t_src") or ""
    dst = en_pack.get("s2t_dst") or ""
    cmap = {a: b for a, b in zip(src, dst)}
    # 补充高频金融/系统字
    cmap.update({
        "仓": "倉", "账户": "帳戶", "账": "帳", "选": "選", "盘": "盤",
        "实": "實", "盈": "盈", "亏": "虧", "损": "損", "资": "資",
        "产": "產", "债": "債", "汇": "匯", "币": "幣", "价": "價",
        "权": "權", "链": "鏈", "点": "點", "线": "線", "图": "圖",
        "表": "表", "栏": "欄", "签": "籤", "档": "檔", "页": "頁",
        "顶": "頂", "侧": "側", "显": "顯", "隐": "隱", "私": "私",
        "锁": "鎖", "开": "開", "关": "關", "闭": "閉", "启": "啟",
        "动": "動", "停": "停", "执": "執", "行": "行", "态": "態",
        "设": "設", "置": "置", "换": "換", "删": "刪", "增": "增",
        "改": "改", "查": "查", "找": "找", "搜": "搜", "滤": "濾",
        "筛": "篩", "重": "重", "新": "新", "更": "更", "同": "同",
        "步": "步", "刷": "刷", "载": "載", "入": "入", "出": "出",
        "导": "導", "复": "復", "制": "製", "贴": "貼", "撤": "撤",
        "销": "銷", "确": "確", "认": "認", "错": "錯", "误": "誤",
        "警": "警", "报": "報", "断": "斷", "险": "險", "控": "控",
        "护": "護", "卫": "衛", "审": "審", "计": "計", "录": "錄",
        "记": "記", "志": "誌", "历": "歷", "史": "史", "时": "時",
        "间": "間", "钟": "鐘", "期": "期", "周": "週", "数": "數",
        "据": "據", "量": "量", "额": "額", "率": "率", "差": "差",
        "均": "均", "总": "總", "净": "淨", "买": "買", "卖": "賣",
        "单": "單", "委": "委", "托": "託", "挂": "掛", "交": "交",
        "易": "易", "场": "場", "终": "終", "端": "端", "网": "網",
        "络": "絡", "连": "連", "接": "接", "线": "線", "离": "離",
        "缓": "緩", "存": "存", "内": "內", "处": "處", "理": "理",
        "器": "器", "进": "進", "程": "程", "线": "線", "读": "讀",
        "写": "寫", "键": "鍵", "盘": "盤", "鼠": "鼠", "标": "標",
        "击": "擊", "拖": "拖", "缩": "縮", "放": "放", "窗": "窗",
        "框": "框", "钮": "鈕", "菜": "菜", "项": "項", "组": "組",
        "件": "件", "块": "塊", "层": "層", "面": "面", "简": "簡",
        "体": "體", "繁": "繁", "语": "語", "言": "言", "译": "譯",
        "英": "英", "日": "日", "韩": "韓", "德": "德", "法": "法",
        "西": "西", "国": "國", "华": "華", "美": "美", "欧": "歐",
        "亚": "亞", "币": "幣", "链": "鏈", "块": "塊", "密": "密",
        "码": "碼", "证": "證", "钥": "鑰", "签": "簽", "名": "名",
        "库": "庫", "仓": "倉", "户": "戶", "银": "銀", "达": "達",
        "马": "馬", "逊": "遜", "微": "微", "软": "軟", "苹": "蘋",
        "果": "果", "谷": "穀", "歌": "歌", "拉": "拉", "特": "特",
        "斯": "斯", "博": "博", "通": "通", "金": "金", "黄": "黃",
        "债": "債", "股": "股", "票": "票", "基": "基", "货": "貨",
        "永": "永", "续": "續", "杠": "槓", "杆": "桿", "滑": "滑",
        "测": "測", "试": "試", "验": "驗", "研": "研", "究": "究",
        "学": "學", "习": "習", "拟": "擬", "合": "合", "过": "過",
        "来": "來", "未": "未", "函": "函", "因": "因", "子": "子",
        "尸": "屍", "检": "檢", "墓": "墓", "地": "地", "槽": "槽",
        "竞": "競", "技": "技", "影": "影", "盲": "盲", "门": "門",
        "禁": "禁", "准": "準", "批": "批", "获": "獲", "输": "輸",
        "请": "請", "求": "求", "败": "敗", "成": "成", "功": "功",
        "暂": "暫", "无": "無", "待": "待", "机": "機", "健": "健",
        "康": "康", "异": "異", "常": "常", "漂": "漂", "移": "移",
        "涨": "漲", "跌": "跌", "领": "領", "热": "熱", "力": "力",
        "导": "導", "航": "航", "板": "板", "医": "醫", "疗": "療",
        "能": "能", "源": "源", "信": "信", "费": "費", "业": "業",
        "房": "房", "地": "地", "芯": "芯", "片": "片", "云": "雲",
        "驾": "駕", "避": "避", "览": "覽", "概": "概", "略": "略",
        "调": "調", "度": "度", "参": "參", "模": "模", "板": "板",
        "插": "插", "源": "源", "专": "專", "属": "屬", "战": "戰",
        "墙": "牆", "环": "環", "境": "境", "变": "變", "优": "優",
        "化": "化", "稳": "穩", "定": "定", "宽": "寬", "窄": "窄",
        "滚": "滾", "滑": "滑", "悬": "懸", "停": "停", "焦": "焦",
        "宽": "寬", "高": "高", "顶": "頂", "底": "底", "左": "左",
        "右": "右", "中": "中", "全": "全", "局": "局", "部": "部",
        "节": "節", "细": "細", "范": "範", "围": "圍", "条": "條",
        "笔": "筆", "根": "根", "个": "個", "只": "隻", "轮": "輪",
        "折": "折", "代": "代", "天": "天", "秒": "秒", "分": "分",
        "小时": "小時", "万": "萬", "亿": "億", "负": "負", "正": "正",
        "当": "當", "前": "前", "后": "後", "与": "與", "或": "或",
        "为": "為", "已": "已", "将": "將", "应": "應", "该": "該",
        "仅": "僅", "需": "需", "要": "要", "请": "請", "按": "按",
        "对": "對", "于": "於", "从": "從", "至": "至", "及": "及",
        "并": "並", "且": "且", "但": "但", "若": "若", "则": "則",
        "此": "此", "该": "該", "每": "每", "任": "任", "何": "何",
        "都": "都", "不": "不", "未": "未", "正": "正", "在": "在",
        "给": "給", "把": "把", "让": "讓", "使": "使", "用": "用",
        "可": "可", "能": "能", "会": "會", "需": "需", "还": "還",
        "再": "再", "又": "又", "更": "更", "最": "最", "高": "高",
        "低": "低", "多": "多", "少": "少", "大": "大", "小": "小",
    })

    def convert(s: str) -> str:
        if not s:
            return s
        out = s
        for src_p, dst_p in phrases:
            if src_p in out:
                out = out.replace(src_p, dst_p)
        return "".join(cmap.get(ch, ch) for ch in out)

    return convert


def clean_html_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).strip()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    en_pack = json.loads((WEB_LOCALES / "en_backend_rules.json").read_text(encoding="utf-8"))
    web_zh = parse_web_zh_cn()
    web_en_keys: dict[str, str] = en_pack.get("i18n_en") or {}
    web_zhtw_overrides: dict[str, str] = en_pack.get("i18n_zh_tw_overrides") or {}
    s2t = make_s2t_converter(en_pack)

    # 读取桌面端既有精确字典与长短语
    ls_cs = DESKTOP_DIR / "Services" / "LocaleService.cs"
    ld_cs = DESKTOP_DIR / "Services" / "LocaleDictionary.cs"
    desk_en_exact: dict[str, str] = {}
    desk_en_exact.update(parse_cs_dict(ls_cs, "ExactDict"))
    desk_en_exact.update(parse_cs_dict(ld_cs, "ExtraExact"))
    desk_en_phrases = parse_cs_phrases(ld_cs, "ExtraPhrases") + parse_cs_phrases(ls_cs, "PhraseReplacements")

    # 1. 构建高质量 en-US 精确词典（CURATED 优先 > 桌面既有 > Web i18n_en）
    en_exact: dict[str, str] = {}
    for k, zh_val in web_zh.items():
        zh_clean = clean_html_tags(zh_val)
        en_val = clean_html_tags(web_en_keys.get(k, ""))
        if zh_clean and en_val and has_cjk(zh_clean):
            en_exact[zh_clean] = en_val
    for zh, en in desk_en_exact.items():
        if zh and en:
            en_exact[zh] = en
    for zh, row in CURATED.items():
        en_exact[zh] = row[0]
    # 核心人工补充表（含英文原文与 5 目标语言）
    supp_path = DESKTOP_DIR.parent / "tools" / "locale_supplement.json"
    supplement = json.loads(supp_path.read_text(encoding="utf-8")) if supp_path.exists() else {}
    for zh, vals in supplement.items():
        if isinstance(vals, list) and len(vals) >= 6 and vals[0]:
            en_exact[zh] = vals[0]

    # 建立 en -> key 反查（大小写不敏感）用于桥接 ja/ko/de/fr/es 的 keys
    en_to_key: dict[str, str] = {}
    for k, ev in web_en_keys.items():
        ec = clean_html_tags(ev).lower()
        if ec and ec not in en_to_key:
            en_to_key[ec] = k

    # 2. 构建 zh-TW（台湾金融繁中）
    zhtw_exact: dict[str, str] = {}
    all_zh_keys = set(en_exact.keys()) | set(CURATED.keys())
    for k, zh_val in web_zh.items():
        zh_clean = clean_html_tags(zh_val)
        if not zh_clean or not has_cjk(zh_clean):
            continue
        if k in web_zhtw_overrides:
            zhtw_exact[zh_clean] = clean_html_tags(web_zhtw_overrides[k])
        else:
            zhtw_exact[zh_clean] = s2t(zh_clean)
    for zh in all_zh_keys:
        if zh in ZHTW_EXACT_OVERRIDES:
            zhtw_exact[zh] = ZHTW_EXACT_OVERRIDES[zh]
        elif zh not in zhtw_exact:
            zhtw_exact[zh] = s2t(zh)

    zhtw_phrases_out = sorted(
        [[s, t] for s, t in (en_pack.get("zhtw_phrases") or []) if isinstance(s, str) and isinstance(t, str)]
        + [[s, t] for s, t in EXTRA_ZHTW_PHRASES],
        key=lambda x: len(x[0]),
        reverse=True,
    )

    # 3. 写出 en-US.json 与 zh-TW.json
    en_phrases_clean = sorted(
        [[s, t] for s, t in desk_en_phrases if len(s.strip()) >= 3],
        key=lambda x: len(x[0]),
        reverse=True,
    )
    en_json = {
        "lang": "en-US",
        "exact": dict(sorted(en_exact.items())),
        "phrases": en_phrases_clean,
    }
    (OUT_DIR / "en-US.json").write_text(json.dumps(en_json, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # zh-TW 附加字符映射供动态字符串兜底
    cmap_out: dict[str, str] = {}
    for a, b in zip(en_pack.get("s2t_src") or "", en_pack.get("s2t_dst") or ""):
        if a != b:
            cmap_out[a] = b
    zhtw_json = {
        "lang": "zh-TW",
        "exact": dict(sorted(zhtw_exact.items())),
        "phrases": zhtw_phrases_out,
        "char_map": cmap_out,
    }
    (OUT_DIR / "zh-TW.json").write_text(json.dumps(zhtw_json, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    print(f"Wrote en-US.json: exact={len(en_json['exact'])}, phrases={len(en_json['phrases'])}, size={(OUT_DIR / 'en-US.json').stat().st_size // 1024} KB")
    print(f"Wrote zh-TW.json: exact={len(zhtw_json['exact'])}, phrases={len(zhtw_json['phrases'])}, chars={len(cmap_out)}, size={(OUT_DIR / 'zh-TW.json').stat().st_size // 1024} KB")

    # 4. 构建 ja-JP / ko-KR / de-DE / fr-FR / es-ES（精编 CURATED > 核心人工补充 > Web keys 桥接 > Web en->target phrases 桥接）
    supp_idx = {"ja-JP": 1, "ko-KR": 2, "de-DE": 3, "fr-FR": 4, "es-ES": 5}
    tuple_idx = {"en-US": 0, "ja-JP": 1, "ko-KR": 2, "de-DE": 3, "fr-FR": 4, "es-ES": 5}
    for lang, web_code in WEB_LANG_MAP.items():
        wdata = json.loads((WEB_LOCALES / f"{web_code}.json").read_text(encoding="utf-8"))
        wkeys: dict[str, str] = wdata.get("keys") or {}
        wphrases_raw: dict[str, str] = wdata.get("phrases") or {}
        wphrases_low = {k.strip().lower(): v for k, v in wphrases_raw.items() if isinstance(k, str) and isinstance(v, str)}

        exact_map: dict[str, str] = {}
        # a) 直接从 Web zh-CN -> key -> target 桥接
        for k, zh_val in web_zh.items():
            zh_clean = clean_html_tags(zh_val)
            tv = clean_html_tags(wkeys.get(k, ""))
            if zh_clean and tv and has_cjk(zh_clean):
                exact_map[zh_clean] = tv

        # b) 通过 en-US 精确词典反查 Web keys 与 phrases，批量点亮全部 2,000+ 桌面既有词条！
        for zh, en in en_exact.items():
            if zh in exact_map:
                continue
            en_low = en.strip().lower()
            wk = en_to_key.get(en_low)
            if wk and wk in wkeys:
                tv = clean_html_tags(wkeys[wk])
                if tv:
                    exact_map[zh] = tv
                    continue
            if en_low in wphrases_low and wphrases_low[en_low]:
                exact_map[zh] = wphrases_low[en_low]

        # c) 精编核心金融词条最高优先级覆盖
        ti = tuple_idx[lang]
        for zh, tup in CURATED.items():
            exact_map[zh] = tup[ti]
        # d) 人工核心补充表（覆盖 ExactDict/ExtraExact 中未进入 Web 词库的高频界面标签）
        si = supp_idx[lang]
        for zh, vals in supplement.items():
            if isinstance(vals, list) and len(vals) >= 6 and vals[si]:
                exact_map[zh] = vals[si]

        # 输出 zh->target 短语（仅保留高质量非短单字）以及 en->target 短语供二次桥接
        zh_phrases: list[list[str]] = []
        for s_zh, s_en in en_phrases_clean:
            s_en_low = s_en.strip().lower()
            if s_en_low in wphrases_low:
                zh_phrases.append([s_zh, wphrases_low[s_en_low]])
            elif s_zh in exact_map and len(s_zh) >= 3:
                zh_phrases.append([s_zh, exact_map[s_zh]])

        en_phrases_target = sorted(
            [[k, v] for k, v in wphrases_raw.items() if isinstance(k, str) and isinstance(v, str) and len(k.strip()) >= 3],
            key=lambda x: len(x[0]),
            reverse=True,
        )

        payload = {
            "lang": lang,
            "exact": dict(sorted(exact_map.items())),
            "phrases": sorted(zh_phrases, key=lambda x: len(x[0]), reverse=True)[:400],
            "en_bridge": en_phrases_target,
        }
        out_p = OUT_DIR / f"{lang}.json"
        out_p.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Wrote {lang}.json: exact={len(payload['exact'])}, zh_phrases={len(payload['phrases'])}, en_bridge={len(en_phrases_target)}, size={out_p.stat().st_size // 1024} KB")

    # 5. 统计 6 大新界面在 en-US 里的精确命中率
    scan_p = ROOT / ".tmp_missing_cjk.json"
    if scan_p.exists():
        scan = json.loads(scan_p.read_text(encoding="utf-8"))
        for rel, items in scan.get("by_file", {}).items():
            # 忽略纯搜索关键字行（无标点/纯小写空格词）
            ui_items = [x for x in items if not re.match(r"^[a-z0-9\- ]+[\u4e00-\u9fff ]+$", x)]
            hit = sum(1 for x in ui_items if x in en_exact)
            miss = [x for x in ui_items if x not in en_exact]
            print(f"Coverage [{rel}]: {hit}/{len(ui_items)} ({(hit / max(1, len(ui_items)) * 100):.1f}%)")
            if miss[:8]:
                print("   sample miss:", miss[:8])


if __name__ == "__main__":
    main()
