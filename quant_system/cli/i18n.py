"""PrismQuant Multi-Language CLI Engine (en / zh-CN / zh-TW / ja / ko / de / fr / es), Guides & Half-Block Prism Logo."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SUPPORTED_CLI_LANGS: tuple[str, ...] = ("en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es")

_LANG_ALIASES: dict[str, str] = {
    "en": "en",
    "en-us": "en",
    "english": "en",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "cn": "zh-CN",
    "sc": "zh-CN",
    "hans": "zh-CN",
    "简体": "zh-CN",
    "简体中文": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hk": "zh-TW",
    "tw": "zh-TW",
    "tc": "zh-TW",
    "hant": "zh-TW",
    "繁体": "zh-TW",
    "繁體": "zh-TW",
    "繁体中文": "zh-TW",
    "繁體中文": "zh-TW",
    "ja": "ja",
    "ja-jp": "ja",
    "jp": "ja",
    "japanese": "ja",
    "日本語": "ja",
    "日文": "ja",
    "ko": "ko",
    "ko-kr": "ko",
    "kr": "ko",
    "korean": "ko",
    "한국어": "ko",
    "韩文": "ko",
    "韓文": "ko",
    "de": "de",
    "de-de": "de",
    "german": "de",
    "deutsch": "de",
    "德文": "de",
    "fr": "fr",
    "fr-fr": "fr",
    "french": "fr",
    "français": "fr",
    "francais": "fr",
    "法文": "fr",
    "es": "es",
    "es-es": "es",
    "spanish": "es",
    "español": "es",
    "espanol": "es",
    "西班牙文": "es",
}


def normalize_cli_lang(raw: str | None, *, default: str = "en") -> str:
    key = str(raw or "").strip().lower()
    if key in _LANG_ALIASES:
        return _LANG_ALIASES[key]
    return default if default in SUPPORTED_CLI_LANGS else "en"


_ZHTW_PHRASES: tuple[tuple[str, str], ...] = (
    ("模拟盘", "模擬盤"),
    ("实盘", "實盤"),
    ("默认", "預設"),
    ("设置", "設定"),
    ("密钥", "金鑰"),
    ("凭据", "憑證"),
    ("缓存", "快取"),
    ("止损", "停損"),
    ("止盈", "停利"),
    ("滑点", "滑價"),
    ("账户", "帳戶"),
    ("账号", "帳號"),
    ("杠杆", "槓桿"),
    ("硅基流动", "矽基流動"),
    ("英伟达", "輝達"),
    ("北京时间", "北京時間"),
    ("美东", "美東"),
    ("开发者", "開發者"),
    ("操作台", "操作台"),
    ("终端", "終端"),
    ("看板", "看板"),
    ("在线", "線上"),
    ("离线", "離線"),
    ("重试", "重試"),
    ("刷新", "重新整理"),
    ("保存", "儲存"),
    ("清除", "清除"),
    ("校验", "校驗"),
    ("链接", "連結"),
    ("连接", "連線"),
    ("连通", "連通"),
    ("网络", "網路"),
    ("硬件", "硬體"),
    ("软件", "軟體"),
    ("信息", "資訊"),
    ("数据", "資料"),
    ("代码", "代碼"),
    ("标普", "標普"),
    ("纳斯达克", "那斯達克"),
    ("严禁", "嚴禁"),
)

_S2T_PAIRS = (
    ("万", "萬"), ("与", "與"), ("专", "專"), ("业", "業"), ("东", "東"), ("丝", "絲"),
    ("两", "兩"), ("严", "嚴"), ("个", "個"), ("临", "臨"), ("为", "為"), ("主", "主"),
    ("举", "舉"), ("么", "麼"), ("义", "義"), ("乐", "樂"), ("习", "習"), ("书", "書"),
    ("买", "買"), ("乱", "亂"), ("亏", "虧"), ("云", "雲"), ("亚", "亞"), ("产", "產"),
    ("亲", "親"), ("亿", "億"), ("仅", "僅"), ("从", "從"), ("仑", "侖"), ("仓", "倉"),
    ("仪", "儀"), ("们", "們"), ("价", "價"), ("众", "眾"), ("优", "優"), ("会", "會"),
    ("传", "傳"), ("伤", "傷"), ("伦", "倫"), ("伪", "偽"), ("体", "體"), ("余", "餘"),
    ("佣", "傭"), ("侧", "側"), ("侦", "偵"), ("储", "儲"), ("兑", "兌"), ("党", "黨"),
    ("兰", "蘭"), ("关", "關"), ("兴", "興"), ("兹", "茲"), ("养", "養"), ("兽", "獸"),
    ("内", "內"), ("册", "冊"), ("写", "寫"), ("军", "軍"), ("农", "農"), ("冲", "沖"),
    ("决", "決"), ("况", "況"), ("净", "淨"), ("准", "準"), ("凉", "涼"), ("减", "減"),
    ("几", "幾"), ("凭", "憑"), ("击", "擊"), ("函", "函"), ("则", "則"), ("刚", "剛"),
    ("创", "創"), ("删", "刪"), ("别", "別"), ("判", "判"), ("利", "利"), ("制", "制"),
    ("刷", "刷"), ("券", "券"), ("刹", "剎"), ("刻", "刻"), ("剂", "劑"), ("剑", "劍"),
    ("剧", "劇"), ("劝", "勸"), ("办", "辦"), ("功", "功"), ("务", "務"), ("动", "動"),
    ("助", "助"), ("励", "勵"), ("劲", "勁"), ("劳", "勞"), ("势", "勢"), ("匀", "勻"),
    ("区", "區"), ("医", "醫"), ("华", "華"), ("协", "協"), ("单", "單"), ("卖", "賣"),
    ("卢", "盧"), ("卫", "衛"), ("却", "卻"), ("厂", "廠"), ("历", "曆"), ("压", "壓"),
    ("厌", "厭"), ("厕", "廁"), ("厢", "廂"), ("厦", "廈"), ("参", "參"), ("双", "雙"),
    ("发", "發"), ("变", "變"), ("叙", "敘"), ("叠", "疊"), ("只", "只"), ("台", "台"),
    ("叶", "葉"), ("号", "號"), ("叹", "嘆"), ("吃", "吃"), ("合", "合"), ("吊", "吊"),
    ("后", "後"), ("向", "向"), ("吓", "嚇"), ("吗", "嗎"), ("员", "員"), ("呗", "唄"),
    ("问", "問"), ("启", "啟"), ("吴", "吳"), ("呐", "吶"), ("听", "聽"), ("周", "週"),
    ("味", "味"), ("呼", "呼"), ("命", "命"), ("和", "和"), ("响", "響"), ("哑", "啞"),
    ("唤", "喚"), ("商", "商"), ("啊", "啊"), ("啥", "啥"), ("喜", "喜"), ("单", "單"),
    ("严", "嚴"), ("回", "回"), ("因", "因"), ("团", "團"), ("园", "園"), ("困", "困"),
    ("围", "圍"), ("固", "固"), ("国", "國"), ("图", "圖"), ("圆", "圓"), ("圈", "圈"),
    ("圣", "聖"), ("场", "場"), ("坏", "壞"), ("块", "塊"), ("坚", "堅"), ("坛", "壇"),
    ("坝", "壩"), ("坠", "墜"), ("型", "型"), ("垒", "壘"), ("垫", "墊"), ("垦", "墾"),
    ("基", "基"), ("堂", "堂"), ("堆", "堆"), ("报", "報"), ("增", "增"), ("墨", "墨"),
    ("壁", "壁"), ("复", "複"), ("够", "夠"), ("头", "頭"), ("夸", "誇"), ("夹", "夾"),
    ("夺", "奪"), ("奖", "獎"), ("套", "套"), ("奥", "奧"), ("好", "好"), ("如", "如"),
    ("妇", "婦"), ("妈", "媽"), ("委", "委"), ("娱", "娛"), ("孙", "孫"), ("学", "學"),
    ("宁", "寧"), ("它", "它"), ("安", "安"), ("完", "完"), ("宏", "宏"), ("实", "實"),
    ("审", "審"), ("客", "客"), ("宣", "宣"), ("室", "室"), ("宫", "宮"), ("害", "害"),
    ("宽", "寬"), ("密", "密"), ("富", "富"), ("寒", "寒"), ("察", "察"), ("对", "對"),
    ("寻", "尋"), ("导", "導"), ("寿", "壽"), ("将", "將"), ("尔", "爾"), ("尘", "塵"),
    ("尝", "嘗"), ("尧", "堯"), ("层", "層"), ("居", "居"), ("届", "屆"), ("属", "屬"),
    ("屡", "屢"), ("屿", "嶼"), ("岁", "歲"), ("岂", "豈"), ("岗", "崗"), ("岛", "島"),
    ("岩", "岩"), ("岭", "嶺"), ("峡", "峽"), ("峰", "峰"), ("币", "幣"), ("帅", "帥"),
    ("师", "師"), ("帐", "帳"), ("带", "帶"), ("帧", "幀"), ("帮", "幫"), ("常", "常"),
    ("幅", "幅"), ("幕", "幕"), ("干", "乾"), ("平", "平"), ("并", "並"), ("广", "廣"),
    ("庄", "莊"), ("庆", "慶"), ("床", "床"), ("序", "序"), ("库", "庫"), ("应", "應"),
    ("底", "底"), ("店", "店"), ("庙", "廟"), ("庞", "龐"), ("废", "廢"), ("度", "度"),
    ("座", "座"), ("庭", "庭"), ("康", "康"), ("廉", "廉"), ("建", "建"), ("开", "開"),
    ("异", "異"), ("弃", "棄"), ("张", "張"), ("弥", "彌"), ("弯", "彎"), ("弱", "弱"),
    ("弹", "彈"), ("强", "強"), ("归", "歸"), ("当", "當"), ("录", "錄"), ("彦", "彥"),
    ("彩", "彩"), ("影", "影"), ("彻", "徹"), ("征", "徵"), ("径", "徑"), ("待", "待"),
    ("很", "很"), ("律", "律"), ("徐", "徐"), ("徒", "徒"), ("得", "得"), ("循", "循"),
    ("微", "微"), ("德", "德"), ("忆", "憶"), ("志", "志"), ("忘", "忘"), ("忙", "忙"),
    ("忠", "忠"), ("快", "快"), ("态", "態"), ("怀", "懷"), ("怎", "怎"), ("怒", "怒"),
    ("怕", "怕"), ("思", "思"), ("急", "急"), ("性", "性"), ("总", "總"), ("恐", "恐"),
    ("恒", "恆"), ("恢", "恢"), ("恶", "惡"), ("悄", "悄"), ("悬", "懸"), ("惊", "驚"),
    ("惠", "惠"), ("惨", "慘"), ("惯", "慣"), ("想", "想"), ("感", "感"), ("慎", "慎"),
    ("愿", "願"), ("慢", "慢"), ("懂", "懂"), ("戏", "戲"), ("成", "成"), ("战", "戰"),
    ("截", "截"), ("户", "戶"), ("房", "房"), ("所", "所"), ("扇", "扇"), ("手", "手"),
    ("才", "才"), ("打", "打"), ("托", "托"), ("扣", "扣"), ("执", "執"), ("扩", "擴"),
    ("扫", "掃"), ("扬", "揚"), ("扰", "擾"), ("批", "批"), ("找", "找"), ("承", "承"),
    ("技", "技"), ("抄", "抄"), ("把", "把"), ("抑", "抑"), ("抓", "抓"), ("投", "投"),
    ("抗", "抗"), ("折", "折"), ("抚", "撫"), ("抛", "拋"), ("抢", "搶"), ("护", "護"),
    ("报", "報"), ("抬", "抬"), ("抵", "抵"), ("押", "押"), ("抽", "抽"), ("拆", "拆"),
    ("拉", "拉"), ("拍", "拍"), ("拒", "拒"), ("拔", "拔"), ("拖", "拖"), ("招", "招"),
    ("拟", "擬"), ("拥", "擁"), ("拦", "攔"), ("拨", "撥"), ("择", "擇"), ("挂", "掛"),
    ("持", "持"), ("指", "指"), ("按", "按"), ("挑", "挑"), ("挖", "挖"), ("挡", "擋"),
    ("挤", "擠"), ("挥", "揮"), ("挪", "挪"), ("振", "振"), ("挺", "挺"), ("挽", "挽"),
    ("换", "換"), ("据", "據"), ("捷", "捷"), ("授", "授"), ("掉", "掉"), ("掌", "掌"),
    ("排", "排"), ("探", "探"), ("接", "接"), ("控", "控"), ("推", "推"), ("掩", "掩"),
    ("措", "措"), ("描", "描"), ("提", "提"), ("插", "插"), ("握", "握"), ("援", "援"),
    ("损", "損"), ("摇", "搖"), ("搜", "搜"), ("搞", "搞"), ("搬", "搬"), ("搭", "搭"),
    ("摄", "攝"), ("摆", "擺"), ("摊", "攤"), ("摘", "摘"), ("摩", "摩"), ("撤", "撤"),
    ("撑", "撐"), ("操", "操"), ("擒", "擒"), ("收", "收"), ("改", "改"), ("攻", "攻"),
    ("放", "放"), ("政", "政"), ("故", "故"), ("效", "效"), ("敏", "敏"), ("救", "救"),
    ("教", "教"), ("散", "散"), ("敬", "敬"), ("数", "數"), ("整", "整"), ("文", "文"),
    ("料", "料"), ("斜", "斜"), ("断", "斷"), ("斯", "斯"), ("新", "新"), ("方", "方"),
    ("施", "施"), ("旁", "旁"), ("旅", "旅"), ("旋", "旋"), ("族", "族"), ("旗", "旗"),
    ("无", "無"), ("既", "既"), ("日", "日"), ("旧", "舊"), ("早", "早"), ("时", "時"),
    ("明", "明"), ("易", "易"), ("星", "星"), ("映", "映"), ("春", "春"), ("显", "顯"),
    ("晋", "晉"), ("晒", "曬"), ("晓", "曉"), ("暂", "暫"), ("暴", "暴"), ("历", "曆"),
    ("更", "更"), ("曾", "曾"), ("替", "替"), ("最", "最"), ("月", "月"), ("有", "有"),
    ("服", "服"), ("望", "望"), ("朝", "朝"), ("期", "期"), ("木", "木"), ("未", "未"),
    ("末", "末"), ("本", "本"), ("术", "術"), ("机", "機"), ("杀", "殺"), ("杂", "雜"),
    ("权", "權"), ("条", "條"), ("来", "來"), ("杨", "楊"), ("极", "極"), ("构", "構"),
    ("析", "析"), ("林", "林"), ("果", "果"), ("枝", "枝"), ("枢", "樞"), ("枪", "槍"),
    ("架", "架"), ("查", "查"), ("标", "標"), ("栏", "欄"), ("树", "樹"), ("校", "校"),
    ("样", "樣"), ("核", "核"), ("根", "根"), ("格", "格"), ("框", "框"), ("案", "案"),
    ("档", "檔"), ("桥", "橋"), ("检", "檢"), ("桶", "桶"), ("梯", "梯"), ("植", "植"),
    ("概", "概"), ("榜", "榜"), ("模", "模"), ("横", "橫"), ("欠", "欠"), ("次", "次"),
    ("欢", "歡"), ("欧", "歐"), ("欲", "欲"), ("款", "款"), ("止", "止"), ("正", "正"),
    ("步", "步"), ("武", "武"), ("归", "歸"), ("死", "死"), ("殊", "殊"), ("残", "殘"),
    ("段", "段"), ("杀", "殺"), ("毁", "毀"), ("每", "每"), ("毒", "毒"), ("比", "比"),
    ("毕", "畢"), ("毛", "毛"), ("毫", "毫"), ("民", "民"), ("气", "氣"), ("氢", "氫"),
    ("水", "水"), ("永", "永"), ("求", "求"), ("汇", "匯"), ("汉", "漢"), ("污", "污"),
    ("江", "江"), ("池", "池"), ("汤", "湯"), ("汪", "汪"), ("沉", "沉"), ("没", "沒"),
    ("沪", "滬"), ("法", "法"), ("波", "波"), ("注", "註"), ("泰", "泰"), ("泳", "泳"),
    ("洋", "洋"), ("洗", "洗"), ("洛", "洛"), ("洞", "洞"), ("津", "津"), ("洪", "洪"),
    ("活", "活"), ("派", "派"), ("流", "流"), ("浅", "淺"), ("测", "測"), ("济", "濟"),
    ("浑", "渾"), ("浓", "濃"), ("浙", "浙"), ("浪", "浪"), ("浮", "浮"), ("海", "海"),
    ("涂", "塗"), ("消", "消"), ("涉", "涉"), ("涌", "湧"), ("润", "潤"), ("涨", "漲"),
    ("液", "液"), ("涵", "涵"), ("混", "混"), ("清", "清"), ("渐", "漸"), ("港", "港"),
    ("游", "游"), ("湖", "湖"), ("湾", "灣"), ("源", "源"), ("溜", "溜"), ("滚", "滾"),
    ("满", "滿"), ("滤", "濾"), ("滥", "濫"), ("滨", "濱"), ("演", "演"), ("漫", "漫"),
    ("潜", "潛"), ("潮", "潮"), ("激", "激"), ("濒", "瀕"), ("火", "火"), ("灭", "滅"),
    ("灯", "燈"), ("灰", "灰"), ("灵", "靈"), ("灾", "災"), ("点", "點"), ("炼", "煉"),
    ("热", "熱"), ("焦", "焦"), ("然", "然"), ("照", "照"), ("熟", "熟"), ("燃", "燃"),
    ("爆", "爆"), ("爬", "爬"), ("爱", "愛"), ("父", "父"), ("爽", "爽"), ("片", "片"),
    ("版", "版"), ("牌", "牌"), ("牛", "牛"), ("物", "物"), ("特", "特"), ("牺", "犧"),
    ("状", "狀"), ("犹", "猶"), ("狂", "狂"), ("独", "獨"), ("狭", "狹"), ("猛", "猛"),
    ("猜", "猜"), ("猎", "獵"), ("率", "率"), ("玉", "玉"), ("王", "王"), ("玛", "瑪"),
    ("玩", "玩"), ("环", "環"), ("现", "現"), ("玻", "玻"), ("珍", "珍"), ("班", "班"),
    ("球", "球"), ("理", "理"), ("瑞", "瑞"), ("瓜", "瓜"), ("瓶", "瓶"), ("甘", "甘"),
    ("甚", "甚"), ("生", "生"), ("产", "產"), ("用", "用"), ("田", "田"), ("由", "由"),
    ("电", "電"), ("画", "畫"), ("畅", "暢"), ("界", "界"), ("留", "留"), ("略", "略"),
    ("番", "番"), ("异", "異"), ("疏", "疏"), ("疑", "疑"), ("疗", "療"), ("疫", "疫"),
    ("疯", "瘋"), ("痛", "痛"), ("登", "登"), ("白", "白"), ("百", "百"), ("的", "的"),
    ("皆", "皆"), ("皇", "皇"), ("皮", "皮"), ("盈", "盈"), ("益", "益"), ("监", "監"),
    ("盒", "盒"), ("盖", "蓋"), ("盘", "盤"), ("盛", "盛"), ("盟", "盟"), ("目", "目"),
    ("直", "直"), ("相", "相"), ("盾", "盾"), ("省", "省"), ("看", "看"), ("真", "真"),
    ("眠", "眠"), ("眼", "眼"), ("着", "著"), ("瞄", "瞄"), ("瞬", "瞬"), ("瞻", "瞻"),
    ("矩", "矩"), ("短", "短"), ("石", "石"), ("矿", "礦"), ("码", "碼"), ("研", "研"),
    ("破", "破"), ("硬", "硬"), ("确", "確"), ("磁", "磁"), ("磨", "磨"), ("示", "示"),
    ("社", "社"), ("祝", "祝"), ("神", "神"), ("票", "票"), ("禁", "禁"), ("福", "福"),
    ("离", "離"), ("秀", "秀"), ("私", "私"), ("秋", "秋"), ("科", "科"), ("秒", "秒"),
    ("秘", "秘"), ("租", "租"), ("积", "積"), ("称", "稱"), ("移", "移"), ("稀", "稀"),
    ("程", "程"), ("稍", "稍"), ("税", "稅"), ("稳", "穩"), ("究", "究"), ("穷", "窮"),
    ("空", "空"), ("穿", "穿"), ("突", "突"), ("窗", "窗"), ("立", "立"), ("站", "站"),
    ("竞", "競"), ("章", "章"), ("端", "端"), ("竹", "竹"), ("笔", "筆"), ("符", "符"),
    ("第", "第"), ("等", "等"), ("策", "策"), ("筛", "篩"), ("答", "答"), ("签", "簽"),
    ("简", "簡"), ("算", "算"), ("管", "管"), ("箱", "箱"), ("节", "節"), ("范", "範"),
    ("类", "類"), ("粒", "粒"), ("粗", "粗"), ("精", "精"), ("系", "系"), ("紧", "緊"),
    ("紫", "紫"), ("累", "累"), ("繁", "繁"), ("纠", "糾"), ("红", "紅"), ("约", "約"),
    ("级", "級"), ("纪", "紀"), ("纯", "純"), ("纳", "納"), ("纵", "縱"), ("纷", "紛"),
    ("纸", "紙"), ("纹", "紋"), ("线", "線"), ("练", "練"), ("组", "組"), ("细", "細"),
    ("终", "終"), ("经", "經"), ("结", "結"), ("绕", "繞"), ("绘", "繪"), ("给", "給"),
    ("绝", "絕"), ("统", "統"), ("继", "繼"), ("绩", "績"), ("绪", "緒"), ("续", "續"),
    ("维", "維"), ("综", "綜"), ("绿", "綠"), ("缓", "緩"), ("编", "編"), ("缘", "緣"),
    ("缩", "縮"), ("缺", "缺"), ("网", "網"), ("罗", "羅"), ("罚", "罰"), ("置", "置"),
    ("美", "美"), ("群", "群"), ("翻", "翻"), ("翼", "翼"), ("老", "老"), ("考", "考"),
    ("者", "者"), ("而", "而"), ("耐", "耐"), ("耗", "耗"), ("耳", "耳"), ("联", "聯"),
    ("聪", "聰"), ("肉", "肉"), ("股", "股"), ("肥", "肥"), ("肯", "肯"), ("育", "育"),
    ("背", "背"), ("胎", "胎"), ("胜", "勝"), ("胡", "胡"), ("能", "能"), ("脉", "脈"),
    ("脱", "脫"), ("脸", "臉"), ("腐", "腐"), ("腾", "騰"), ("自", "自"), ("致", "致"),
    ("舒", "舒"), ("航", "航"), ("舱", "艙"), ("良", "良"), ("色", "色"), ("艺", "藝"),
    ("节", "節"), ("花", "花"), ("苏", "蘇"), ("若", "若"), ("苦", "苦"), ("英", "英"),
    ("范", "範"), ("草", "草"), ("获", "獲"), ("菜", "菜"), ("营", "營"), ("萧", "蕭"),
    ("萨", "薩"), ("落", "落"), ("著", "著"), ("蓝", "藍"), ("藏", "藏"), ("虚", "虛"),
    ("融", "融"), ("行", "行"), ("衍", "衍"), ("术", "術"), ("街", "街"), ("衡", "衡"),
    ("表", "表"), ("补", "補"), ("装", "裝"), ("裂", "裂"), ("裁", "裁"), ("覆", "覆"),
    ("见", "見"), ("观", "觀"), ("规", "規"), ("视", "視"), ("览", "覽"), ("觉", "覺"),
    ("角", "角"), ("解", "解"), ("触", "觸"), ("言", "言"), ("誉", "譽"), ("警", "警"),
    ("计", "計"), ("订", "訂"), ("认", "認"), ("讨", "討"), ("让", "讓"), ("训", "訓"),
    ("议", "議"), ("讯", "訊"), ("记", "記"), ("讲", "講"), ("许", "許"), ("论", "論"),
    ("设", "設"), ("访", "訪"), ("证", "證"), ("评", "評"), ("识", "識"), ("诉", "訴"),
    ("词", "詞"), ("译", "譯"), ("试", "試"), ("诗", "詩"), ("话", "話"), ("询", "詢"),
    ("该", "該"), ("详", "詳"), ("语", "語"), ("误", "誤"), ("说", "說"), ("请", "請"),
    ("诸", "諸"), ("诺", "諾"), ("读", "讀"), ("课", "課"), ("谁", "誰"), ("调", "調"),
    ("谈", "談"), ("谋", "謀"), ("谓", "謂"), ("谢", "謝"), ("谨", "謹"), ("谷", "谷"),
    ("豆", "豆"), ("象", "象"), ("豪", "豪"), ("貌", "貌"), ("贝", "貝"), ("负", "負"),
    ("贡", "貢"), ("财", "財"), ("责", "責"), ("贤", "賢"), ("败", "敗"), ("账", "賬"),
    ("货", "貨"), ("质", "質"), ("贪", "貪"), ("购", "購"), ("贯", "貫"), ("贴", "貼"),
    ("贵", "貴"), ("贷", "貸"), ("贸", "貿"), ("费", "費"), ("贺", "賀"), ("资", "資"),
    ("赋", "賦"), ("赌", "賭"), ("赏", "賞"), ("赔", "賠"), ("赖", "賴"), ("赚", "賺"),
    ("赛", "賽"), ("赞", "讚"), ("赢", "贏"), ("赤", "赤"), ("走", "走"), ("赴", "赴"),
    ("赶", "趕"), ("起", "起"), ("超", "超"), ("越", "越"), ("趋", "趨"), ("足", "足"),
    ("跃", "躍"), ("跌", "跌"), ("跑", "跑"), ("距", "距"), ("跟", "跟"), ("跨", "跨"),
    ("路", "路"), ("跳", "跳"), ("踏", "踏"), ("踪", "蹤"), ("身", "身"), ("躲", "躲"),
    ("车", "車"), ("轨", "軌"), ("轩", "軒"), ("转", "轉"), ("轮", "輪"), ("软", "軟"),
    ("轻", "輕"), ("载", "載"), ("较", "較"), ("辅", "輔"), ("辆", "輛"), ("辈", "輩"),
    ("辉", "輝"), ("输", "輸"), ("辞", "辭"), ("辩", "辯"), ("边", "邊"), ("辽", "遼"),
    ("达", "達"), ("迁", "遷"), ("迅", "迅"), ("过", "過"), ("迈", "邁"), ("迎", "迎"),
    ("运", "運"), ("近", "近"), ("返", "返"), ("还", "還"), ("这", "這"), ("进", "進"),
    ("远", "遠"), ("违", "違"), ("连", "連"), ("迟", "遲"), ("迫", "迫"), ("述", "述"),
    ("迷", "迷"), ("追", "追"), ("退", "退"), ("送", "送"), ("适", "適"), ("逃", "逃"),
    ("逆", "逆"), ("选", "選"), ("逊", "遜"), ("透", "透"), ("逐", "逐"), ("递", "遞"),
    ("途", "途"), ("通", "通"), ("逛", "逛"), ("逝", "逝"), ("速", "速"), ("造", "造"),
    ("逢", "逢"), ("逻", "邏"), ("逼", "逼"), ("遇", "遇"), ("遍", "遍"), ("道", "道"),
    ("遗", "遺"), ("避", "避"), ("邀", "邀"), ("那", "那"), ("邦", "邦"), ("邮", "郵"),
    ("邻", "鄰"), ("郁", "鬱"), ("部", "部"), ("都", "都"), ("配", "配"), ("酒", "酒"),
    ("酷", "酷"), ("酸", "酸"), ("醒", "醒"), ("采", "採"), ("释", "釋"), ("里", "裡"),
    ("重", "重"), ("野", "野"), ("量", "量"), ("金", "金"), ("针", "針"), ("钉", "釘"),
    ("钙", "鈣"), ("钟", "鐘"), ("钢", "鋼"), ("钥", "鑰"), ("钦", "欽"), ("钩", "鉤"),
    ("钮", "鈕"), ("钱", "錢"), ("铁", "鐵"), ("铃", "鈴"), ("铅", "鉛"), ("银", "銀"),
    ("铸", "鑄"), ("铺", "鋪"), ("链", "鏈"), ("销", "銷"), ("锁", "鎖"), ("锐", "銳"),
    ("错", "錯"), ("锚", "錨"), ("锡", "錫"), ("锦", "錦"), ("键", "鍵"), ("镇", "鎮"),
    ("镜", "鏡"), ("长", "長"), ("门", "門"), ("闪", "閃"), ("闭", "閉"), ("问", "問"),
    ("闲", "閒"), ("间", "間"), ("闷", "悶"), ("闸", "閘"), ("闹", "鬧"), ("闻", "聞"),
    ("阀", "閥"), ("阁", "閣"), ("阅", "閱"), ("防", "防"), ("阳", "陽"), ("阴", "陰"),
    ("阵", "陣"), ("阶", "階"), ("阻", "阻"), ("阿", "阿"), ("附", "附"), ("际", "際"),
    ("陆", "陸"), ("陈", "陳"), ("降", "降"), ("限", "限"), ("院", "院"), ("除", "除"),
    ("险", "險"), ("陪", "陪"), ("隐", "隱"), ("隔", "隔"), ("障", "障"), ("随", "隨"),
    ("难", "難"), ("集", "集"), ("雅", "雅"), ("雪", "雪"), ("零", "零"), ("雷", "雷"),
    ("雾", "霧"), ("需", "需"), ("震", "震"), ("霍", "霍"), ("露", "露"), ("静", "靜"),
    ("非", "非"), ("靠", "靠"), ("面", "面"), ("革", "革"), ("鞋", "鞋"), ("靶", "靶"),
    ("韦", "韋"), ("韧", "韌"), ("韩", "韓"), ("音", "音"), ("韵", "韻"), ("页", "頁"),
    ("顶", "頂"), ("项", "項"), ("顺", "順"), ("须", "須"), ("顽", "頑"), ("顾", "顧"),
    ("顿", "頓"), ("颁", "頒"), ("颂", "頌"), ("预", "預"), ("领", "領"), ("颇", "頗"),
    ("频", "頻"), ("颗", "顆"), ("题", "題"), ("颜", "顏"), ("额", "額"), ("风", "風"),
    ("飘", "飄"), ("飞", "飛"), ("食", "食"), ("餐", "餐"), ("饰", "飾"), ("饱", "飽"),
    ("首", "首"), ("香", "香"), ("马", "馬"), ("驱", "驅"), ("驳", "駁"), ("驻", "駐"),
    ("驾", "駕"), ("验", "驗"), ("骑", "騎"), ("骗", "騙"), ("骤", "驟"), ("骨", "骨"),
    ("高", "高"), ("鬼", "鬼"), ("魂", "魂"), ("魅", "魅"), ("魔", "魔"), ("鱼", "魚"),
    ("鲁", "魯"), ("鲜", "鮮"), ("鸟", "鳥"), ("鸣", "鳴"), ("鸿", "鴻"), ("麦", "麥"),
    ("麻", "麻"), ("黄", "黃"), ("黎", "黎"), ("黑", "黑"), ("默", "默"), ("齐", "齊"),
    ("齿", "齒"), ("龄", "齡"), ("龙", "龍"), ("龟", "龜"),
)
_S2T_TRANS = str.maketrans({s: t for s, t in _S2T_PAIRS})


def to_zh_tw(text: str) -> str:
    """Convert Simplified Chinese text to idiomatic Traditional Chinese (Taiwan/HK financial terms first)."""
    out = str(text or "")
    for src, dst in _ZHTW_PHRASES:
        if src in out:
            out = out.replace(src, dst)
    return out.translate(_S2T_TRANS)


_EXTERNAL_CLI_LANGS: frozenset[str] = frozenset({"ja", "ko", "de", "fr", "es"})
_CLI_PACK_CACHE: dict[str, dict[str, str]] = {}

_CLI_EXTRA_PHRASES: dict[str, dict[str, str]] = {
    "ja": {
        "Monitor & Control": "監視・プロセス制御",
        "Market & Ledger": "市況・台帳",
        "Omni Partitions": "マルチ市場パーティション",
        "Strategy & Tuning": "戦略・パラメータ調整",
        "Research & Safety": "リサーチ・安全制御",
        "Venues & AI 2026": "取引所・AIモデル",
        "Vault & Config": "金庫・設定",
        "Manuals & Session": "マニュアル・セッション",
        "Domain": "領域",
        "Command Syntax": "コマンド構文",
        " ? shortcuts · Tab complete · lang · Ctrl+L clear": " ? ショートカット · Tab 補完 · lang · Ctrl+L クリア",
        "Invalid mode. Use `mode pro` or `mode beginner`.": "無効なモードです。`mode pro` または `mode beginner` を指定してください。",
        "✓ Switched to Pro Mode (pro).": "✓ プロモード (pro) に切り替えました。",
        "✓ Switched to Beginner Mode (beginner).": "✓ ビギナーモード (beginner) に切り替えました。",
        "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.": "ヒント: 詳細な設定手順は `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` を実行してください。",
    },
    "ko": {
        "Monitor & Control": "모니터링 및 프로세스 제어",
        "Market & Ledger": "시세 및 원장",
        "Omni Partitions": "멀티 마켓 파티션",
        "Strategy & Tuning": "전략 및 파라미터 튜닝",
        "Research & Safety": "리서치 및 안전 제어",
        "Venues & AI 2026": "거래소 및 AI 모델",
        "Vault & Config": "금고 및 설정",
        "Manuals & Session": "매뉴얼 및 세션",
        "Domain": "영역",
        "Command Syntax": "명령어 구문",
        " ? shortcuts · Tab complete · lang · Ctrl+L clear": " ? 단축키 · Tab 자동완성 · lang · Ctrl+L 지우기",
        "Invalid mode. Use `mode pro` or `mode beginner`.": "잘못된 모드입니다. `mode pro` 또는 `mode beginner`를 입력하세요.",
        "✓ Switched to Pro Mode (pro).": "✓ 프로 모드 (pro)로 전환했습니다.",
        "✓ Switched to Beginner Mode (beginner).": "✓ 비기너 모드 (beginner)로 전환했습니다.",
        "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.": "팁: 단계별 설정 가이드는 `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama`를 실행하세요.",
    },
    "de": {
        "Monitor & Control": "Monitoring & Prozesssteuerung",
        "Market & Ledger": "Markt & Kontobuch",
        "Omni Partitions": "Multi-Markt-Partitionen",
        "Strategy & Tuning": "Strategie & Parameter",
        "Research & Safety": "Forschung & Sicherheit",
        "Venues & AI 2026": "Handelsplätze & KI-Modelle",
        "Vault & Config": "Tresor & Konfiguration",
        "Manuals & Session": "Handbücher & Sitzung",
        "Domain": "Bereich",
        "Command Syntax": "Befehlssyntax",
        " ? shortcuts · Tab complete · lang · Ctrl+L clear": " ? Kürzel · Tab-Vervollständigung · lang · Strg+L leeren",
        "Invalid mode. Use `mode pro` or `mode beginner`.": "Ungültiger Modus. Verwenden Sie `mode pro` oder `mode beginner`.",
        "✓ Switched to Pro Mode (pro).": "✓ In den Pro-Modus (pro) gewechselt.",
        "✓ Switched to Beginner Mode (beginner).": "✓ In den Einsteiger-Modus (beginner) gewechselt.",
        "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.": "Tipp: Führen Sie `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` für die Schritt-für-Schritt-Einrichtung aus.",
    },
    "fr": {
        "Monitor & Control": "Supervision & Contrôle",
        "Market & Ledger": "Marché & Registre",
        "Omni Partitions": "Partitions Multi-Marchés",
        "Strategy & Tuning": "Stratégie & Paramètres",
        "Research & Safety": "Recherche & Sécurité",
        "Venues & AI 2026": "Plateformes & Modèles IA",
        "Vault & Config": "Coffre-fort & Configuration",
        "Manuals & Session": "Manuels & Session",
        "Domain": "Domaine",
        "Command Syntax": "Syntaxe des commandes",
        " ? shortcuts · Tab complete · lang · Ctrl+L clear": " ? raccourcis · Tab complétion · lang · Ctrl+L effacer",
        "Invalid mode. Use `mode pro` or `mode beginner`.": "Mode invalide. Utilisez `mode pro` ou `mode beginner`.",
        "✓ Switched to Pro Mode (pro).": "✓ Basculé en mode Pro (pro).",
        "✓ Switched to Beginner Mode (beginner).": "✓ Basculé en mode Débutant (beginner).",
        "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.": "Astuce : lancez `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` pour le guide pas à pas.",
    },
    "es": {
        "Monitor & Control": "Monitoreo y Control",
        "Market & Ledger": "Mercado y Libro Contable",
        "Omni Partitions": "Particiones Multimercado",
        "Strategy & Tuning": "Estrategia y Parámetros",
        "Research & Safety": "Investigación y Seguridad",
        "Venues & AI 2026": "Mercados y Modelos IA",
        "Vault & Config": "Bóveda y Configuración",
        "Manuals & Session": "Manuales y Sesión",
        "Domain": "Dominio",
        "Command Syntax": "Sintaxis de comandos",
        " ? shortcuts · Tab complete · lang · Ctrl+L clear": " ? atajos · Tab autocompletar · lang · Ctrl+L limpiar",
        "Invalid mode. Use `mode pro` or `mode beginner`.": "Modo no válido. Usa `mode pro` o `mode beginner`.",
        "✓ Switched to Pro Mode (pro).": "✓ Cambiado a Modo Pro (pro).",
        "✓ Switched to Beginner Mode (beginner).": "✓ Cambiado a Modo Principiante (beginner).",
        "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.": "Consejo: ejecuta `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` para la guía paso a paso.",
    },
}


def _load_cli_locale_phrases(lang: str) -> dict[str, str]:
    if lang not in _EXTERNAL_CLI_LANGS:
        return {}
    if lang in _CLI_PACK_CACHE:
        return _CLI_PACK_CACHE[lang]
    merged: dict[str, str] = {}
    pack_path = Path(__file__).resolve().parent / "dashboard" / "locales" / f"{lang}.json"
    if pack_path.is_file():
        try:
            raw = json.loads(pack_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                phrases = raw.get("phrases")
                if isinstance(phrases, dict):
                    merged.update({str(k): str(v) for k, v in phrases.items() if isinstance(v, str) and v})
        except Exception:
            pass
    merged.update(_CLI_EXTRA_PHRASES.get(lang) or {})
    _CLI_PACK_CACHE[lang] = merged
    return merged


def _translate_cli_template(lang: str, en_text: str) -> str | None:
    m = re.match(r"^✓ CLI language switched to `([^`]+)` \(persisted\)\.$", en_text)
    if m:
        t = m.group(1)
        return {
            "ja": f"✓ CLI 言語を `{t}` に切り替えました（保存済み）。",
            "ko": f"✓ CLI 언어가 `{t}`(으)로 전환되었습니다 (저장됨).",
            "de": f"✓ CLI-Sprache auf `{t}` umgestellt (gespeichert).",
            "fr": f"✓ Langue CLI basculée vers `{t}` (enregistrée).",
            "es": f"✓ Idioma de la CLI cambiado a `{t}` (guardado).",
        }.get(lang)
    m = re.match(r"^Current CLI language: `([^`]+)` \(options: (.+)\)$", en_text)
    if m:
        cur, opts = m.group(1), m.group(2)
        return {
            "ja": f"現在の CLI 言語: `{cur}`（選択肢: {opts}）",
            "ko": f"현재 CLI 언어: `{cur}` (옵션: {opts})",
            "de": f"Aktuelle CLI-Sprache: `{cur}` (Optionen: {opts})",
            "fr": f"Langue CLI actuelle : `{cur}` (options : {opts})",
            "es": f"Idioma actual de la CLI: `{cur}` (opciones: {opts})",
        }.get(lang)
    m = re.match(r"^Unsupported language `([^`]+)`\. Use (.+)\.$", en_text)
    if m:
        bad, opts = m.group(1), m.group(2)
        return {
            "ja": f"未対応の言語 `{bad}` です。{opts} を使用してください。",
            "ko": f"지원하지 않는 언어 `{bad}`입니다. {opts} 중 하나를 사용하세요.",
            "de": f"Nicht unterstützte Sprache `{bad}`. Verwenden Sie {opts}.",
            "fr": f"Langue non prise en charge `{bad}`. Utilisez {opts}.",
            "es": f"Idioma no compatible `{bad}`. Usa {opts}.",
        }.get(lang)
    m = re.match(r"^PrismQuant (.+) · Developer Quant CLI Reference \(/ prefix & Tab supported\)$", en_text)
    if m:
        ver = m.group(1)
        return {
            "ja": f"PrismQuant {ver} · 開発者向けクオンツ CLI リファレンス（/ 接頭辞・Tab 補完対応）",
            "ko": f"PrismQuant {ver} · 개발자용 퀀트 CLI 레퍼런스 (/ 접두어 및 Tab 자동완성 지원)",
            "de": f"PrismQuant {ver} · Entwickler-Quant-CLI-Referenz (/ Präfix & Tab-Vervollständigung)",
            "fr": f"PrismQuant {ver} · Référence CLI Quant Développeur (préfixe / & complétion Tab)",
            "es": f"PrismQuant {ver} · Referencia CLI Quant para Desarrolladores (prefijo / y Tab)",
        }.get(lang)
    return None


def tr(lang: str, en_text: str, zh_cn_text: str) -> str:
    """Resolve a localized string for all 8 supported CLI languages."""
    if lang == "zh-CN":
        return zh_cn_text
    if lang == "zh-TW":
        return to_zh_tw(zh_cn_text)
    if lang in _EXTERNAL_CLI_LANGS:
        phrases = _load_cli_locale_phrases(lang)
        if en_text in phrases:
            return phrases[en_text]
        tmpl = _translate_cli_template(lang, en_text)
        if tmpl is not None:
            return tmpl
    return en_text


# ---------------------------------------------------------------------------
# TrueColor Half-Block Geometric 3-Facet PrismQuant Logo (14x16 -> 7x16 chars)
# Mirrors quant_system/dashboard/logo.svg:
#   Facet 1 ('1'/'a'): Left white beam (#f8fafc -> #e2e8f0)
#   Facet 2 ('2'/'b'): Upper-right cool slate wedge (#cbd5e1 -> #94a3b8)
#   Facet 3 ('3'/'c'): Refracted cobalt base (#60a5fa -> #3b82f6)
# ---------------------------------------------------------------------------
_LOGO_PIXELS: tuple[str, ...] = (
    ".......1........",
    "......11.2......",
    "......11.22.....",
    ".....111.22.....",
    ".....111.222....",
    "....aaa..bbb....",
    "....aaa..bbbb...",
    "...aaa...bbbb...",
    "...aaa..........",
    "..aaa..33333....",
    "..aaa.3333333...",
    ".aaa..33333333..",
    ".aaa.ccccccccc..",
    "aaaa.cccccccccc.",
)

_PIXEL_COLORS: dict[str, str] = {
    "1": "#f8fafc",
    "a": "#e2e8f0",
    "2": "#cbd5e1",
    "b": "#94a3b8",
    "3": "#60a5fa",
    "c": "#3b82f6",
}


def render_prism_logo_markup() -> list[str]:
    """Return 7 Rich-markup lines rendering the 3-facet PrismQuant logo with Unicode half-blocks."""
    rows: list[str] = []
    for y in range(0, len(_LOGO_PIXELS), 2):
        top_row = _LOGO_PIXELS[y]
        bot_row = _LOGO_PIXELS[y + 1] if y + 1 < len(_LOGO_PIXELS) else ("." * len(top_row))
        segs: list[str] = []
        for t_ch, b_ch in zip(top_row, bot_row):
            tc = _PIXEL_COLORS.get(t_ch)
            bc = _PIXEL_COLORS.get(b_ch)
            if tc is None and bc is None:
                segs.append(" ")
            elif tc is not None and bc is None:
                segs.append(f"[{tc}]▀[/]")
            elif tc is None and bc is not None:
                segs.append(f"[{bc}]▄[/]")
            elif tc == bc:
                segs.append(f"[{tc}]█[/]")
            else:
                segs.append(f"[{tc} on {bc}]▀[/]")
        rows.append("".join(segs))
    return rows


def render_prism_logo_ascii() -> list[str]:
    """Plain-text fallback logo for non-TTY / piped test environments."""
    return [
        "      /\\      ",
        "     /  \\     ",
        "    / /\\ \\    ",
        "   / /  \\ \\   ",
        "  / /____\\ \\  ",
        " /_/______\\_\\ ",
    ]


# ---------------------------------------------------------------------------
# English Catalog Mappings (Venues, 2026 LLMs, Strategies, Developer Params)
# ---------------------------------------------------------------------------
VENUE_LABELS_EN: dict[str, str] = {
    "schwab": "Charles Schwab (US Equities)",
    "ibkr": "Interactive Brokers (IBKR US Equities)",
    "binance": "Binance Spot (24/7 Crypto)",
    "bybit": "Bybit V5 Spot (24/7 Crypto)",
    "okx": "OKX V5 Spot (24/7 Crypto)",
}

LLM_LABELS_EN: dict[str, str] = {
    "deepseek": "DeepSeek Official (V4.1)",
    "openai": "OpenAI Official (GPT-6)",
    "openrouter": "OpenRouter Multi-Model Gateway",
    "gemini": "Google Gemini (OpenAI-Compat)",
    "qwen": "Alibaba Qwen (DashScope)",
    "siliconflow": "SiliconFlow (V4.1 / Qwen3.8)",
    "ollama": "Ollama Local Offline ($0)",
    "custom": "Custom OpenAI-Compatible Gateway",
}

STRATEGY_LABELS_EN: dict[str, str] = {
    "pure_math_cta": "Pure-Math CTA Momentum & Risk Engine (Cross-Sectional × Time-Series × QP × HMM)",
    "intraday_pulse": "PrismPulse-US 20-Stock 1s Micro-Momentum & VWAP Pulse Engine",
    "core_index": "Core Index SPY/QQQ 50/50",
    "broad_quant_50": "Broad Quant 50-Stock Multi-Factor (~2%/stock · 3% Hard Cap · RMT)",
    "alpha_stock_swing": "US 20-Stock Swing Engine (Pure-Math Causal Momentum & Risk)",
    "causal_leader_80_20": "Causal Leader 80/20 SPY/QQQ+SHY (Paper Observation)",
    "ml_etf_allocator": "ML ETF Meta-Allocator (Unvalidated)",
    "core_satellite_etf": "Core-Satellite Regime ETF (Unvalidated)",
    "prior_ml_etf": "Prior-Guided ML ETF (Unvalidated)",
    "us_vol_managed_core": "US Vol-Managed Core ETF (Unvalidated)",
    "etf_dual_momentum": "ETF Dual Momentum (Unvalidated)",
    "baa_canary": "BAA Canary Defense (Unvalidated)",
    "us_industry_momentum": "US Sector Momentum (Unvalidated)",
    "intraday": "Intraday Trend Breakout (Unvalidated)",
}

PARAM_LABELS_EN: dict[str, str] = {
    "llm_temperature": "LLM sampling temperature (0.0-0.2 recommended for strict JSON)",
    "llm_max_tokens": "Max completion tokens per call (bounds reserved budget)",
    "llm_refresh_minutes": "LLM news risk-light refresh cadence (minutes)",
    "llm_max_age_minutes": "Max acceptable LLM cache staleness (minutes)",
    "llm_cost_cap_usd": "Cumulative LLM spend hard cap (USD)",
    "llm_timeout_seconds": "LLM HTTP request timeout (seconds)",
    "llm_news_lookback_hours": "RSS news lookback window (hours)",
    "calm_bull_leverage": "Paper calm-bull max gross leverage (live hard-locked 1.0x)",
    "calm_bull_vix_max": "Calm-bull VIX ceiling threshold",
    "calm_bull_term_ratio_max": "VIX term-structure inversion trigger ratio",
    "panic_size_mult": "Panic inversion position scaling multiplier",
    "hard_stop_min_pct": "ATR hard stop-loss floor (decimal)",
    "hard_stop_max_pct": "ATR hard stop-loss ceiling (decimal)",
    "trailing_activate_pct": "Chandelier trailing take-profit activation gain",
    "score_power": "Leader score concentration exponent",
    "symevo_min_tstat": "Factor OOS graduation t-stat threshold",
    "symevo_min_steps": "Factor minimum non-overlapping OOS steps",
    "wdro_radius_scale": "WDRO Wasserstein robust ball radius scale",
    "hawkes_damping_scale": "Hawkes contagion tail damping scale",
    "max_positions": "Max concurrent paper position slots",
    "max_position_pct": "Single-position weight cap (paper)",
    "intraday_stop_loss_pct": "Intraday hard stop-loss threshold (decimal)",
    "daily_loss_limit_pct": "Daily drawdown circuit breaker (decimal)",
    "max_orders_per_day": "Daily max order count cap",
    "max_spread_bps": "Max allowed bid-ask spread (bps)",
    "limit_offset_bps": "Limit order price offset (bps)",
    "max_limit_deviation_pct": "Fat-finger max limit deviation (%)",
    "max_quote_age_s": "Max quote staleness (seconds)",
    "stale_order_cycles": "Cycles before auto-cancelling stale orders",
    "order_tif": "Limit order time-in-force (DAY / GTC)",
    "paper_fee_bps": "Simulated one-way fee (bps)",
    "paper_slippage_bps": "Simulated extra stress slippage (bps)",
    "loop_seconds": "Engine market-scan loop interval (seconds)",
}


# ---------------------------------------------------------------------------
# Full English Onboarding Guides (5 Venues + 8 2026-11 AI Gateways)
# ---------------------------------------------------------------------------
VENUE_GUIDES_EN: dict[str, dict[str, Any]] = {
    "schwab": {
        "title": "Charles Schwab US Equities API Setup Guide",
        "portal_url": "https://developer.schwab.com/",
        "portal_label": "Schwab Developer Portal",
        "summary": "US equities & ETF real-time quotes, OPRA options surface collection, and OAuth2 trading (tokens require browser re-auth every 7 days).",
        "steps": [
            "Register a developer account at developer.schwab.com and link your Charles Schwab brokerage account.",
            "Open Dashboard -> Create App and enable both 'Accounts and Trading Production' and 'Market Data Production'.",
            "Set Callback URL strictly to https://127.0.0.1:8182 (must match the local loopback listener).",
            "Once approved (Approved / Ready for Use), save credentials via `secret set schwab_app_key` and `secret set schwab_app_secret`.",
            "Run `python -m prismquant connect` for initial browser OAuth login and every 7 days on expiry.",
        ],
        "permissions_allow": [
            "Accounts and Trading Production (read-only + limit orders; live track hard-capped <= $100)",
            "Market Data Production (US real-time quotes, daily/minute bars, and free OPRA option chains)",
        ],
        "permissions_deny": [
            "NEVER upload App Secret or local token files to GitHub, cloud drives, or chat apps",
        ],
        "tips": "If app status stays Approved-Pending, wait for Schwab provisioning before OAuth login. Paper mode never sends real orders.",
    },
    "ibkr": {
        "title": "Interactive Brokers (IBKR) Client Portal Gateway Guide",
        "portal_url": "https://www.interactivebrokers.com/en/trading/ib-api.php",
        "portal_label": "IBKR Client Portal Web API",
        "summary": "Connects via IBKR local Client Portal Gateway (default https://127.0.0.1:5000) without storing plaintext brokerage passwords.",
        "steps": [
            "Download the lightweight official 'Client Portal Web API Gateway' Java bundle from IBKR.",
            "Unzip and run `bin/run.bat root/conf.yaml` to start local HTTPS gateway on https://127.0.0.1:5000.",
            "Open https://127.0.0.1:5000 in your browser and complete 2FA login with Paper (DUxxxxxx) or Live account.",
            "Keep Gateway URL at https://127.0.0.1:5000/v1/api (leave Strict SSL disabled for self-signed loopback cert).",
            "Run `venue test ibkr` to verify loopback session auth and live quotes.",
        ],
        "permissions_allow": [
            "Local 127.0.0.1 loopback gateway session auth (recommend DUxxxxxx Paper account first)",
            "US Equities real-time market data subscription",
        ],
        "permissions_deny": [
            "NEVER expose local port 5000 to the public internet or 0.0.0.0",
            "NEVER enable margin borrowing in live mode (hard-locked to 1.0x cash)",
        ],
        "tips": "IBKR gateway idles out after ~10 min; PrismQuant sends keep-alive ticks during regular sessions.",
    },
    "binance": {
        "title": "Binance Spot 24/7 API Setup Guide",
        "portal_url": "https://www.binance.com/en/my/settings/api-management",
        "portal_label": "Binance API Management",
        "summary": "Zero-key public 24/7 spot quotes & klines for paper mode; API keys needed only for balance checks or live spot execution.",
        "steps": [
            "[Optional for Paper] Public spot quotes require zero API keys — run `venue use binance` and `venue test` right away.",
            "For authenticated access: log in to Binance -> Profile -> Account -> API Management -> Create API.",
            "Select 'System generated (HMAC-SHA256)', label it (e.g. PrismQuant-Spot), and complete 2FA.",
            "Save via `secret set binance_api_key` and `secret set binance_api_secret` (Windows DPAPI encrypted).",
            "Strongly restrict API key to your trusted static IP in Binance API Management.",
        ],
        "permissions_allow": [
            "Enable Reading (account balances and spot orderbook)",
            "Enable Spot Trading (limit orders only; margin endpoints /sapi/v1/margin hard-blocked in code)",
        ],
        "permissions_deny": [
            "NEVER enable Withdrawals",
            "NEVER enable Futures / Perpetuals (/fapi and /dapi strictly blocked in code)",
            "NEVER enable Internal or Universal Transfers",
        ],
        "tips": "If api.binance.com is unreachable, configure an official mirror such as https://api1.binance.com or https://data-api.binance.vision.",
    },
    "bybit": {
        "title": "Bybit V5 Spot 24/7 API Setup Guide",
        "portal_url": "https://www.bybit.com/app/user/api-management",
        "portal_label": "Bybit V5 API Management",
        "summary": "Uses Bybit V5 unified spot endpoints with zero-key paper quotes; hard-locks category='spot' and isLeverage=0 in code.",
        "steps": [
            "[Optional for Paper] Public V5 spot quotes work without keys — run `venue test bybit` to verify latency.",
            "For authenticated access: Bybit -> Profile -> API -> Create New Key -> 'System-generated API Keys'.",
            "Choose 'API Transaction' with Read-Write and bind your static IP whenever possible.",
            "Under Unified Trading check ONLY 'Spot' trade & read permissions; uncheck all derivatives & transfers.",
            "Save via `secret set bybit_api_key` and `secret set bybit_api_secret` (DPAPI encrypted).",
        ],
        "permissions_allow": [
            "Spot Trade (spot limit placement, cancellation, and fill queries)",
            "Read-Only Wallet Balance (spot USDT balance queries)",
        ],
        "permissions_deny": [
            "NEVER enable Withdraw or Internal Transfer",
            "NEVER enable Contract / Derivatives / Options / USDC Perpetual",
        ],
        "tips": "Bybit HMAC uses recv_window=5000ms; keep Windows automatic clock sync enabled.",
    },
    "okx": {
        "title": "OKX V5 Spot 24/7 API Setup Guide",
        "portal_url": "https://www.okx.com/account/my-api",
        "portal_label": "OKX V5 API Management",
        "summary": "Uses OKX V5 spot endpoints with zero-key public quotes; live auth requires API Key, Secret, and Passphrase, hard-locked to tdMode='cash'.",
        "steps": [
            "[Optional for Paper] Public OKX spot quotes need zero keys — switch with `venue use okx`.",
            "For account auth: OKX -> Profile -> API -> Apply for V5 API -> Purpose: API Trading.",
            "Create a strong Passphrase (shown once) and save all three fields securely.",
            "Enable ONLY 'Read' and 'Trade' permissions and bind your outbound IP address.",
            "Save via `secret set okx_api_key`, `secret set okx_api_secret`, `secret set okx_api_passphrase`.",
        ],
        "permissions_allow": [
            "Read (balances and open order status)",
            "Trade (hard-locked to instType='SPOT' and tdMode='cash' pure spot)",
        ],
        "permissions_deny": [
            "NEVER enable Withdraw permission",
            "NEVER enable cross-currency margin or futures trading on the account",
        ],
        "tips": "Use unified BTCUSDT / ETHUSDT symbols; the OKX adapter automatically maps to BTC-USDT.",
    },
}

LLM_GUIDES_EN: dict[str, dict[str, Any]] = {
    "deepseek": {
        "portal_url": "https://platform.deepseek.com/api_keys",
        "portal_label": "DeepSeek Platform",
        "cost_hint": "deepseek-flash (DeepSeek-V4.1-Flash-1017, 1M ctx): $0.15/$0.60 off-peak, $0.30/$1.20 peak / 1M tokens",
        "steps": [
            "Open platform.deepseek.com, sign in, and confirm account balance > $1.",
            "Go to API keys -> Create API key, then run `secret set deepseek_api_key`.",
            "Recommended 2026 models: `deepseek-flash` (V4.1-Flash, strict JSON, lowest cost) or `deepseek-v4-pro` (V4-Pro-0813).",
        ],
    },
    "openai": {
        "portal_url": "https://platform.openai.com/api-keys",
        "portal_label": "OpenAI Platform",
        "cost_hint": "gpt-6-luna ~$0.10/$0.50, gpt-6.2-sol $2/$10, gpt-6.2-astra $8/$40 / 1M tokens",
        "steps": [
            "Sign in to platform.openai.com -> Settings -> API Keys -> Create new secret key.",
            "Run `secret set openai_api_key`; recommended: `gpt-6-luna` (high-freq risk filter), `gpt-6.1-terra`, `gpt-6.2-sol`, or flagship `gpt-6.2-astra`.",
        ],
    },
    "openrouter": {
        "portal_url": "https://openrouter.ai/keys",
        "portal_label": "OpenRouter Keys",
        "cost_hint": "Single key routing Claude 5.5 / Fable 5.2 / GPT-6.2 / Gemini 4 / DeepSeek V4.1",
        "steps": [
            "Sign in to openrouter.ai -> Keys -> Create Key (optional hard spend limit).",
            "Run `secret set openrouter_api_key`; recommended: `anthropic/claude-haiku-5.5`, `anthropic/claude-sonnet-5.5`, `anthropic/claude-fable-5.2`, `anthropic/claude-opus-5.5`, or `openai/gpt-6.2-astra`.",
        ],
    },
    "gemini": {
        "portal_url": "https://aistudio.google.com/app/apikey",
        "portal_label": "Google AI Studio",
        "cost_hint": "gemini-3.8-flash / gemini-3.5-flash-lite offer a free tier; flagship gemini-4-hydrogen & gemini-4-neon supported",
        "steps": [
            "Visit aistudio.google.com/app/apikey and click 'Create API key'.",
            "Run `secret set gemini_api_key`; connects via official OpenAI-compatible gateway (`gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-neon`).",
        ],
    },
    "qwen": {
        "portal_url": "https://bailian.console.aliyun.com/",
        "portal_label": "Alibaba Cloud DashScope",
        "cost_hint": "qwen3.8-flash ultra-low cost (~$0.05 / 1M input); qwen3.7-plus / qwen3.8-max / qwen4-max supported",
        "steps": [
            "Sign in to Alibaba Cloud Bailian (DashScope) console -> API-KEY -> Create API-KEY.",
            "Run `secret set qwen_api_key`; recommended: `qwen3.8-flash`, `qwen3.7-plus`, `qwen3.8-max`, or `qwen4-max`.",
        ],
    },
    "siliconflow": {
        "portal_url": "https://cloud.siliconflow.cn/account/ak",
        "portal_label": "SiliconFlow Console",
        "cost_hint": "Hosted DeepSeek-V4.1-Flash ~$0.15/$0.60 / 1M tokens with starter credits",
        "steps": [
            "Sign in to cloud.siliconflow.cn -> API Keys -> Create Key.",
            "Run `secret set siliconflow_api_key`; recommended: `deepseek-ai/DeepSeek-V4.1-Flash`, `deepseek-ai/DeepSeek-V4-Pro`, or `Qwen/Qwen3.8-27B`.",
        ],
    },
    "ollama": {
        "portal_url": "https://ollama.com/",
        "portal_label": "Ollama Local Engine",
        "cost_hint": "100% local offline execution — $0 cost, zero cloud egress, no API key required",
        "steps": [
            "Install Ollama and pull a model: `ollama pull qwen3.5:9b` (or `qwen3.8:27b` / `qwen3.6:27b`).",
            "Ensure Ollama is listening at `http://127.0.0.1:11434`, then run `llm test`.",
        ],
    },
    "custom": {
        "portal_url": "",
        "portal_label": "Any OpenAI-Compatible Gateway (vLLM / OneAPI / LiteLLM / DeepInfra)",
        "cost_hint": "Billed per your self-hosted or third-party gateway rules",
        "steps": [
            "Configure your full `/v1/chat/completions` endpoint URL in Web Settings or `user_config.json`.",
            "Set `llm model <id>` and optional `secret set custom_llm_api_key`, then run `llm test`.",
        ],
    },
}


def localize_venue_guide(vid: str, base_guide: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang == "en" and vid in VENUE_GUIDES_EN:
        return dict(VENUE_GUIDES_EN[vid])
    if lang == "zh-TW":
        return {
            **base_guide,
            "title": to_zh_tw(str(base_guide.get("title", ""))),
            "portal_label": to_zh_tw(str(base_guide.get("portal_label", ""))),
            "summary": to_zh_tw(str(base_guide.get("summary", ""))),
            "steps": [to_zh_tw(str(s)) for s in (base_guide.get("steps") or [])],
            "permissions_allow": [to_zh_tw(str(p)) for p in (base_guide.get("permissions_allow") or [])],
            "permissions_deny": [to_zh_tw(str(p)) for p in (base_guide.get("permissions_deny") or [])],
            "tips": to_zh_tw(str(base_guide.get("tips", ""))),
        }
    return dict(base_guide)


def localize_llm_guide(pid: str, base_guide: dict[str, Any], lang: str) -> dict[str, Any]:
    if lang == "en" and pid in LLM_GUIDES_EN:
        return dict(LLM_GUIDES_EN[pid])
    if lang == "zh-TW":
        return {
            **base_guide,
            "portal_label": to_zh_tw(str(base_guide.get("portal_label", ""))),
            "cost_hint": to_zh_tw(str(base_guide.get("cost_hint", ""))),
            "steps": [to_zh_tw(str(s)) for s in (base_guide.get("steps") or [])],
        }
    return dict(base_guide)


def venue_label(vid: str, base_label: str, lang: str) -> str:
    if lang == "en":
        return VENUE_LABELS_EN.get(vid, base_label)
    if lang == "zh-TW":
        return to_zh_tw(base_label)
    return base_label


def llm_label(pid: str, base_label: str, lang: str) -> str:
    if lang == "en":
        return LLM_LABELS_EN.get(pid, base_label)
    if lang == "zh-TW":
        return to_zh_tw(base_label)
    return base_label


def strategy_label(sid: str, base_label: str, lang: str) -> str:
    if lang == "en":
        return STRATEGY_LABELS_EN.get(sid, base_label)
    if lang == "zh-TW":
        return to_zh_tw(base_label)
    return base_label


def param_label(key: str, base_label: str, lang: str) -> str:
    if lang == "en":
        return PARAM_LABELS_EN.get(key, base_label)
    if lang == "zh-TW":
        return to_zh_tw(base_label)
    return base_label
