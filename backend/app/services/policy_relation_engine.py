from __future__ import annotations

import hashlib
import re
from typing import Any

try:
    import cpca as _cpca
except Exception:  # pragma: no cover - optional fallback for partial installs
    _cpca = None


ALGORITHM_VERSION = 'policy-graph-v1.0'

# V1 实际收敛范围 (与 docs/policy-graph-relation-engine.md 第 4 节有差异):
#   已实现 4/6 类边: region_hierarchy / policy_lifecycle / time_sequence / issuer_group
#   未实现: semantic_related / shared_project_entity (规划在 V2)
#   注意: 'issuer_group' ≠ 设计文档第 4.5 的 'issuer_related',
#         参数不同 (default_visible True vs False; priority 85 vs 40),
#         且通过 IssuerHub 聚合节点而非节点对节点直连. 修改前先读 V2 计划.
RELATION_REGISTRY: dict[str, dict[str, Any]] = {
    'region_hierarchy': {
        'label': '地区层级',
        'directed': True,
        'default_visible': True,
        'priority': 90,
    },
    'policy_lifecycle': {
        'label': '政策承接',
        'directed': True,
        'default_visible': True,
        'priority': 100,
    },
    'time_sequence': {
        'label': '时间延续',
        'directed': True,
        'default_visible': True,
        'priority': 70,
    },
    'issuer_group': {
        'label': '发布机构',
        'directed': False,
        'default_visible': True,
        'priority': 85,
    },
}

_NATIONAL_REGIONS = {'全国', '中国'}

_PROVINCE_ALIASES: dict[str, str] = {
    '全国': '全国',
    '中国': '全国',
    '国家': '全国',
    '北京': '北京市',
    '北京市': '北京市',
    '天津': '天津市',
    '天津市': '天津市',
    '上海': '上海市',
    '上海市': '上海市',
    '重庆': '重庆市',
    '重庆市': '重庆市',
    '河北': '河北省',
    '河北省': '河北省',
    '山西': '山西省',
    '山西省': '山西省',
    '辽宁': '辽宁省',
    '辽宁省': '辽宁省',
    '吉林': '吉林省',
    '吉林省': '吉林省',
    '黑龙江': '黑龙江省',
    '黑龙江省': '黑龙江省',
    '江苏': '江苏省',
    '江苏省': '江苏省',
    '浙江': '浙江省',
    '浙江省': '浙江省',
    '安徽': '安徽省',
    '安徽省': '安徽省',
    '福建': '福建省',
    '福建省': '福建省',
    '江西': '江西省',
    '江西省': '江西省',
    '山东': '山东省',
    '山东省': '山东省',
    '河南': '河南省',
    '河南省': '河南省',
    '湖北': '湖北省',
    '湖北省': '湖北省',
    '湖南': '湖南省',
    '湖南省': '湖南省',
    '广东': '广东省',
    '广东省': '广东省',
    '海南': '海南省',
    '海南省': '海南省',
    '四川': '四川省',
    '四川省': '四川省',
    '贵州': '贵州省',
    '贵州省': '贵州省',
    '云南': '云南省',
    '云南省': '云南省',
    '陕西': '陕西省',
    '陕西省': '陕西省',
    '甘肃': '甘肃省',
    '甘肃省': '甘肃省',
    '青海': '青海省',
    '青海省': '青海省',
    '台湾': '台湾省',
    '台湾省': '台湾省',
    '内蒙古': '内蒙古自治区',
    '内蒙古自治区': '内蒙古自治区',
    '广西': '广西壮族自治区',
    '广西壮族自治区': '广西壮族自治区',
    '西藏': '西藏自治区',
    '西藏自治区': '西藏自治区',
    '宁夏': '宁夏回族自治区',
    '宁夏回族自治区': '宁夏回族自治区',
    '新疆': '新疆维吾尔自治区',
    '新疆维吾尔自治区': '新疆维吾尔自治区',
    '香港': '香港特别行政区',
    '香港特别行政区': '香港特别行政区',
    '澳门': '澳门特别行政区',
    '澳门特别行政区': '澳门特别行政区',
}

_PROVINCE_LEVEL_ORDER = tuple(dict.fromkeys(
    region for region in _PROVINCE_ALIASES.values()
    if region != '全国'
))
_PROVINCE_LEVEL_REGIONS = set(_PROVINCE_LEVEL_ORDER)

