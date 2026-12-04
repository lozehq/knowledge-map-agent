"""P1 (2026-04): AdvisoryPlanner — 后端基于意图 + 用户原文生成候选查询计划,
作为 advisory 注入对话, 模型可采纳/修改/补充。

为什么不做"完整 SearchPlanner"(纯后端决策搜索):
  - 把搜索决策完全收回后端 = 损失模型对上下文的理解
    例: 用户问"刚才那个怎么用 site: 限定" — 模型能从 history 推断 "site: gov.cn",
        硬编码后端 planner 看不到这种细微 cue.
  - Advisory 模式让两层互补: 后端给基线候选(年份/site:/同义词), 模型自由组合.

设计原则:
  - 纯函数: generate_query_suggestions(user_text, intent) → list[str]
  - 启发式: 不调 LLM, 不查外部资源, < 1ms 完成
  - 输出 prompt 段落明确说"建议非命令", 不限制模型自由发挥
  - 与 chat.py 现有 _build_search_plan_prompt 互补: 后者只讲"原则",
    本模块给出"具体候选"
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


_SEARCH_INTENTS = {'search_research', 'search_policy', 'deep_research'}


@dataclass(frozen=True)
class PlannedQuery:
    query: str
    route: str
    purpose: str
    priority: str = 'P1'


@dataclass(frozen=True)
class SearchPlan:
    intent: str
    dimensions: dict[str, str]
    required_classes: list[str]
    queries: list[PlannedQuery]
    verification_rules: list[str]


# 常见停用词 — 简短中英文混合表, 不追求覆盖所有, 只去掉最高频干扰词
_STOPWORDS = {
    # 中文功能词
    '的', '了', '在', '是', '有', '和', '就', '不', '都', '一', '一个', '到', '说', '要', '去',
    '会', '着', '看', '好', '自己', '什么', '怎么', '为什么', '如何', '哪里', '帮', '我们', '请',
    # 中文连接词
    '与', '及', '或', '以', '又', '但', '虽然', '然后', '所以', '因为',
    # 中文常见动词(对搜索 query 不重要)
    '查询', '搜索', '帮我', '搜', '找', '找一下', '看看',
    # 用户话术开头 (常出现但不是搜索 keyword)
    '我想', '了解', '想要', '希望', '需要', '能否', '可否', '麻烦',
    # 英文常用 stopwords
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'been', 'has', 'have', 'had',
    'do', 'does', 'did', 'and', 'or', 'but', 'if', 'so', 'on', 'in', 'at', 'by',
    'for', 'with', 'from', 'about', 'i', 'we', 'you', 'they', 'he', 'she', 'it',
    'this', 'that', 'these', 'those', 'me', 'us', 'them',
}


# 同义词组 (双向替换). 检测 query 含某词时, 候选里尝试替换为同组其它词.
_SYNONYM_GROUPS: list[set[str]] = [
    {'AI', '人工智能'},
    {'机器学习', 'ML'},
    {'大模型', 'LLM', '大语言模型'},
    {'政策', '办法', '规定', '通知'},
    {'补贴', '资助', '专项资金', '项目资金'},
    {'最新', '近期', '今年'},
]


_DOMAIN_TERMS = [
    '人工智能', 'AI', '大模型', '大语言模型', 'LLM', '智能体', 'Agent',
    '政策', '通知', '公示', '名单', '认定', '申报', '指南', '实施细则',
    '补贴', '奖励', '专项资金', '算力券', '算力', '数据集', '示范场景',
    '公众号', '微信', '工信厅', '科技厅', '发改委', '政府',
    '企业背调', '企业调查', '合同审查', '知识库', '向量模型',
    '工商信息', '注册资本', '法定代表人', '股权结构', '司法风险',
    '行政处罚', '失信被执行', '知识产权', '商标', '专利', '招投标',
]


_ENTERPRISE_RESEARCH_MARKERS = (
    '企业调查', '企业背调', '背调', '尽调', '工商信息', '公司调查',
    '公司调研', '企业尽调', '股权结构', '司法风险', '注册资本',
)


# R3++ (2026-04-26) 省份感知: 用户问"湖南省 X 政策"时, LLM 默认只搜省会(长沙) + 偶尔串
# 一两个老牌经济中心. 后果:
#   - 省级文件命中率高(因为长沙转载多), 但其他地市政策完全漏检
#   - 公众号检索词太窄(只搜"长沙工信", 不知道"湘工信"是省厅号)
#   - 用户体验是"我问的是省, 他给的全是省会"
#
# 这张表是 advisory 候选源, 不是黑白名单. 每个省提供:
#   cities:  4-6 个有 AI/经济活跃度的地级市 (省会排第一, 次发达地市次之)
#   depts:   省级关键厅局 (工信 / 科技 / 发改 是 AI 政策三大主体)
#   wechat:  省级官方公众号 (新华社系或厅局自营号, 用做 wechat_search 关键词种子)
#
# 数据原则:
#   - 每条数据都基于公开可查 (省政府官网 / 厅局官网 / 公众号原名), 不编造
#   - 西藏/青海/宁夏/新疆/海南这些发布频次低的省份只列首府 + 不展开,
#     因为给 LLM 5 个低频次城市反而拖慢搜索 (advisory 不是越多越好)
#   - 每省 cities 上限 6, 防止某次 search 把 12 个城市轮一遍, 12 round 也跑不完
_PROVINCE_CONTEXT: dict[str, dict[str, list[str]]] = {
    '湖南': {
        'cities': ['长沙', '株洲', '湘潭', '岳阳', '衡阳', '邵阳'],
        'depts':  ['湖南省工信厅', '湖南省科技厅', '湖南省发改委'],
        'wechat': ['湘工信', '湖南科技', '湘发改', '湖南省人民政府'],
    },
    '广东': {
        'cities': ['广州', '深圳', '东莞', '佛山', '珠海', '中山'],
        'depts':  ['广东省工信厅', '广东省科技厅', '广东省发改委'],
        'wechat': ['广东工信', '广东科技', '南方+'],
    },
    '江苏': {
        'cities': ['南京', '苏州', '无锡', '常州', '南通', '徐州'],
        'depts':  ['江苏省工信厅', '江苏省科技厅', '江苏省发改委'],
        'wechat': ['江苏工信', '江苏科技', '新华日报'],
    },
    '浙江': {
        'cities': ['杭州', '宁波', '温州', '绍兴', '嘉兴', '金华'],
        'depts':  ['浙江省经信厅', '浙江省科技厅', '浙江省发改委'],
        'wechat': ['浙江经信', '浙江科技', '浙江发布'],
    },
    '山东': {
        'cities': ['济南', '青岛', '烟台', '淄博', '潍坊', '威海'],
        'depts':  ['山东省工信厅', '山东省科技厅', '山东省发改委'],
        'wechat': ['山东工信', '山东科技'],
    },
    '四川': {
        'cities': ['成都', '绵阳', '德阳', '宜宾', '南充', '乐山'],
        'depts':  ['四川省经信厅', '四川省科技厅', '四川省发改委'],
        'wechat': ['四川经信', '四川科技'],
    },
    '河南': {
        'cities': ['郑州', '洛阳', '开封', '南阳', '新乡', '许昌'],
        'depts':  ['河南省工信厅', '河南省科技厅', '河南省发改委'],
        'wechat': ['河南工信', '河南科技'],
    },
    '湖北': {
        'cities': ['武汉', '宜昌', '襄阳', '黄石', '荆州', '十堰'],
        'depts':  ['湖北省经信厅', '湖北省科技厅', '湖北省发改委'],
        'wechat': ['湖北经信', '湖北科技', '湖北日报'],
    },
    '福建': {
        'cities': ['福州', '厦门', '泉州', '漳州', '莆田', '宁德'],
        'depts':  ['福建省工信厅', '福建省科技厅', '福建省发改委'],
        'wechat': ['福建工信', '福建科技'],
    },
    '安徽': {
        'cities': ['合肥', '芜湖', '蚌埠', '安庆', '马鞍山', '滁州'],
        'depts':  ['安徽省经信厅', '安徽省科技厅', '安徽省发改委'],
        'wechat': ['安徽经信', '安徽科技'],
    },
    '江西': {
        'cities': ['南昌', '赣州', '九江', '上饶', '宜春', '吉安'],
        'depts':  ['江西省工信厅', '江西省科技厅', '江西省发改委'],
        'wechat': ['江西工信', '江西科技'],
    },
    '陕西': {
        'cities': ['西安', '咸阳', '宝鸡', '渭南', '汉中', '榆林'],
        'depts':  ['陕西省工信厅', '陕西省科技厅', '陕西省发改委'],
        'wechat': ['陕西工信', '陕西科技'],
    },
    '河北': {
        'cities': ['石家庄', '唐山', '保定', '廊坊', '邯郸', '秦皇岛'],
        'depts':  ['河北省工信厅', '河北省科技厅', '河北省发改委'],
        'wechat': ['河北工信', '河北科技'],
    },
    '辽宁': {
        'cities': ['沈阳', '大连', '鞍山', '抚顺', '营口'],
        'depts':  ['辽宁省工信厅', '辽宁省科技厅', '辽宁省发改委'],
        'wechat': ['辽宁工信', '辽宁科技'],
    },
    '广西': {
        'cities': ['南宁', '柳州', '桂林', '北海', '梧州'],
        'depts':  ['广西工信厅', '广西科技厅', '广西发改委'],
        'wechat': ['广西工信', '广西科技'],
    },
    '云南': {
        'cities': ['昆明', '曲靖', '玉溪', '楚雄', '大理'],
        'depts':  ['云南省工信厅', '云南省科技厅', '云南省发改委'],
        'wechat': ['云南工信', '云南科技'],
    },
    '贵州': {
        'cities': ['贵阳', '遵义', '六盘水', '安顺', '毕节'],
        'depts':  ['贵州省工信厅', '贵州省科技厅', '贵州省发改委'],
        'wechat': ['贵州工信', '贵州科技'],
    },
    '甘肃': {
        'cities': ['兰州', '天水', '酒泉', '嘉峪关', '武威'],
        'depts':  ['甘肃省工信厅', '甘肃省科技厅', '甘肃省发改委'],
        'wechat': ['甘肃工信', '甘肃科技'],
    },
    '黑龙江': {
        'cities': ['哈尔滨', '齐齐哈尔', '大庆', '佳木斯', '牡丹江'],
        'depts':  ['黑龙江省工信厅', '黑龙江省科技厅', '黑龙江省发改委'],
        'wechat': ['黑龙江工信', '黑龙江科技'],
    },
    '吉林': {
        'cities': ['长春', '吉林', '四平', '通化', '白山'],
        'depts':  ['吉林省工信厅', '吉林省科技厅', '吉林省发改委'],
        'wechat': ['吉林工信', '吉林科技'],
    },
    '山西': {
        'cities': ['太原', '大同', '运城', '长治', '临汾'],
        'depts':  ['山西省工信厅', '山西省科技厅', '山西省发改委'],
        'wechat': ['山西工信', '山西科技'],
    },
    '内蒙古': {
        'cities': ['呼和浩特', '包头', '鄂尔多斯', '赤峰', '通辽'],
        'depts':  ['内蒙古工信厅', '内蒙古科技厅', '内蒙古发改委'],
        'wechat': ['内蒙古工信', '内蒙古科技'],
    },
    '海南': {
        'cities': ['海口', '三亚', '儋州', '琼海'],
        'depts':  ['海南省工信厅', '海南省科技厅', '海南省发改委'],
        'wechat': ['海南工信', '海南发布'],
    },
    # 直辖市单独处理: 不展开下辖区(用户问"上海政策"不会要求"浦东新区"细分)
    '北京': {
        'cities': ['海淀', '朝阳', '中关村', '亦庄', '通州'],
        'depts':  ['北京经信局', '北京科委', '北京市人工智能产业联盟'],
        'wechat': ['北京经信局', '北京科委', '北京发布'],
    },
    '上海': {
        'cities': ['浦东', '徐汇', '张江', '杨浦', '长宁'],
        'depts':  ['上海经信委', '上海科委', '上海市发改委'],
        'wechat': ['上海经信委', '上海科委', '浦东发布'],
    },
    '天津': {
        'cities': ['滨海新区', '河西', '南开', '河北区'],
        'depts':  ['天津工信局', '天津科技局', '天津市发改委'],
        'wechat': ['天津工信', '天津科技'],
    },
    '重庆': {
        'cities': ['两江新区', '渝北', '九龙坡', '渝中', '永川'],
        'depts':  ['重庆经信委', '重庆科技局', '重庆发改委'],
        'wechat': ['重庆经信委', '重庆科技局'],
    },
}


def _detect_province(text: str) -> str | None:
    """检测用户原文中提到的省/直辖市. 返回 _PROVINCE_CONTEXT 的键, 或 None.

    匹配策略 (按优先级):
      1. 显式带后缀: "湖南省" / "广东省" / "上海市" — 最高优先, 避免歧义
      2. 裸名: "湖南" / "广东" / "上海"
      3. 多省命中: 选第一个出现的(不打乱用户语序)

    海南/河南 都含"南", 但走整词匹配 (在键名外加边界), 不会误判.
    """
    if not text:
        return None
    # 优先匹配带 "省" / "市" 后缀的全称, 避免 "海南" 误命中 "海南岛"
    for name in _PROVINCE_CONTEXT:
        suffix = '市' if name in ('北京', '上海', '天津', '重庆') else '省'
        if f'{name}{suffix}' in text:
            return name
    # 退化到裸名匹配 — 按出现位置选最早的
    earliest_pos = -1
    earliest_name: str | None = None
    for name in _PROVINCE_CONTEXT:
        pos = text.find(name)
        if pos < 0:
            continue
        if earliest_pos < 0 or pos < earliest_pos:
            earliest_pos = pos
            earliest_name = name
    return earliest_name


def _topic_minus_province(text: str, province: str) -> str:
    """从用户原文里剥离省/市名, 留下话题词. 用于构造"{城市} {话题} {年份}"模板.

    例: "湖南省最新AI政策补贴智能体" → "最新AI政策补贴智能体"
    """
    if not text or not province:
        return text or ''
    suffix = '市' if province in ('北京', '上海', '天津', '重庆') else '省'
    cleaned = text.replace(f'{province}{suffix}', '').replace(province, '')
    return ' '.join(cleaned.split())


def _extract_core_keywords(text: str, max_n: int = 4) -> list[str]:
    """从 user_text 简单提取核心 keyword (停用词过滤 + 长度 ≥2)."""
    if not text:
        return []
    parts = re.split(r'[\s,，.。、!！?？:：;；()（）\[\]【】]+', text)
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p.lower() in _STOPWORDS:
            continue
        if len(p) < 2:
            continue
        # 同一 keyword 不重复输出 (lowercase 比较, 兼顾中英文)
        key = p.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= max_n:
            break
    return out


def _current_year() -> int:
    """当前年份 (Asia/Shanghai)."""
    return datetime.now(tz=timezone(timedelta(hours=8))).year


def _has_chinese(text: str) -> bool:
    return any('一' <= c <= '鿿' for c in text or '')


def _is_enterprise_research(text: str) -> bool:
    return any(marker in (text or '') for marker in _ENTERPRISE_RESEARCH_MARKERS)


def _dedupe_queries(queries: list[PlannedQuery], cap: int) -> list[PlannedQuery]:
    seen: set[str] = set()
    out: list[PlannedQuery] = []
    for item in queries:
        q = ' '.join(str(item.query or '').split())
        key = q.lower()
        if not q or key in seen:
            continue
        seen.add(key)
        out.append(PlannedQuery(q, item.route, item.purpose, item.priority))
        if len(out) >= cap:
            break
    return out


def _extract_semantic_terms(text: str, max_n: int = 8) -> list[str]:
    """Extract domain terms from Chinese mixed text without relying on word spacing."""
    if not text:
        return []
    terms: list[str] = []
    seen: set[str] = set()

    province = _detect_province(text)
    if province:
        terms.append(province)
        seen.add(province.lower())

    for term in _DOMAIN_TERMS:
        if term in text and term.lower() not in seen:
            terms.append(term)
            seen.add(term.lower())
        if len(terms) >= max_n:
            return terms

    for token in re.findall(r'[A-Za-z][A-Za-z0-9_\-+.]{1,}|[0-9]{4}', text):
        key = token.lower()
        if key not in seen:
            terms.append(token)
            seen.add(key)
        if len(terms) >= max_n:
            break
    return terms


def _try_synonym_swap(text: str) -> str | None:
    """如果 text 命中某个同义词组, 返回首个同义词替换后的文本; 否则 None."""
    if not text:
        return None
    for group in _SYNONYM_GROUPS:
        for token in group:
            # 整词匹配 (CJK 不需要 \b 因为它对 CJK 失效, 用 lookahead/lookbehind 简化为 in)
            if token in text:
                # 替换为组内第一个非 token 的词 (做一次同义切换)
                others = [t for t in group if t != token]
                if not others:
                    continue
                return text.replace(token, others[0], 1)
    return None


def build_structured_search_plan(user_text: str, intent: str) -> SearchPlan | None:
    """Build a deterministic search plan before the LLM starts using tools."""
    text = (user_text or '').strip()
    if not text or intent not in _SEARCH_INTENTS:
        return None

    cur_year = _current_year()
    province = _detect_province(text) or ''
    keywords = _extract_semantic_terms(text, max_n=8) or _extract_core_keywords(text, max_n=5)
    keyword_text = ' '.join(keywords) if keywords else text
    is_chinese = _has_chinese(text)
    swapped = _try_synonym_swap(text)
    queries: list[PlannedQuery] = [
        PlannedQuery(text, 'web_search', '原始用户意图基线检索', 'P0'),
    ]

    dimensions = {
        'core_terms': keyword_text,
        'region': province or '未限定',
        'time_scope': str(cur_year) if str(cur_year) in text or '最新' in text or '今年' in text else '需补年份限定',
        'authority_sources': '政府/主管部门/原文正文' if intent == 'search_policy' else '官网/论文/文档/高可信媒体',
    }

    required_classes = [
        '原始意图检索',
        '权威源限定检索',
        '同义词/正式名称改写检索',
        '标题/文件名反查检索',
        '正文读取与来源验证',
    ]
    verification_rules = [
        '搜索结果只用于选择链接, 不能直接写入最终事实。',
        '每个关键事实必须来自 fetch_url / wechat_fetch / load_reference 成功读取的正文。',
        '如果来源无法读取或未验证, 最终答案标注“未验证”或删除该事实。',
        '最终表格必须保留可点击信息源链接。',
    ]

    if intent == 'search_policy':
        if str(cur_year) not in text:
            queries.append(PlannedQuery(f'{text} {cur_year}', 'web_search', '当前年份限定', 'P0'))
        if is_chinese:
            queries.append(PlannedQuery(f'{text} site:gov.cn', 'web_search', '政府官网限定', 'P0'))
        queries.append(PlannedQuery(f'{keyword_text} {cur_year} 通知 公示 名单 认定', 'web_search', '政策标题反查', 'P0'))
        queries.append(PlannedQuery(f'{keyword_text} {cur_year} 申报指南 实施细则 政策解读', 'web_search', '申报与细则反查', 'P1'))

        if province:
            ctx = _PROVINCE_CONTEXT[province]
            topic = _topic_minus_province(text, province) or f'AI 人工智能 政策 {cur_year}'
            for dept in (ctx.get('depts') or [])[:2]:
                queries.append(PlannedQuery(f'{dept} {topic} {cur_year}', 'web_search', '省级主管部门检索', 'P0'))
            for city in (ctx.get('cities') or [])[1:4]:
                queries.append(PlannedQuery(f'{city} {topic} {cur_year}', 'web_search', '非省会地市覆盖', 'P1'))
            for account in (ctx.get('wechat') or [])[:2]:
                queries.append(PlannedQuery(f'{account} {topic} {cur_year}', 'wechat_search', '官方公众号账号检索', 'P1'))
                queries.append(PlannedQuery(f'site:mp.weixin.qq.com {account} {topic} 通知 名单 {cur_year}', 'web_search', '公众号网页反查', 'P1'))
            dimensions['coverage_rule'] = f'至少覆盖 1 个省级来源、2 个非省会地市、1 个官方公众号动态。'

    else:
        if _is_enterprise_research(text):
            dimensions['authority_sources'] = '工商登记/企业信用/司法公开/知识产权/招投标/官网新闻'
            dimensions['coverage_rule'] = '至少覆盖工商基础、股权/高管、司法风险、知识产权、经营动态 5 类证据。'
            required_classes.extend([
                '企业工商基础信息',
                '股权与高管穿透',
                '司法/行政/信用风险',
                '知识产权与资质',
                '经营动态与舆情',
            ])
            queries.extend([
                PlannedQuery(f'{text} 企业工商结构化数据', 'aiqicha_lookup/qcc_lookup/enscan_lookup/xiaolanben_lookup', '企业结构化数据源优先', 'P0'),
                PlannedQuery(f'{text} 工商信息 注册资本 法定代表人 股权结构', 'web_search', '工商基础反查', 'P0'),
                PlannedQuery(f'{text} 司法风险 行政处罚 失信 被执行 裁判文书', 'web_search', '风险合规反查', 'P0'),
                PlannedQuery(f'{text} 商标 专利 软件著作权 知识产权', 'web_search', '知识产权反查', 'P1'),
                PlannedQuery(f'{text} 招投标 融资 新闻 舆情 官网', 'web_search', '经营动态反查', 'P1'),
                PlannedQuery(f'{text} site:creditchina.gov.cn OR site:gsxt.gov.cn', 'web_search', '国家信用/工商权威源限定', 'P1'),
            ])
        if swapped and swapped != text:
            queries.append(PlannedQuery(swapped, 'web_search', '同义词改写检索', 'P0'))
        if keyword_text:
            queries.append(PlannedQuery(f'{keyword_text} official documentation', 'web_search', '官方文档/官网限定', 'P1'))
            queries.append(PlannedQuery(f'{keyword_text} paper benchmark case study', 'web_search', '论文/案例/评测检索', 'P1'))
            queries.append(PlannedQuery(f'{keyword_text} best practices architecture', 'web_search', '工程实践检索', 'P1'))
        if is_chinese:
            queries.append(PlannedQuery(f'{keyword_text} 方案 架构 最佳实践', 'web_search', '中文实践资料检索', 'P1'))

    cap = 14 if intent == 'search_policy' else 8
    return SearchPlan(
        intent=intent,
        dimensions=dimensions,
        required_classes=required_classes,
        queries=_dedupe_queries(queries, cap),
        verification_rules=verification_rules,
    )


def generate_query_suggestions(user_text: str, intent: str) -> list[str]:
    """根据用户原文 + 意图, 生成候选 query.

    候选基线 (按意图差异化):
      所有 search 类:
        1. 原文 (作为 baseline 永远在第一位)
      search_policy 专属:
        2. 原文 + 当前年份
        3. 原文 + site:gov.cn (政府官网过滤)
        4. 核心 keywords + 申报指南 OR 实施细则
        5+. 省份感知扩展 (R3++ 2026-04-26):
            - 检测到湖南/广东等省份时, 追加: 省级文件 + 3 地市 + 1 省厅 + 1 公众号 query
            - 防止 LLM 默认只搜省会, 漏检其他地市
      search_research 专属:
        2. 同义词替换版本 (AI ↔ 人工智能 等)
        3. 核心 keyword + best practices (英文/学术视角)
      url_fetch / 其它意图: 返回空列表 (无搜索语境)

    Returns:
        list[str], 长度 ≤ 12 (政策省份扩展时), 否则 ≤ 5. 已去重.
    """
    text = (user_text or '').strip()
    if not text:
        return []

    if intent not in _SEARCH_INTENTS:
        # url_fetch / time / calculation / 等无搜索语境的意图不出建议
        return []

    plan = build_structured_search_plan(text, intent)
    if plan:
        return [item.query for item in plan.queries]

    raw: list[str] = [text]
    # 政策省份扩展时把上限提到 9, 否则保持原来的 5 (技术/学术问题不需要扩太多)
    cap = 5

    if intent == 'search_policy':
        cur_year = _current_year()
        if str(cur_year) not in text:
            raw.append(f'{text} {cur_year}')
        # site:gov.cn 只对中国政策类话题有效, 海外政策不该这么加.
        # 简化判断: 含中文字符就认为是中国话题
        if any('一' <= c <= '鿿' for c in text):
            raw.append(f'{text} site:gov.cn')
        # 申报指南扩展 — 仅中文政策话题适用 (海外政策不会用"申报指南"这种中文术语)
        is_chinese_topic = any('一' <= c <= '鿿' for c in text)
        keywords = _extract_core_keywords(text, max_n=3)
        if is_chinese_topic and keywords and '申报' not in text and '实施' not in text:
            kw_q = ' '.join(keywords)
            raw.append(f'{kw_q} {cur_year} 申报指南 OR 实施细则')

        # R3++ (2026-04-26) 省份感知扩展
        province = _detect_province(text)
        if province:
            cap = 12  # 政策类需要覆盖“官方文件 / 地市 / 公众号 / 标题反查”多通道
            ctx = _PROVINCE_CONTEXT[province]
            topic = _topic_minus_province(text, province)
            if not topic.strip():
                # 用户原文只有省名 (e.g. "湖南省") 没有话题词, 只补年份扩展
                topic = f'AI 人工智能 政策 {cur_year}'

            # 1) 省厅级 query — 优先级最高, 因为最权威
            if ctx['depts']:
                raw.append(f'{ctx["depts"][0]} {topic} {cur_year}')

            # 2) 3 个地级市 — 跳过省会(用户已经能搜到), 主推次发达地市. 这是关键 fix:
            #    LLM 默认搜省会, 我们这里扔出非省会候选给它. 顺序按 cities[1:4]
            #    (即第 2-4 个城市, 跳过 cities[0]=省会).
            non_capital = ctx['cities'][1:4] if len(ctx['cities']) >= 2 else []
            for city in non_capital:
                raw.append(f'{city} {topic} {cur_year}')

            # 3) 公众号关键词 (送进 wechat_search) — 1 条够了, 多了模型也只挑一条
            if ctx['wechat']:
                raw.append(f'{ctx["wechat"][0]} {topic} {cur_year}')
                raw.append(f'site:mp.weixin.qq.com {ctx["wechat"][0]} {topic} 名单 通知 {cur_year}')

            # 4) 结果反查型 query — 用户问“最新政策/公众号”时，仅搜原句很容易漏掉正式文件标题。
            #    这里主动加入政策文种、名单、公示、实施细则等检索词，让模型从“用户语义”
            #    转成更接近政府/公众号标题的表达。
            raw.append(f'{province} {topic} 名单 公示 通知 认定 {cur_year} site:gov.cn')
            raw.append(f'{province} {topic} 申报指南 政策奖励 实施细则 {cur_year}')

    elif intent == 'search_research':
        # 同义词替换
        swapped = _try_synonym_swap(text)
        if swapped and swapped != text:
            raw.append(swapped)
        # best practices 后缀 (用核心 keyword, 不用整句, 防止英文 query 太长)
        keywords = _extract_core_keywords(text, max_n=2)
        if keywords:
            kw_q = ' '.join(keywords)
            raw.append(f'{kw_q} best practices')

    # 去重 + 长度限制
    seen: set[str] = set()
    out: list[str] = []
    for s in raw:
        s_norm = ' '.join(s.lower().split())
        if s_norm in seen or not s_norm:
            continue
        seen.add(s_norm)
        out.append(s.strip())
        if len(out) >= cap:
            break
    return out


def build_advisory_plan_prompt(user_text: str, intent: str) -> str:
    """生成 advisory 搜索计划 prompt 段落.

    返回空字符串表示本轮无适用建议(由调用方决定是否注入到 system_segments).
    """
    suggestions = generate_query_suggestions(user_text, intent)
    if not suggestions:
        return ''
    plan = build_structured_search_plan(user_text, intent)

    listed = '\n'.join(f'   {i + 1}. `{s}`' for i, s in enumerate(suggestions))

    # R3++ (2026-04-26) 省份感知补充: 候选里如果出现非省会地市, 同步在 prompt 里
    # 强调"省份覆盖"硬规则, 避免 LLM 看到候选还是只搜省会.
    province_note = ''
    if intent == 'search_policy':
        province = _detect_province(user_text or '')
        if province:
            ctx = _PROVINCE_CONTEXT.get(province) or {}
            cities = ctx.get('cities') or []
            depts = ctx.get('depts') or []
            wechat = ctx.get('wechat') or []
            non_capital = cities[1:4] if len(cities) >= 2 else []
            province_note = (
                '\n\n## ⚠ 省份覆盖率硬规则\n\n'
                f'本轮检测到用户问的是 **{province}**(全省/直辖市级)。**禁止只返回 '
                f'{cities[0] if cities else "省会"} 一个城市的政策** — 用户问省, 你给市, '
                '这是答非所问。\n\n'
                f'**最少覆盖**(否则在最终答复结尾标注 "本次省内覆盖不足, 建议二次检索"):\n'
                f'- ≥ 1 条**省级文件** (来源 {", ".join(depts) if depts else "省工信厅 / 科技厅 / 发改委"})\n'
                f'- ≥ 2 个**非省会地市**的同类政策 '
                f'(候选: {", ".join(non_capital) if non_capital else "本省其他地级市"})\n'
                f'- ≥ 1 条来自**省级官方公众号**的最新动态 '
                f'(种子: {", ".join(wechat[:2]) if wechat else "省级官方公众号"} — '
                f'用 wechat_search 时把这些当 query 直接搜)\n\n'
                f'**反模式自检**: 写答复前看一遍引用列表, '
                f'如果 80% 来源都是 {cities[0] if cities else "省会"}, 立刻补一次 '
                f'`web_search("非省会地市 + 话题 + 年份")` 再回答。'
            )

    generic_search_contract = (
        '### 通用检索编排规则\n\n'
        '- 先做语义拆解: `核心实体`、`用户真实意图`、`时间范围`、`地域/行业限定`、`权威渠道`、`同义词/正式名称`。\n'
        '- 至少生成 3 类 query: 原始意图 query、权威源限定 query、标题/文件名反查 query。\n'
        '- 对同一问题使用多路检索: 关键词搜索、站点限定、同义词改写、时间限定; 不能只把用户原句丢给搜索引擎。\n'
        '- 搜到结果后必须二次规划: 从高相关标题里抽取正式名称、发文机关、日期、编号，再生成下一轮反查 query。\n'
        '- 最终答案只能引用已 fetch/read 成功的正文来源; search snippet 只能用来选链接, 不能当事实依据。\n\n'
    )

    plan_block = ''
    if plan:
        dims = '\n'.join(f'- {k}: {v}' for k, v in plan.dimensions.items())
        classes = '\n'.join(f'- {item}' for item in plan.required_classes)
        routed = '\n'.join(
            f'   {i + 1}. `{q.query}` → {q.route} · {q.priority} · {q.purpose}'
            for i, q in enumerate(plan.queries)
        )
        checks = '\n'.join(f'- {item}' for item in plan.verification_rules)
        plan_block = (
            '## 🧱 结构化 SearchPlan (本轮强约束)\n\n'
            '### 检索维度\n'
            f'{dims}\n\n'
            '### 必须覆盖的检索类别\n'
            f'{classes}\n\n'
            '### 候选工具路线\n'
            f'{routed}\n\n'
            '### 验证规则\n'
            f'{checks}\n\n'
        )

    return (
        '## 🗺 查询规划建议 (Advisory, 非强制)\n\n'
        '后端基于本轮意图与用户问题给出以下候选 query, 你可以**采纳、修改或补充**, '
        '最终由你决定 web_search 的实际 query:\n\n'
        f'{listed}\n\n'
        f'{plan_block}'
        f'{generic_search_contract}'
        '### 检索词设计规则\n\n'
        '- 不要只复用用户原句。先把用户问题拆成 `主体/地域/时间/文件类型/发布渠道/同义词`。\n'
        '- 政策类优先搜权威源: 政府官网、工信/科技/发改部门官网; 公众号只作为动态和解读补充。\n'
        '- 公众号检索要同时覆盖账号名、标题词、正式文件名和 `site:mp.weixin.qq.com` 反查。\n'
        '- 每轮搜索后根据返回标题继续生成“标题反查 query”, 不能只沿用第一轮关键词。\n\n'
        '**记住**:\n'
        '- 这是建议而非命令. 你可以构造完全不同的 query.\n'
        '- 但应该至少调 2-3 次 web_search 用不同 query 交叉验证, 不要只搜一次就答复.\n'
        '- 不同 query 之间应该有维度差异 (年份/语言/限定域名/同义词), 而不是改一个标点'
        f'{province_note}'
    )


__all__ = [
    'PlannedQuery',
    'SearchPlan',
    'build_structured_search_plan',
    'generate_query_suggestions',
    'build_advisory_plan_prompt',
]
