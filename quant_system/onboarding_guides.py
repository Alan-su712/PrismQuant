"""PrismQuant V0.9.0 Preview 券商/交易所与 AI 模型平台保姆级接入引导教程（CLI 与 Web 共用单一真源）。"""

from __future__ import annotations

from typing import Any

VENUE_ONBOARDING_GUIDES: dict[str, dict[str, Any]] = {
    "schwab": {
        "title": "Charles Schwab (嘉信理财) 美股 API 接入指南",
        "portal_url": "https://developer.schwab.com/",
        "portal_label": "Schwab Developer Portal",
        "paper_free_quotes": False,
        "summary": "适用于美股正股与 ETF 实时行情、期权链采集与 OAuth2 账户接入（Token 每 7 天需重新浏览器授权一次）。",
        "steps": [
            "访问 developer.schwab.com 注册开发者账号，并绑定你的嘉信理财美股交易账户。",
            "进入 Dashboard -> Create App，产品权限勾选「Accounts and Trading Production」与「Market Data Production」。",
            "在 Callback URL 一栏准确填写：https://127.0.0.1:8182（必须与本机回环端口一致）。",
            "等待嘉信审核通过（状态变为 Approved / Ready for Use）后，复制 App Key 与 App Secret 填入上方并保存。",
            "首次或每 7 天令牌过期时，直接点击下方「重新授权嘉信 (OAuth2)」按钮完成浏览器授权，或在终端运行 `prismquant connect`（CLI 操作台输入 `schwab auth`）。",
        ],
        "permissions_allow": [
            "Accounts and Trading Production（账户只读与限价交易，实盘受 ≤$100 硬门禁保护）",
            "Market Data Production（美股实时盘口、日线、分钟线与免费期权链）",
        ],
        "permissions_deny": [
            "切勿将 App Secret 或本机令牌文件上传至 GitHub、云盘或聊天软件",
        ],
        "tips": "若审核状态为 Approved-Pending，需等待嘉信系统激活后方可 OAuth 登录；模拟盘期间不会向嘉信发送任何真实订单。",
    },
    "ibkr": {
        "title": "Interactive Brokers (盈透证券 IBKR) 本地网关接入指南",
        "portal_url": "https://www.interactivebrokers.com/en/trading/ib-api.php",
        "portal_label": "IBKR Client Portal Web API",
        "paper_free_quotes": False,
        "summary": "通过盈透官方本机 Client Portal Gateway（默认 https://127.0.0.1:5000）接入美股行情与账户，无需托管明文密码。",
        "steps": [
            "前往 IBKR 官网下载「Client Portal Web API Gateway」（Java 轻量网关压缩包，无需安装庞大 TWS）。",
            "解压后运行 `bin/run.bat root/conf.yaml`，启动本机 HTTPS 网关（默认监听 https://127.0.0.1:5000）。",
            "在浏览器打开 https://127.0.0.1:5000，使用你的 IBKR Paper 模拟盘或实盘账号完成 2FA 网页登录。",
            "在上方确认 Gateway URL 为 https://127.0.0.1:5000/v1/api（本机自签名证书请保持关闭严格 SSL 校验）。",
            "Account ID 可留空自动识别首个现金账户，或填入你的 DUxxxxxx（模拟）/ Uxxxxxx（实盘）账户编号后点击测试连接。",
        ],
        "permissions_allow": [
            "本地 127.0.0.1 回环网关会话鉴权（建议先使用 Paper Trading 模拟账号 DUxxxxxx）",
            "美股实时行情数据订阅（若未订实时盘口可能返回延迟行情）",
        ],
        "permissions_deny": [
            "切勿将本地 5000 端口映射到公网或局域网 0.0.0.0",
            "切勿开启融资透支权限（系统实盘强制现金 1.0× 约束）",
        ],
        "tips": "IBKR 网页网关闲置约 10 分钟可能断线，交易时段运行模拟盘期间系统会自动保活；如提示未认证，请回到浏览器刷新 https://127.0.0.1:5000 重新登录。",
    },
    "binance": {
        "title": "Binance Spot (币安现货) 7×24 API 接入指南",
        "portal_url": "https://www.binance.com/en/my/settings/api-management",
        "portal_label": "Binance API Management",
        "paper_free_quotes": True,
        "summary": "支持 $0 免密钥直连 7×24 现货公开实时行情与 K 线跑模拟盘；实盘或读取账户余额时再填入现货只读/交易 API Key。",
        "steps": [
            "【仅跑模拟盘可跳过】币安现货公开行情完全免 Key，直接保存切换即可运行 7×24 模拟盘。",
            "如需查询真实余额或未来实盘：登录币安官网 -> 右上角头像 -> Account -> API Management -> Create API。",
            "选择「System generated（HMAC-SHA256）」类型，填写标签（如 PrismQuant-Spot）并完成安全验证。",
            "立即复制 API Key 与 Secret Key（Secret 仅展示一次！）填入上方输入框，点击保存以 Windows DPAPI 加密落盘。",
            "强烈建议在币安后台「IP access restrictions」中选择「Restrict access to trusted IPs only」并填入你本机公网 IP。",
        ],
        "permissions_allow": [
            "Enable Reading（读取账户与现货盘口）",
            "Enable Spot & Margin Trading（仅用于现货限价单；本系统代码硬编码禁止 /sapi/v1/margin 借贷）",
        ],
        "permissions_deny": [
            "严禁勾选 Enable Withdrawals（提币）",
            "严禁勾选 Enable Futures（永续/交割合约，代码层同样彻底屏蔽 /fapi 与 /dapi）",
            "严禁勾选 Enable Internal Transfer / Universal Transfer",
        ],
        "tips": "若你所在网络无法直连 api.binance.com，可在上方「自定义 REST 网关地址」填入官方备用节点 https://api1.binance.com 或 https://data-api.binance.vision（纯行情）。",
    },
    "bybit": {
        "title": "Bybit V5 Spot (现货) 7×24 API 接入指南",
        "portal_url": "https://www.bybit.com/app/user/api-management",
        "portal_label": "Bybit V5 API Management",
        "paper_free_quotes": True,
        "summary": "基于 Bybit V5 统一现货接口，支持 $0 免密钥拉取 7×24 实时行情跑模拟盘，系统代码层硬锁 category='spot' 且 isLeverage=0。",
        "steps": [
            "【仅跑模拟盘可跳过】Bybit V5 公开现货行情免密钥，可直接点击上方「测试渠道行情」验证延迟。",
            "如需鉴权账户：登录 Bybit -> 头像 -> API -> Create New Key -> 选择「System-generated API Keys」。",
            "选择「API Transaction」，权限选「Read-Write」并绑定你本机静态 IP（如无固定 IP 请仅在测试时开启并控制资金）。",
            "在权限勾选区仅勾选 Unified Trading 下的「Spot」下单与查询权限，取消所有合约与划转项。",
            "复制生成的 API Key 与 API Secret 粘贴至上方并保存（Windows DPAPI 加密，网页永不回显明文）。",
        ],
        "permissions_allow": [
            "Spot Trade（现货挂单/撤单/成交查询）",
            "Read-Only Wallet Balance（查询现货 USDT 可用余额）",
        ],
        "permissions_deny": [
            "严禁勾选 Withdraw（提现）与 Internal Transfer（划转）",
            "严禁勾选 Contract / Derivatives / Options / USDC Perpetual（合约与衍生品）",
        ],
        "tips": "Bybit 签名校验对本机系统时间敏感（recv_window=5000ms），请确保 Windows 系统时钟已开启自动网络同步。",
    },
    "okx": {
        "title": "OKX V5 Spot (欧易现货币币) 7×24 API 接入指南",
        "portal_url": "https://www.okx.com/account/my-api",
        "portal_label": "OKX V5 API Management",
        "paper_free_quotes": True,
        "summary": "基于 OKX V5 现货币币接口，模拟盘 $0 免密钥拉取行情；实盘鉴权需同时配置 API Key、Secret 与自定义 Passphrase，硬锁 tdMode='cash'。",
        "steps": [
            "【仅跑模拟盘可跳过】OKX 现货行情（BTC-USDT 等）完全公开免密钥，直接保存切换即可运行模拟盘。",
            "如需接入账户：登录 OKX -> 头像 -> API -> 申请 V5 API -> 用途选择「API 交易」。",
            "自行设置一个强口令作为「Passphrase（密码短语）」——创建后 OKX 不会再次显示，请务必复制填入上方。",
            "权限仅勾选「读取」与「交易」，绑定你本机出口 IP 地址以提高安全性。",
            "分别填入 API Key、API Secret 与 API Passphrase 保存（本机 DPAPI 加密存储），随后点击「测试渠道行情/账户」。",
        ],
        "permissions_allow": [
            "读取（Read：资产与挂单状态查询）",
            "交易（Trade：本系统硬锁 instType='SPOT' 且 tdMode='cash' 纯现货币币）",
        ],
        "permissions_deny": [
            "严禁勾选「提币（Withdraw）」权限",
            "切勿在账户中开启跨币种保证金或合约交易权限",
        ],
        "tips": "在 PrismQuant 中统一使用 BTCUSDT / ETHUSDT 格式，OKX 适配器会自动无感转换为 OKX 要求的 BTC-USDT 格式。",
    },
    "alpaca": {
        "title": "Alpaca Markets (美股零佣金量化 API 券商) 接入指南",
        "portal_url": "https://app.alpaca.markets/paper/dashboard/overview",
        "portal_label": "Alpaca Developer Dashboard",
        "paper_free_quotes": False,
        "summary": "全球量化开发者最受欢迎的美股 API 券商，免费赠送无限期 Paper 模拟账户与 IEX 行情，支持碎股、零佣金限价单与 Paper/Live 端点自由切换。",
        "steps": [
            "访问 app.alpaca.markets 注册账号（Paper 沙盒账户免资金入金即可立即开通）。",
            "在左侧切换至「Paper Trading」（默认网关 https://paper-api.alpaca.markets）或「Live Trading」（网关 https://api.alpaca.markets）。",
            "在右侧 API Keys 面板点击「Generate New Key」，复制 APCA-API-KEY-ID 与 APCA-API-SECRET-KEY 填入上方并保存。",
            "行情数据由 https://data.alpaca.markets 自动统一提供（免费版包含 IEX 实时盘口与多周期日线/分钟线）。",
            "点击「测试渠道行情/账户」确认返回账户权益与 SPY 报价即可投入模拟或实盘。",
        ],
        "permissions_allow": [
            "Paper Trading API（强烈推荐先在 paper-api.alpaca.markets 验证）",
            "Market Data v2（IEX/SIP 美股实时报价、日线与 1 分钟 K 线）",
        ],
        "permissions_deny": [
            "切勿将 Live Trading Secret Key 与 Paper Key 混用或泄露到公共仓库",
        ],
        "tips": "需要从 Paper 切到真实美股账户时，只需将网关 URL 改为 https://api.alpaca.markets 并填入 Live API Key/Secret。",
    },
    "tradier": {
        "title": "Tradier Brokerage (美股与期权原生 REST 券商) 接入指南",
        "portal_url": "https://dash.tradier.com/settings/api",
        "portal_label": "Tradier Developer Portal",
        "paper_free_quotes": False,
        "summary": "原生极简 Bearer Token 鉴权的美股与期权 API 券商，免 OAuth 7 天过期烦恼，自带 Sandbox 沙盒（https://sandbox.tradier.com）与实盘双端点。",
        "steps": [
            "注册并登录 dash.tradier.com，进入 Settings -> API Access。",
            "在 Sandbox 选项卡复制 Sandbox Access Token（对应默认网关 https://sandbox.tradier.com），或使用实盘 Production Token（网关 https://api.tradier.com）。",
            "Account ID 可留空（系统会自动调用 /v1/user/profile 识别主账户），也可手动填入指定账户编号。",
            "点击保存并运行「测试渠道行情/账户」验证美股报价与持仓读取。",
        ],
        "permissions_allow": [
            "Market Data & Brokerage Read/Trade（实时/15分钟延迟报价、历史 K 线与限价单）",
        ],
        "permissions_deny": [
            "请妥善保管 Production Bearer Token，切勿上传至公开环境",
        ],
        "tips": "Tradier Sandbox 账户免费提供完整模拟撮合与测试行情；切换实盘请将网关修改为 https://api.tradier.com 并更换 Production Token。",
    },
    "moomoo": {
        "title": "Moomoo / 富途牛牛 (OpenD 本地网关 · 美股/期权) 接入指南",
        "portal_url": "https://openapi.moomoo.com/moomoo-api-doc/",
        "portal_label": "Moomoo / Futu OpenAPI 官方文档",
        "paper_free_quotes": False,
        "summary": "通过本机运行的 FutuOpenD / MoomooOpenD TCP 网关直连美股与期权行情和模拟/实盘账户，零云端中转。",
        "steps": [
            "下载并启动官方 OpenD 网关客户端，登录富途/Moomoo 账号并确保监听 127.0.0.1:11111。",
            "在本地 Python 环境安装官方 SDK（pip install moomoo-api 或 futu-api）。",
            "如仅使用模拟盘，交易解锁密码可留空；实盘请填入加密保管的交易密码与 Account ID。",
            "点击保存并运行「测试渠道行情/账户」验证 OpenD 端口连通状态。",
        ],
        "permissions_allow": [
            "OpenD 本地回环连接（127.0.0.1:11111）及美股行情/模拟盘读写",
        ],
        "permissions_deny": [
            "请勿将 OpenD 端口直接暴露至公网，交易解锁密码仅在 PrismVault 本地加密存储",
        ],
        "tips": "OpenD 网关默认仅监听 127.0.0.1，完美契合 PrismQuant 本地优先安全架构。",
    },
    "bitget": {
        "title": "Bitget (现货 V2 + USDT-M 永续) 7×24 API 接入指南",
        "portal_url": "https://www.bitget.com/account/newapi",
        "portal_label": "Bitget API Management",
        "paper_free_quotes": True,
        "summary": "主流头部加密交易所，Spot V2 与 USDT-M 永续全量免密钥公开行情/K 线/资金费率/盘口（无 Binance 451 地域封锁）；实盘鉴权需 API Key + Secret + Passphrase。",
        "steps": [
            "【仅跑模拟盘可跳过】Bitget 现货与永续公开行情、K 线、资金费率完全免密钥，保存切换后即可直接 7×24 运行模拟盘。",
            "如需接入实盘账户：登录 Bitget -> 头像 -> API 管理 -> 创建 API（选择「系统生成 API 密钥」）。",
            "设置自定义 Passphrase（口令短语），权限仅勾选「读取」与「现货交易 / 合约交易」，并绑定本机出口 IP。",
            "将 API Key、API Secret 与 Passphrase 填入上方保存（本机加密存储），点击「测试渠道行情/账户」。",
        ],
        "permissions_allow": [
            "只读查询（资产余额、持仓与委托状态）",
            "现货 / USDT-M 永续交易（受本系统硬风控上限与实盘门禁保护）",
        ],
        "permissions_deny": [
            "严禁勾选「提现（Withdraw）」与「内部转账」权限",
        ],
        "tips": "Bitget 公开行情与 K 线节点全球直连稳定，非常适合作为 Binance 451 受限地区的首选替代数据源与实盘通道。",
    },
    "gateio": {
        "title": "Gate.io (现货 v4 + USDT 永续) 7×24 API 接入指南",
        "portal_url": "https://www.gate.io/myaccount/api_key_manage",
        "portal_label": "Gate.io APIv4 Console",
        "paper_free_quotes": True,
        "summary": "全球上币最全的加密交易所之一，APIv4 免密钥直连现货/永续实时行情、K 线、持仓量与资金费率，采用 HMAC-SHA512 强签名鉴权。",
        "steps": [
            "【仅跑模拟盘可跳过】Gate.io APIv4 公开行情与 K 线零密钥直连，无需填写任何密钥即可直接跑 7×24 模拟盘与看图。",
            "如需实盘账户：登录 Gate.io -> 安全设置 -> API 管理 -> 创建 APIv4 Key。",
            "权限勾选「现货交易」与/或「永续合约交易」的读写权限，强烈建议绑定静态出口 IP。",
            "复制 APIv4 Key 与 Secret 填入上方并保存，点击「测试渠道行情/账户」。",
        ],
        "permissions_allow": [
            "现货账户 / 永续合约账户只读与限价交易",
        ],
        "permissions_deny": [
            "严禁开启「钱包提现（Wallet Withdraw）」权限",
        ],
        "tips": "PrismQuant 内部统一使用 BTCUSDT 代码，Gate.io 适配器会自动无感转换为 Gate v4 原生的 BTC_USDT 格式。",
    },
    "kucoin": {
        "title": "KuCoin (库币现货 + Futures 永续) 7×24 API 接入指南",
        "portal_url": "https://www.kucoin.com/account/api",
        "portal_label": "KuCoin API Management",
        "paper_free_quotes": True,
        "summary": "老牌全球加密交易所，支持 Spot v1 与 KuCoin Futures 永续合约公开行情免密钥直连，自动完成 XBTUSDTM ↔ BTCUSDT 合约映射。",
        "steps": [
            "【仅跑模拟盘可跳过】KuCoin 现货与永续公开盘口、K 线和资金费率完全免密钥直连，切换即可运行模拟盘。",
            "如需接入实盘：登录 KuCoin -> API 管理 -> 创建 API，选择「API 交易」并设置 Passphrase（API v2 加密口令）。",
            "权限勾选「通用（General）」与「现货交易 / 合约交易」，绑定本机 IP 后保存 Key / Secret / Passphrase。",
            "点击「测试渠道行情/账户」验证连通性与资产余额。",
        ],
        "permissions_allow": [
            "通用只读（资产查询）与现货/合约限价交易",
        ],
        "permissions_deny": [
            "严禁开启「划转（Transfer）」与「提现（Withdraw）」权限",
        ],
        "tips": "KuCoin Futures 将 BTC 永续命名为 XBTUSDTM，适配器已内置自动双向映射，你只需按常规 BTCUSDT 操作即可。",
    },
    "hyperliquid": {
        "title": "Hyperliquid DEX (链上永续去中心化交易所) 接入指南",
        "portal_url": "https://app.hyperliquid.xyz/API",
        "portal_label": "Hyperliquid API Wallet",
        "paper_free_quotes": True,
        "summary": "全球交易量第一的链上永续订单簿 DEX：零 KYC、零地域封锁、亚秒级 L2 盘口/资金费率/OI/K 线免密钥全量直连；填入任意 0x 钱包地址即可只读审计链上持仓与权益。",
        "steps": [
            "【仅跑模拟盘 / 行情研究可完全留空】Hyperliquid /info 节点全网公开免密钥、免封锁，直接保存切换即可跑 7×24 模拟盘与专业 K 线。",
            "【只读查账 / 链上持仓雷达】填入你的主钱包地址（0x 开头的 42 位以太坊地址，无需私钥！）即可实时拉取链上账户权益、保证金、永续持仓与挂单。",
            "【可选实盘签名】如需链上实盘下单，请在 app.hyperliquid.xyz/API 创建一个独立「Agent API Wallet」（仅有下单权限、绝无提币权限），填入 Agent 私钥（需安装 eth-account）。",
            "点击「测试渠道行情/账户」验证链上 /info 节点延迟与实时 BTC 价格，随后即可启动 7×24 模拟盘或切换为首选 K 线数据源。",
        ],
        "permissions_allow": [
            "公开 /info JSON-RPC（全市场永续报价、K 线、L2 订单簿、资金费率与持仓量）",
            "0x 钱包地址只读 clearinghouseState 链上审计（完全零私钥风险）",
        ],
        "permissions_deny": [
            "严禁将主钱包助记词或主钱包私钥直接填入任何程序，若需链上实盘请仅使用 Hyperliquid 官方受限 Agent API Wallet",
        ],
        "tips": "Hyperliquid 链上完全公开透明且无地理封锁，支持测试网 https://api.hyperliquid-testnet.xyz。",
    },
}