_CITY_PARENT: dict[str, str] = {
    '石家庄市': '河北省', '唐山市': '河北省', '秦皇岛市': '河北省', '邯郸市': '河北省', '邢台市': '河北省', '保定市': '河北省', '张家口市': '河北省', '承德市': '河北省', '沧州市': '河北省', '廊坊市': '河北省', '衡水市': '河北省',
    '太原市': '山西省', '大同市': '山西省', '阳泉市': '山西省', '长治市': '山西省', '晋城市': '山西省', '朔州市': '山西省', '晋中市': '山西省', '运城市': '山西省', '忻州市': '山西省', '临汾市': '山西省', '吕梁市': '山西省',
    '呼和浩特市': '内蒙古自治区', '包头市': '内蒙古自治区', '乌海市': '内蒙古自治区', '赤峰市': '内蒙古自治区', '通辽市': '内蒙古自治区', '鄂尔多斯市': '内蒙古自治区', '呼伦贝尔市': '内蒙古自治区', '巴彦淖尔市': '内蒙古自治区', '乌兰察布市': '内蒙古自治区', '兴安盟': '内蒙古自治区', '锡林郭勒盟': '内蒙古自治区', '阿拉善盟': '内蒙古自治区',
    '沈阳市': '辽宁省', '大连市': '辽宁省', '鞍山市': '辽宁省', '抚顺市': '辽宁省', '本溪市': '辽宁省', '丹东市': '辽宁省', '锦州市': '辽宁省', '营口市': '辽宁省', '阜新市': '辽宁省', '辽阳市': '辽宁省', '盘锦市': '辽宁省', '铁岭市': '辽宁省', '朝阳市': '辽宁省', '葫芦岛市': '辽宁省',
    '长春市': '吉林省', '吉林市': '吉林省', '四平市': '吉林省', '辽源市': '吉林省', '通化市': '吉林省', '白山市': '吉林省', '松原市': '吉林省', '白城市': '吉林省', '延边州': '吉林省',
    '哈尔滨市': '黑龙江省', '齐齐哈尔市': '黑龙江省', '鸡西市': '黑龙江省', '鹤岗市': '黑龙江省', '双鸭山市': '黑龙江省', '大庆市': '黑龙江省', '伊春市': '黑龙江省', '佳木斯市': '黑龙江省', '七台河市': '黑龙江省', '牡丹江市': '黑龙江省', '黑河市': '黑龙江省', '绥化市': '黑龙江省', '大兴安岭地区': '黑龙江省',
    '南京市': '江苏省', '无锡市': '江苏省', '徐州市': '江苏省', '常州市': '江苏省', '苏州市': '江苏省', '南通市': '江苏省', '连云港市': '江苏省', '淮安市': '江苏省', '盐城市': '江苏省', '扬州市': '江苏省', '镇江市': '江苏省', '泰州市': '江苏省', '宿迁市': '江苏省',
    '杭州市': '浙江省', '宁波市': '浙江省', '温州市': '浙江省', '嘉兴市': '浙江省', '湖州市': '浙江省', '绍兴市': '浙江省', '金华市': '浙江省', '衢州市': '浙江省', '舟山市': '浙江省', '台州市': '浙江省', '丽水市': '浙江省',
    '合肥市': '安徽省', '芜湖市': '安徽省', '蚌埠市': '安徽省', '淮南市': '安徽省', '马鞍山市': '安徽省', '淮北市': '安徽省', '铜陵市': '安徽省', '安庆市': '安徽省', '黄山市': '安徽省', '滁州市': '安徽省', '阜阳市': '安徽省', '宿州市': '安徽省', '六安市': '安徽省', '亳州市': '安徽省', '池州市': '安徽省', '宣城市': '安徽省',
    '福州市': '福建省', '厦门市': '福建省', '莆田市': '福建省', '三明市': '福建省', '泉州市': '福建省', '漳州市': '福建省', '南平市': '福建省', '龙岩市': '福建省', '宁德市': '福建省',
    '南昌市': '江西省', '景德镇市': '江西省', '萍乡市': '江西省', '九江市': '江西省', '新余市': '江西省', '鹰潭市': '江西省', '赣州市': '江西省', '吉安市': '江西省', '宜春市': '江西省', '抚州市': '江西省', '上饶市': '江西省',
    '济南市': '山东省', '青岛市': '山东省', '淄博市': '山东省', '枣庄市': '山东省', '东营市': '山东省', '烟台市': '山东省', '潍坊市': '山东省', '济宁市': '山东省', '泰安市': '山东省', '威海市': '山东省', '日照市': '山东省', '临沂市': '山东省', '德州市': '山东省', '聊城市': '山东省', '滨州市': '山东省', '菏泽市': '山东省',
    '郑州市': '河南省', '开封市': '河南省', '洛阳市': '河南省', '平顶山市': '河南省', '安阳市': '河南省', '鹤壁市': '河南省', '新乡市': '河南省', '焦作市': '河南省', '濮阳市': '河南省', '许昌市': '河南省', '漯河市': '河南省', '三门峡市': '河南省', '南阳市': '河南省', '商丘市': '河南省', '信阳市': '河南省', '周口市': '河南省', '驻马店市': '河南省', '济源市': '河南省',
    '武汉市': '湖北省', '黄石市': '湖北省', '十堰市': '湖北省', '宜昌市': '湖北省', '襄阳市': '湖北省', '鄂州市': '湖北省', '荆门市': '湖北省', '孝感市': '湖北省', '荆州市': '湖北省', '黄冈市': '湖北省', '咸宁市': '湖北省', '随州市': '湖北省', '恩施州': '湖北省', '仙桃市': '湖北省', '潜江市': '湖北省', '天门市': '湖北省', '神农架林区': '湖北省',
    '长沙市': '湖南省', '株洲市': '湖南省', '湘潭市': '湖南省', '衡阳市': '湖南省', '邵阳市': '湖南省', '岳阳市': '湖南省', '常德市': '湖南省', '张家界市': '湖南省', '益阳市': '湖南省', '郴州市': '湖南省', '永州市': '湖南省', '怀化市': '湖南省', '娄底市': '湖南省', '湘西州': '湖南省',
    '广州市': '广东省', '深圳市': '广东省', '珠海市': '广东省', '汕头市': '广东省', '佛山市': '广东省', '韶关市': '广东省', '湛江市': '广东省', '肇庆市': '广东省', '江门市': '广东省', '茂名市': '广东省', '惠州市': '广东省', '梅州市': '广东省', '汕尾市': '广东省', '河源市': '广东省', '阳江市': '广东省', '清远市': '广东省', '东莞市': '广东省', '中山市': '广东省', '潮州市': '广东省', '揭阳市': '广东省', '云浮市': '广东省',
    '南宁市': '广西壮族自治区', '柳州市': '广西壮族自治区', '桂林市': '广西壮族自治区', '梧州市': '广西壮族自治区', '北海市': '广西壮族自治区', '防城港市': '广西壮族自治区', '钦州市': '广西壮族自治区', '贵港市': '广西壮族自治区', '玉林市': '广西壮族自治区', '百色市': '广西壮族自治区', '贺州市': '广西壮族自治区', '河池市': '广西壮族自治区', '来宾市': '广西壮族自治区', '崇左市': '广西壮族自治区',
    '海口市': '海南省', '三亚市': '海南省', '三沙市': '海南省', '儋州市': '海南省',
    '成都市': '四川省', '自贡市': '四川省', '攀枝花市': '四川省', '泸州市': '四川省', '德阳市': '四川省', '绵阳市': '四川省', '广元市': '四川省', '遂宁市': '四川省', '内江市': '四川省', '乐山市': '四川省', '南充市': '四川省', '眉山市': '四川省', '宜宾市': '四川省', '广安市': '四川省', '达州市': '四川省', '雅安市': '四川省', '巴中市': '四川省', '资阳市': '四川省', '阿坝州': '四川省', '甘孜州': '四川省', '凉山州': '四川省',
    '贵阳市': '贵州省', '六盘水市': '贵州省', '遵义市': '贵州省', '安顺市': '贵州省', '毕节市': '贵州省', '铜仁市': '贵州省', '黔西南州': '贵州省', '黔东南州': '贵州省', '黔南州': '贵州省',
    '昆明市': '云南省', '曲靖市': '云南省', '玉溪市': '云南省', '保山市': '云南省', '昭通市': '云南省', '丽江市': '云南省', '普洱市': '云南省', '临沧市': '云南省', '楚雄州': '云南省', '红河州': '云南省', '文山州': '云南省', '西双版纳州': '云南省', '大理州': '云南省', '德宏州': '云南省', '怒江州': '云南省', '迪庆州': '云南省',
    '拉萨市': '西藏自治区', '日喀则市': '西藏自治区', '昌都市': '西藏自治区', '林芝市': '西藏自治区', '山南市': '西藏自治区', '那曲市': '西藏自治区', '阿里地区': '西藏自治区',
    '西安市': '陕西省', '铜川市': '陕西省', '宝鸡市': '陕西省', '咸阳市': '陕西省', '渭南市': '陕西省', '延安市': '陕西省', '汉中市': '陕西省', '榆林市': '陕西省', '安康市': '陕西省', '商洛市': '陕西省',
    '兰州市': '甘肃省', '嘉峪关市': '甘肃省', '金昌市': '甘肃省', '白银市': '甘肃省', '天水市': '甘肃省', '武威市': '甘肃省', '张掖市': '甘肃省', '平凉市': '甘肃省', '酒泉市': '甘肃省', '庆阳市': '甘肃省', '定西市': '甘肃省', '陇南市': '甘肃省', '临夏州': '甘肃省', '甘南州': '甘肃省',
    '西宁市': '青海省', '海东市': '青海省', '海北州': '青海省', '黄南州': '青海省', '海南州': '青海省', '果洛州': '青海省', '玉树州': '青海省', '海西州': '青海省',
    '银川市': '宁夏回族自治区', '石嘴山市': '宁夏回族自治区', '吴忠市': '宁夏回族自治区', '固原市': '宁夏回族自治区', '中卫市': '宁夏回族自治区',
    '乌鲁木齐市': '新疆维吾尔自治区', '克拉玛依市': '新疆维吾尔自治区', '吐鲁番市': '新疆维吾尔自治区', '哈密市': '新疆维吾尔自治区', '昌吉州': '新疆维吾尔自治区', '博尔塔拉州': '新疆维吾尔自治区', '巴音郭楞州': '新疆维吾尔自治区', '阿克苏地区': '新疆维吾尔自治区', '克孜勒苏州': '新疆维吾尔自治区', '喀什地区': '新疆维吾尔自治区', '和田地区': '新疆维吾尔自治区', '伊犁州': '新疆维吾尔自治区', '塔城地区': '新疆维吾尔自治区', '阿勒泰地区': '新疆维吾尔自治区', '石河子市': '新疆维吾尔自治区', '阿拉尔市': '新疆维吾尔自治区', '图木舒克市': '新疆维吾尔自治区', '五家渠市': '新疆维吾尔自治区',
    '台北市': '台湾省', '新北市': '台湾省', '桃园市': '台湾省', '台中市': '台湾省', '台南市': '台湾省', '高雄市': '台湾省',
}

_PSEUDO_REGION_NAMES = {
    '市辖区',
    '县',
    '省直辖县级行政区划',
    '自治区直辖县级行政区划',
    '直辖县级行政区划',
}

_REGION_SUFFIXES = (
    '特别行政区', '自治区', '自治州', '自治县', '自治旗', '地区', '林区',
    '省', '市', '州', '区', '县', '盟', '旗',
)


def _build_cpca_region_maps() -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    """Load nationwide province/city/county hierarchy from cpca when available."""
    city_parent: dict[str, str] = {}
    district_parent: dict[str, str] = {}
    district_aliases: dict[str, str] = {}
    display_names: dict[str, str] = {}
    if _cpca is None or not hasattr(_cpca, 'ad_2_addr_dict'):
        return city_parent, district_parent, district_aliases, display_names

    records = list(getattr(_cpca, 'ad_2_addr_dict', {}).values())
    if not records:
        return city_parent, district_parent, district_aliases, display_names

    province_rank = getattr(records[0], 'RANK_PROVINCE', 0)
    city_rank = getattr(records[0], 'RANK_CITY', 1)
    county_rank = getattr(records[0], 'RANK_COUNTY', 2)
    province_by_code: dict[str, str] = {}
    city_by_code: dict[str, str] = {}
    county_records: list[tuple[str, str, str]] = []

    for record in records:
        name = str(getattr(record, 'name', '') or '').strip()
        adcode = str(getattr(record, 'adcode', '') or '').strip()
        if not name or len(adcode) < 6:
            continue
        if getattr(record, 'rank', None) == province_rank:
            province_by_code[adcode] = _PROVINCE_ALIASES.get(name, name)
        elif getattr(record, 'rank', None) == city_rank:
            city_by_code[adcode] = name

    for record in records:
        name = str(getattr(record, 'name', '') or '').strip()
        adcode = str(getattr(record, 'adcode', '') or '').strip()
        if not name or len(adcode) < 6:
            continue
        province = province_by_code.get(f'{adcode[:2]}0000', '')
        if not province:
            continue
        rank = getattr(record, 'rank', None)
        if rank == city_rank and name not in _PSEUDO_REGION_NAMES:
            city_parent.setdefault(name, province)
            continue
        if rank != county_rank or name in _PSEUDO_REGION_NAMES:
            continue
        city = city_by_code.get(f'{adcode[:4]}00', '')
        parent = city if city and city not in _PSEUDO_REGION_NAMES else province
        if parent != province:
            city_parent.setdefault(parent, province)
        county_records.append((province, parent, name))

    name_counts: dict[str, int] = {}
    for _, _, name in county_records:
        name_counts[name] = name_counts.get(name, 0) + 1

    for province, parent, name in county_records:
        canonical = name if name_counts.get(name, 0) == 1 else f'{parent}{name}'
        district_parent[canonical] = parent
        display_names[canonical] = name
        district_aliases.setdefault(canonical, canonical)
        if name_counts.get(name, 0) == 1:
            district_aliases.setdefault(name, canonical)
        if parent == province:
            district_aliases.setdefault(f'{province}{name}', canonical)
        else:
            district_aliases.setdefault(f'{parent}{name}', canonical)
            district_aliases.setdefault(f'{province}{parent}{name}', canonical)

    return city_parent, district_parent, district_aliases, display_names