LLM_ONBOARDING_GUIDES: dict[str, dict[str, Any]] = {
    "deepseek": {
        "portal_url": "https://platform.deepseek.com/api_keys",
        "portal_label": "DeepSeek 开放平台",
        "cost_hint": "deepseek-flash (V4.1-Flash) 错峰 $0.15 / $0.60，峰时 $0.30 / $1.20 per 1M Tokens（1M 上下文，默认推荐）",
        "steps": [
            "打开 platform.deepseek.com 并登录账号，确保余额大于 $1。",
            "点击左侧「API keys」->「创建 API key」，复制 `sk-...` 密钥填入上方并保存。",
            "默认推荐 `deepseek-flash`（DeepSeek-V4.1-Flash-1017，支持严格 JSON Mode 与 1M 上下文）；深度推理可切换 `deepseek-v4-pro`。",
        ],
    },
    "openai": {
        "portal_url": "https://platform.openai.com/api-keys",
        "portal_label": "OpenAI Platform",
        "cost_hint": "gpt-6-luna 约 $0.10 / $0.50 per 1M；gpt-6.2-sol $2 / $10；旗舰 gpt-6.2-astra $8 / $40",
        "steps": [
            "登录 platform.openai.com -> Settings -> API Keys -> Create new secret key。",
            "复制 `sk-proj-...` 密钥保存；高频风控 JSON 默认推荐 `gpt-6-luna`，均衡选 `gpt-6.2-sol`，深度推理可选旗舰 `gpt-6.2-astra`。",
        ],
    },
    "openrouter": {
        "portal_url": "https://openrouter.ai/keys",
        "portal_label": "OpenRouter Keys",
        "cost_hint": "单一 Key 聚合 Claude 5 / Fable 5.2 / GPT-6.2 / Gemini 4 / DeepSeek V4.1 全线模型，按量计费",
        "steps": [
            "登录 openrouter.ai -> Keys -> Create Key，可顺手在 OpenRouter 后台设一个额外消费限额。",
            "填入 `sk-or-v1-...`，推荐模型：`anthropic/claude-haiku-5.5`、`anthropic/claude-sonnet-5.5`、`anthropic/claude-fable-5.2`、`anthropic/claude-opus-5.5` 或 `openai/gpt-6.2-astra`。",
        ],
    },
    "gemini": {
        "portal_url": "https://aistudio.google.com/app/apikey",
        "portal_label": "Google AI Studio",
        "cost_hint": "gemini-3.8-flash / gemini-3.5-flash-lite 极速低成本，另支持前沿旗舰 gemini-4-hydrogen / gemini-4-neon",
        "steps": [
            "访问 aistudio.google.com/app/apikey 点击「Create API key」。",
            "通过 Google 官方 OpenAI 兼容网关直连，默认推荐 `gemini-3.8-flash`（极速省费可选 `gemini-3.5-flash-lite`，旗舰可选 `gemini-4-neon`）。",
        ],
    },
    "qwen": {
        "portal_url": "https://bailian.console.aliyun.com/?apiKey=1",
        "portal_label": "阿里云百炼控制台",
        "cost_hint": "qwen3.8-flash / qwen3.7-plus 低价低延迟，复杂研究可选旗舰 qwen4-max",
        "steps": [
            "登录阿里云百炼（DashScope）控制台 -> 右上角 API-KEY -> 创建新的 API-KEY。",
            "默认接入阿里云 OpenAI 兼容端点，推荐模型 `qwen3.8-flash`、`qwen3.7-plus` 或旗舰 `qwen4-max`。",
        ],
    },
    "siliconflow": {
        "portal_url": "https://cloud.siliconflow.cn/account/ak",
        "portal_label": "硅基流动控制台",
        "cost_hint": "国内高速托管 DeepSeek-V4.1-Flash（$0.15 / $0.60 per 1M）与 Qwen3.8 系列",
        "steps": [
            "登录 cloud.siliconflow.cn -> API 密钥 -> 新建 API 密钥。",
            "默认推荐 `deepseek-ai/DeepSeek-V4.1-Flash`，重度推理可选 `deepseek-ai/DeepSeek-V4-Pro` 或 `Qwen/Qwen3.8-27B`。",
        ],
    },
    "ollama": {
        "portal_url": "https://ollama.com/download",
        "portal_label": "Ollama 本地运行引擎",
        "cost_hint": "100% 本地离线运行，$0 费用、零数据出境、无需 API Key",
        "steps": [
            "安装 Ollama 并在终端运行 `ollama pull qwen3.5:9b`（消费级显卡推荐）或 `ollama pull qwen3.8:27b`。",
            "确认本机 Ollama 服务已在 `http://127.0.0.1:11434` 运行，直接点击上方「测试模型连接」即可。",
        ],
    },
    "custom": {
        "portal_url": "",
        "portal_label": "任意 OpenAI 兼容网关 (vLLM / OneAPI / LiteLLM / DeepInfra)",
        "cost_hint": "按你自建或第三方网关规则计费",
        "steps": [
            "在上方 Custom Endpoint URL 填写完整的 `/v1/chat/completions` 接口地址（如 `http://127.0.0.1:8000/v1/chat/completions`）。",
            "填写对应的模型 ID 与鉴权 API Key，点击测试连接验证 JSON 输出兼容性。",
        ],
    },
}


def get_venue_guide(venue_id: str) -> dict[str, Any]:
    return dict(VENUE_ONBOARDING_GUIDES.get(str(venue_id or "").strip().lower(), VENUE_ONBOARDING_GUIDES["schwab"]))


def get_llm_guide(provider_id: str) -> dict[str, Any]:
    return dict(LLM_ONBOARDING_GUIDES.get(str(provider_id or "").strip().lower(), LLM_ONBOARDING_GUIDES["deepseek"]))