_CPCA_CITY_PARENT, _DISTRICT_PARENT, _DISTRICT_ALIASES, _REGION_DISPLAY_NAMES = _build_cpca_region_maps()
_CITY_PARENT.update({city: parent for city, parent in _CPCA_CITY_PARENT.items() if city not in _CITY_PARENT})

_CITY_ALIASES: dict[str, str] = {}
for _city in _CITY_PARENT:
    _CITY_ALIASES[_city] = _city
    for _suffix in ('自治州', '地区', '林区', '市', '州', '盟'):
        if _city.endswith(_suffix):
            _CITY_ALIASES[_city[:-len(_suffix)]] = _city
            break

_REGION_ALIASES: dict[str, str] = {**_PROVINCE_ALIASES, **_CITY_ALIASES, **_DISTRICT_ALIASES}
_REGION_ALIAS_HINTS = tuple(
    alias for alias, canonical in _REGION_ALIASES.items()
    if alias != canonical and alias not in ('中国', '国家')
)
REGION_HINTS: tuple[str, ...] = tuple(dict.fromkeys([
    '全国',
    *_PROVINCE_LEVEL_ORDER,
    *_CITY_PARENT.keys(),
    *_DISTRICT_PARENT.keys(),
    *_REGION_ALIAS_HINTS,
]))
_REGION_SEARCH_HINTS: tuple[str, ...] = tuple(sorted(REGION_HINTS, key=len, reverse=True))
_REGION_ALIAS_BLOCK_FOLLOWERS = set('省市区县旗州盟')

_DEPARTMENT_PATTERN = re.compile(
    r'((?:[\u4e00-\u9fff]{2,40})(?:人民政府办公厅|人民政府办公室|人民政府|'
    r'工业和信息化厅|工业和信息化局|工信厅|工信局|财政厅|财政局|'
    r'发展和改革委员会|发展改革委|科学技术厅|科技厅|科技局|'
    r'委员会|办公室|管理局|厅|局|委))'
)

_POLICY_TYPE_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ('行动计划', 'planning', ('行动计划', '三年行动计划', '专项行动', '规划')),
    ('实施方案', 'implementation', ('实施方案', '工作方案', '贯彻落实', '落实方案')),
    ('申报通知', 'application', ('申报', '组织开展', '项目征集', '申报指南')),
    ('名单公示', 'selection', ('名单', '公示', '入选', '认定结果', '拟认定')),
    ('资金补贴', 'funding', ('补贴', '奖补', '资金', '扶持', '奖励')),
    ('政策解读', 'interpretation', ('解读', '新闻发布会', '答记者问', '发布会')),
)

_STAGE_ORDER: dict[str, int] = {
    'planning': 10,
    'implementation': 20,
    'application': 30,
    'selection': 40,
    'funding': 50,
    'execution': 60,
    'evaluation': 70,
    'interpretation': 80,
}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _short_hash(*parts: Any) -> str:
    data = '||'.join(str(part or '') for part in parts)
    return hashlib.sha1(data.encode('utf-8')).hexdigest()[:12]


def _normalize_region(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    text = _REGION_ALIASES.get(text, text)
    if text in _NATIONAL_REGIONS or text == '全国':
        return '全国'
    if text in _DISTRICT_PARENT or text in _CITY_PARENT or text in _PROVINCE_LEVEL_REGIONS:
        return text
    if text.endswith(_REGION_SUFFIXES):
        return text
    return _REGION_ALIASES.get(text.rstrip('省市州区县盟旗'), text)


def _region_label(region: str) -> str:
    return _REGION_DISPLAY_NAMES.get(region, region)


def _region_parent(region: str) -> str:
    normalized = _normalize_region(region)
    if normalized in _DISTRICT_PARENT:
        return _DISTRICT_PARENT[normalized]
    if normalized in _CITY_PARENT:
        return _CITY_PARENT[normalized]
    if normalized in _PROVINCE_LEVEL_REGIONS:
        return '全国'
    return ''


def _region_path(parent: str, child: str) -> str:
    parent = _normalize_region(parent)
    current = _normalize_region(child)
    chain = [current] if current else []
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        if current == parent:
            return ' -> '.join(_region_label(item) for item in reversed(chain))
        current = _region_parent(current)
        if current:
            chain.append(current)
    return ''


def _prune_ancestor_regions(regions: list[str]) -> list[str]:
    normalized = list(dict.fromkeys(_normalize_region(region) for region in regions if _normalize_region(region)))
    normalized = [
        region for region in normalized
        if not (
            region not in _DISTRICT_PARENT
            and region not in _CITY_PARENT
            and region not in _PROVINCE_LEVEL_REGIONS
            and region != '全国'
            and any(other != region and other in _DISTRICT_PARENT and _region_label(other) == region for other in normalized)
        )
    ]
    pruned: list[str] = []
    for region in normalized:
        if any(
            other != region and _region_path(region, other) and ' -> ' in _region_path(region, other)
            for other in normalized
        ):
            continue
        pruned.append(region)
    return pruned


def extract_region_mentions(text: str, limit: int = 8) -> list[tuple[str, str]]:
    """Extract canonical nationwide region mentions with most-specific matches kept."""
    haystack = str(text or '')
    if not haystack:
        return []
    found: dict[str, str] = {}
    for hint in _REGION_SEARCH_HINTS:
        if not hint:
            continue
        region = _normalize_region(hint)
        if not _region_hint_occurs(haystack, hint, region):
            continue
        if not region or region in found:
            continue
        found[region] = _find_region_line(haystack, hint)
    pruned = _prune_ancestor_regions(list(found))
    district_labels = {_region_label(region) for region in pruned if region in _DISTRICT_PARENT}
    pruned = [
        region for region in pruned
        if region in _DISTRICT_PARENT or _region_label(region) not in district_labels
    ]
    return [(region, found[region]) for region in pruned[:limit]]


def _region_hint_occurs(text: str, hint: str, region: str) -> bool:
    if hint == region or hint.endswith(_REGION_SUFFIXES):
        return hint in text
    start = 0
    while True:
        index = text.find(hint, start)
        if index < 0:
            return False
        follower_index = index + len(hint)
        follower = text[follower_index:follower_index + 1]
        if follower not in _REGION_ALIAS_BLOCK_FOLLOWERS:
            return True
        start = index + 1


def _find_region_line(text: str, needle: str) -> str:
    for line in text.splitlines():
        if needle in line:
            return line.strip()[:500]
    return needle


def _admin_level(regions: list[str]) -> str:
    normalized = [_normalize_region(region) for region in regions]
    if any(region == '全国' for region in normalized) and len(normalized) == 1:
        return 'national'
    if any(region in _DISTRICT_PARENT or region.endswith(('区', '县', '旗')) for region in normalized):
        return 'district'
    if any(region in _PROVINCE_LEVEL_REGIONS for region in normalized):
        return 'province'
    if any(region in _CITY_PARENT or region.endswith(('市', '州', '盟', '地区', '林区')) for region in normalized):
        return 'city'
    if any(region == '全国' for region in normalized):
        return 'national'
    return 'unknown'


def _infer_policy_type(title: str, content_hint: str = '') -> tuple[str, str]:
    haystack = f'{title}\n{content_hint}'
    for policy_type, stage, keywords in _POLICY_TYPE_RULES:
        if any(keyword in haystack for keyword in keywords):
            return policy_type, stage
    return '其他政策', 'unknown'


def _extract_year(value: Any) -> int | None:
    match = re.search(r'(?:19|20)\d{2}', str(value or ''))
    return int(match.group(0)) if match else None


def _topic_overlap(a: list[str], b: list[str]) -> list[str]:
    left = {str(x).strip() for x in a if str(x).strip()}
    right = {str(x).strip() for x in b if str(x).strip()}
    return sorted(left & right)


def _same_region_or_parent(a_regions: list[str], b_regions: list[str]) -> tuple[bool, str]:
    if set(a_regions) & set(b_regions):
        return True, '同属' + '、'.join(sorted(set(a_regions) & set(b_regions))[:2])
    for left in a_regions:
        for right in b_regions:
            left_to_right = _region_path(left, right)
            if left_to_right:
                return True, left_to_right
            right_to_left = _region_path(right, left)
            if right_to_left:
                return True, right_to_left
    return False, ''


def _normalize_issuer(value: Any) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    text = re.sub(r'^[【\[\(（]\s*|\s*[】\]\)）]$', '', text)
    text = re.sub(r'^(?:发布单位|发布部门|发文单位|主办单位|来源)[：:\s]*', '', text)
    text = re.sub(r'\s+', '', text)
    if re.match(r'^[一二三四五六七八九十\d]+部门联合(?:印发|发布)', text):
        return '多部门联合发布'
    replacements = {
        '工信部': '工业和信息化部',
        '工信厅': '工业和信息化厅',
        '工信局': '工业和信息化局',
        '发改委': '发展改革委',
        '科技厅': '科学技术厅',
    }
    for short, full in replacements.items():
        text = text.replace(short, full)
    text = re.split(r'[;；\n\r]', text, maxsplit=1)[0]
    text = re.sub(r'(?:联合)?(?:印发|发布|通知|公告).+$', '', text)
    return text.strip('：:，,。；;、 ')[:120]


def _extract_issuer_from_title(title: str) -> str:
    text = str(title or '').strip()
    if not text:
        return ''
    bracket = re.match(r'^【([^】]{2,60})】', text)
    if bracket:
        issuer = _normalize_issuer(bracket.group(1))
        if issuer:
            return issuer
    explicit = re.search(r'(?:发布单位|发布部门|发文单位)[：:\s]*([^\n]{2,80})', text)
    if explicit:
        issuer = _normalize_issuer(explicit.group(1))
        if issuer:
            return issuer
    match = _DEPARTMENT_PATTERN.search(text)
    if match:
        issuer = _normalize_issuer(match.group(1))
        if issuer:
            return issuer
    if re.search(r'[一二三四五六七八九十\d]+部门联合(?:印发|发布)', text):
        return '多部门联合发布'
    return ''


def _doc_issuer_by_node(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, str]:
    policy_node_ids = {str(node.get('id') or '') for node in nodes if node.get('type') == 'PolicyDocument'}
    departments = {
        str(node.get('id') or ''): _normalize_issuer(node.get('label'))
        for node in nodes
        if node.get('type') == 'Department'
    }
    issuers: dict[str, str] = {}
    for edge in edges:
        if edge.get('type') != 'ISSUED_BY':
            continue
        source = str(edge.get('source') or '')
        target = str(edge.get('target') or '')
        if source in policy_node_ids and target in departments and departments[target]:
            issuers[source] = departments[target]
        elif target in policy_node_ids and source in departments and departments[source]:
            issuers[target] = departments[source]
    return issuers


def _doc_node_id_by_document(nodes: list[dict[str, Any]]) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for node in nodes:
        if node.get('type') != 'PolicyDocument':
            continue
        document_id = str(node.get('document_id') or '').strip()
        node_id = str(node.get('id') or '').strip()
        if document_id and node_id:
            lookup[document_id] = node_id
    return lookup


def _normalize_document(doc: dict[str, Any], node: dict[str, Any] | None, issuer_hint: str = '') -> dict[str, Any]:
    node = node or {}
    title = str(doc.get('title') or node.get('label') or doc.get('id') or '').strip()
    regions = list(dict.fromkeys(
        region for region in (_normalize_region(x) for x in _as_list(doc.get('regions')))
        if region
    ))
    if not regions:
        region = _normalize_region(doc.get('region') or node.get('region'))
        regions = [region] if region else []
    title_regions = [region for region, _ in extract_region_mentions(title, limit=5)]
    if title_regions:
        regions.extend(title_regions)
    regions = _prune_ancestor_regions(regions)
    topics = [str(x).strip() for x in _as_list(doc.get('topics')) if str(x).strip()]
    policy_type, stage = _infer_policy_type(title, str(doc.get('summary') or ''))
    published = doc.get('published_at') or node.get('published_at') or doc.get('collected_at') or ''
    issuer = _normalize_issuer(doc.get('issuer') or doc.get('department') or issuer_hint)
    if not issuer:
        issuer = _extract_issuer_from_title(title)
    return {
        **doc,
        'id': str(doc.get('id') or node.get('document_id') or '').strip(),
        'node_id': str(node.get('id') or '').strip(),
        'title': title,
        'issuer': issuer,
        'regions': regions,
        'region_labels': [_region_label(region) for region in regions],
        'topics': topics,
        'policy_type': str(doc.get('policy_type') or policy_type),
        'policy_stage': str(doc.get('policy_stage') or stage),
        'published_at': str(published or ''),
        'year': _extract_year(published) or _extract_year(title),
        'admin_level': str(doc.get('admin_level') or _admin_level(regions)),
    }


def _make_relation_edge(
    source: dict[str, Any],
    target: dict[str, Any],
    relation_type: str,
    weight: float,
    reasons: list[str],
    evidence: list[dict[str, str]],
) -> dict[str, Any]:
    source_id = source['node_id']
    target_id = target['node_id']
    edge_id = f'policy_relation:{relation_type}:{_short_hash(source_id, target_id, relation_type)}'
    registry = RELATION_REGISTRY[relation_type]
    confidence = round(max(0.0, min(1.0, weight)), 2)
    return {
        'id': edge_id,
        'source': source_id,
        'target': target_id,
        'type': relation_type,
        'status': 'auto_generated',
        'confidence': confidence,
        'weight': confidence,
        'evidence_ids': [],
        'reasons': reasons,
        'evidence': evidence,
        'attrs': {
            'relation_engine': True,
            'label': registry['label'],
            'directed': registry['directed'],
            'priority': registry['priority'],
            'algorithm_version': ALGORITHM_VERSION,
            'reasons': reasons,
            'evidence': evidence,
        },
    }


def _make_issuer_hub_node(issuer: str, document_count: int) -> dict[str, Any]:
    node_id = f'IssuerHub:{_short_hash(issuer)}'
    return {
        'id': node_id,
        'type': 'IssuerHub',
        'label': issuer,
        'issuer': issuer,
        'document_count': document_count,
        'attrs': {
            'relation_engine': True,
            'hub_type': 'issuer',
            'algorithm_version': ALGORITHM_VERSION,
        },
    }


def _make_issuer_group_edge(hub_node: dict[str, Any], target: dict[str, Any], document_count: int) -> dict[str, Any]:
    source_id = hub_node['id']
    target_id = target['node_id']
    relation_type = 'issuer_group'
    edge_id = f'policy_relation:{relation_type}:{_short_hash(source_id, target_id, relation_type)}'
    registry = RELATION_REGISTRY[relation_type]
    confidence = round(min(0.96, 0.76 + min(0.16, document_count * 0.02)), 2)
    issuer = str(hub_node.get('issuer') or hub_node.get('label') or '')
    reasons = [
        f'同一发布机构：{issuer}',
        f'机构关联政策：{document_count} 篇',
    ]
    evidence = [
        {'field': 'issuer', 'text': issuer},
        {'field': 'target_title', 'text': target['title'][:160]},
    ]
    return {
        'id': edge_id,
        'source': source_id,
        'target': target_id,
        'type': relation_type,
        'status': 'auto_generated',
        'confidence': confidence,
        'weight': confidence,
        'evidence_ids': [],
        'reasons': reasons,
        'evidence': evidence,
        'attrs': {
            'relation_engine': True,
            'label': registry['label'],
            'directed': registry['directed'],
            'priority': registry['priority'],
            'algorithm_version': ALGORITHM_VERSION,
            'hub_edge': True,
            'reasons': reasons,
            'evidence': evidence,
        },
    }


def _score_policy_lifecycle(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any] | None:
    a_order = _STAGE_ORDER.get(a['policy_stage'], 0)
    b_order = _STAGE_ORDER.get(b['policy_stage'], 0)
    if not a_order or not b_order or a_order == b_order:
        return None
    source, target = (a, b) if a_order < b_order else (b, a)
    overlap = _topic_overlap(source['topics'], target['topics'])
    same_region, region_reason = _same_region_or_parent(source['regions'], target['regions'])
    if not overlap and not same_region:
        return None
    weight = 0.62 + (0.12 if same_region else 0) + (0.1 if overlap else 0)
    if source.get('year') and target.get('year') and source['year'] <= target['year']:
        weight += 0.06
    reasons = [
        f"政策阶段：{source['policy_type']} -> {target['policy_type']}",
    ]
    if region_reason:
        reasons.append(region_reason)
    if overlap:
        reasons.append('共同主题：' + '、'.join(overlap[:4]))
    if source.get('year') and target.get('year'):
        reasons.append(f"时间关系：{source['year']} -> {target['year']}")
    return {
        'source': source,
        'target': target,
        'type': 'policy_lifecycle',
        'weight': weight,
        'reasons': reasons,
        'evidence': [
            {'field': 'source_title', 'text': source['title'][:160]},
            {'field': 'target_title', 'text': target['title'][:160]},
        ],
    }


def _score_region_hierarchy(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any] | None:
    source = target = None
    relation_text = ''
    for left in a['regions']:
        for right in b['regions']:
            left_to_right = _region_path(left, right)
            if left_to_right and ' -> ' in left_to_right:
                source, target = a, b
                relation_text = left_to_right
                break
            right_to_left = _region_path(right, left)
            if right_to_left and ' -> ' in right_to_left:
                source, target = b, a
                relation_text = right_to_left
                break
        if source is not None:
            break
    if source is None or target is None:
        return None
    overlap = _topic_overlap(source['topics'], target['topics'])
    same_stage = source.get('policy_stage') == target.get('policy_stage') and source.get('policy_stage') != 'unknown'
    if not overlap and not same_stage:
        return None
    weight = 0.74 + min(0.12, len(overlap) * 0.04) + (0.04 if same_stage else 0)
    reasons = [f'地区层级：{relation_text}']
    if overlap:
        reasons.append('共同主题：' + '、'.join(overlap[:4]))
    if same_stage:
        reasons.append(f"同类政策：{source['policy_type']}")
    evidence = [{'field': 'region', 'text': relation_text}]
    if overlap:
        evidence.append({'field': 'topics', 'text': '、'.join(overlap[:4])})
    return {
        'source': source,
        'target': target,
        'type': 'region_hierarchy',
        'weight': weight,
        'reasons': reasons,
        'evidence': evidence,
    }


def _score_time_sequence(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any] | None:
    if not a.get('year') or not b.get('year') or a['year'] == b['year']:
        return None
    overlap = _topic_overlap(a['topics'], b['topics'])
    same_region, region_reason = _same_region_or_parent(a['regions'], b['regions'])
    if not overlap or not same_region:
        return None
    source, target = (a, b) if a['year'] < b['year'] else (b, a)
    year_gap = abs(int(a['year']) - int(b['year']))
    weight = max(0.55, 0.72 - year_gap * 0.04) + min(0.08, len(overlap) * 0.02)
    return {
        'source': source,
        'target': target,
        'type': 'time_sequence',
        'weight': weight,
        'reasons': [
            f"时间延续：{source['year']} -> {target['year']}",
            region_reason,
            '共同主题：' + '、'.join(overlap[:4]),
        ],
        'evidence': [
            {'field': 'published_at', 'text': f"{source.get('published_at') or source['year']} -> {target.get('published_at') or target['year']}"},
            {'field': 'topics', 'text': '、'.join(overlap[:4])},
        ],
    }


def _candidate_relation(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any] | None:
    candidates = [
        item for item in (
            _score_policy_lifecycle(a, b),
            _score_region_hierarchy(a, b),
            _score_time_sequence(a, b),
        )
        if item is not None and item['weight'] >= 0.3
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: (RELATION_REGISTRY[item['type']]['priority'], item['weight']),
    )


def enrich_policy_graph_relations(graph: dict[str, Any]) -> dict[str, Any]:
    """Add first-version document-to-document policy relation edges.

    Existing extraction edges connect a document to topics, regions, evidence,
    etc. The policy graph page intentionally renders information-source nodes,
    so it needs explicit PolicyDocument -> PolicyDocument edges. This function
    keeps the legacy graph shape and appends explainable relation-engine edges.
    """
    nodes = [dict(node) for node in _as_list(graph.get('nodes')) if isinstance(node, dict)]
    edges = [dict(edge) for edge in _as_list(graph.get('edges')) if isinstance(edge, dict)]
    evidence = [dict(item) for item in _as_list(graph.get('evidence')) if isinstance(item, dict)]
    node_by_id = {str(node.get('id') or ''): node for node in nodes}
    node_id_by_document = _doc_node_id_by_document(nodes)
    issuer_by_node = _doc_issuer_by_node(nodes, edges)

    documents: list[dict[str, Any]] = []
    for doc in _as_list(graph.get('documents')):
        if not isinstance(doc, dict):
            continue
        document_id = str(doc.get('id') or '').strip()
        node = node_by_id.get(node_id_by_document.get(document_id, ''))
        issuer_hint = issuer_by_node.get(str((node or {}).get('id') or ''), '')
        normalized = _normalize_document(doc, node, issuer_hint)
        if normalized['id'] and normalized['node_id']:
            documents.append(normalized)

    relation_edges: list[dict[str, Any]] = []
    for index, left in enumerate(documents):
        for right in documents[index + 1:]:
            candidate = _candidate_relation(left, right)
            if not candidate:
                continue
            relation_edges.append(_make_relation_edge(
                candidate['source'],
                candidate['target'],
                candidate['type'],
                candidate['weight'],
                [reason for reason in candidate['reasons'] if reason],
                candidate['evidence'],
            ))

    issuer_groups: dict[str, list[dict[str, Any]]] = {}
    for doc in documents:
        issuer = str(doc.get('issuer') or '').strip()
        if issuer:
            issuer_groups.setdefault(issuer, []).append(doc)

    issuer_hub_nodes: list[dict[str, Any]] = []
    issuer_edges: list[dict[str, Any]] = []
    for issuer in sorted(issuer_groups):
        issuer_docs = issuer_groups[issuer]
        if len(issuer_docs) < 2:
            continue
        hub_node = _make_issuer_hub_node(issuer, len(issuer_docs))
        issuer_hub_nodes.append(hub_node)
        for doc in issuer_docs:
            issuer_edges.append(_make_issuer_group_edge(hub_node, doc, len(issuer_docs)))

    generated_edges = relation_edges + issuer_edges
    relation_ids = {edge['id'] for edge in generated_edges}
    non_generated_edges = [
        edge for edge in edges
        if str(edge.get('id') or '') not in relation_ids
        and not _as_dict(edge.get('attrs')).get('relation_engine')
    ]
    merged_edges = non_generated_edges + generated_edges
    document_lookup = {doc['id']: doc for doc in documents}
    enriched_nodes = []
    for node in nodes:
        if node.get('type') == 'PolicyDocument' and node.get('document_id') in document_lookup:
            doc = document_lookup[str(node.get('document_id'))]
            enriched_nodes.append({
                **node,
                'regions': doc['regions'],
                'region_labels': doc['region_labels'],
                'topics': doc['topics'],
                'policy_type': doc['policy_type'],
                'policy_stage': doc['policy_stage'],
                'admin_level': doc['admin_level'],
                'published_at': doc['published_at'],
                'issuer': doc['issuer'],
            })
        else:
            enriched_nodes.append(node)
    existing_node_ids = {str(node.get('id') or '') for node in enriched_nodes}
    enriched_nodes.extend(node for node in issuer_hub_nodes if node['id'] not in existing_node_ids)

    relation_stats = {key: 0 for key in RELATION_REGISTRY}
    for edge in generated_edges:
        relation_stats[edge['type']] = relation_stats.get(edge['type'], 0) + 1

    return {
        **graph,
        'nodes': enriched_nodes,
        'edges': merged_edges,
        'evidence': evidence,
        'documents': [
            {k: v for k, v in doc.items() if k != 'node_id'}
            for doc in documents
        ],
        'relation_registry': RELATION_REGISTRY,
        'relation_stats': relation_stats,
        'relation_algorithm_version': ALGORITHM_VERSION,
        'region_hints': REGION_HINTS,
    }
