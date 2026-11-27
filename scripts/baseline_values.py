"""Comparable baseline categories; raw API evidence is never edited."""
from __future__ import annotations

import re
from datetime import date, datetime

from common import MISSING_TEXT

# Only fold full-width ASCII and whitespace, never product-name case or
# arbitrary Unicode symbols (two model codes may legitimately differ).
_WIDTH = {n: n - 0xFEE0 for n in range(0xFF01, 0xFF5F)}
_WIDTH.update({ord('\u3000'): ' ', ord('\u200b'): None, ord('\ufeff'): None})
_MUNICIPALITIES = {k: k + '市' for k in ('北京', '上海', '天津', '重庆')}
_PROVINCES = {k: k + '省' for k in (
    '河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 '
    '广东 海南 四川 贵州 云南 陕西 甘肃 青海 台湾').split()}
_PROVINCES.update(_MUNICIPALITIES)
_PROVINCES.update(dict(广西='广西壮族自治区', 内蒙古='内蒙古自治区', 宁夏='宁夏回族自治区', 新疆='新疆维吾尔自治区',
                       西藏='西藏自治区', 香港='香港特别行政区', 澳门='澳门特别行政区'))
_NOT_A_PLACE = {'市辖区', '县', '辖区', '全市', '城区(未细分)', '其他地区', '其他区县',
                '省直辖县级行政区划', '自治区直辖县级行政区划'}
_CITY_ENDINGS = ('自治州', '地区', '市', '盟')
_TIERS = {k: z + '型企业' for z in '大中小微' for k in (z, z + '型', z + '型企业')}
_ACTIVE = {'营业', '在业', '开业', '存续', '在营', '在册', '存续(在营、开业、在册)',
           '在营(开业)', '在营(存续)'}
_DIGITS = r'(?:[0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,12})'
_INTERVAL = re.compile(
    rf'({_DIGITS})\s*(?:人\s*)?[-–—~～至到]\s*({_DIGITS})\s*人')
_SINGLE_BOUND = re.compile(
    rf'(不足|少于|超过|多于|不超过|不少于)?\s*({_DIGITS})\s*人\s*(及以上|及以下|以上|以下)?')
_DATE = re.compile(r'(\d{4})(?:[-/.年](\d{1,2})(?:[-/.月](\d{1,2})日?)?月?|年)?')


def _label(raw):
    if not isinstance(raw, str):
        return ''
    value = ' '.join(raw.translate(_WIDTH).split())
    if (value.casefold() in MISSING_TEXT or value in {'不适用', '不适用(N/A)', '[]', '{}'}
            or (value.startswith(('{', '[')) and '"' in value)):
        return ''
    return value


def headcount_band(raw):
    """Format source endpoints without inferring a tier or midpoint."""
    text = _label(raw)
    pair = _INTERVAL.fullmatch(text)
    if pair:
        low, high = (int(s.replace(',', '')) for s in pair.groups())
        return f'{low:,}–{high:,}人' if low <= high else ''
    bound = _SINGLE_BOUND.fullmatch(text)
    if bound:
        prefix, n, suffix = bound.groups()
        if not (prefix and suffix):
            return f'{prefix or ""}{int(n.replace(",", "")):,}人{suffix or ""}'
    return ''


def _legal_form(registered_type):
    if not registered_type:
        return ''
    head = re.sub(r'（[^（）]*）', '', registered_type)
    if head.endswith(('分公司', '分支机构', '分店', '分所')):
        return '分支机构'
    for category in ('股份有限公司', '有限责任公司', '合伙企业', '个人独资企业',
                     '个体工商户', '农民专业合作社'):
        if category in head:
            return category
    return '其他已披露类型'


def basic_value(field, raw):
    text = _label(raw)
    if not text:
        return ''
    if field == 'size':
        return _TIERS.get(text, '')
    if field == 'headcount_band':
        return headcount_band(text)
    if field == 'province':
        return ('' if text in _NOT_A_PLACE or text.isdecimal()
                else _PROVINCES.get(text, text))
    if field in ('city', 'district'):
        if text in _NOT_A_PLACE or text.isdecimal():
            return ''
        return _MUNICIPALITIES.get(text, text) if field == 'city' else text
    if field == 'oper_status':
        parts = [p.strip().replace(',', '、') for p in re.split(r'[>›→]', text)]
        if all(p.replace(' ', '') in _ACTIVE for p in parts):
            return '在营（存续）'
        # Do not turn “吊销，未注销” into 注销, or classify a mixed path by its parent.
        return ' › '.join(parts).replace('(', '（').replace(')', '）')
    if field == 'enterprise_type' or field.startswith('industry'):
        text = re.sub(r'\s*[,、]\s*', '、', text)
        return re.sub(r'\s*([()])\s*',
                      lambda m: '（' if m[1] == '(' else '）', text)
    if field == 'found_time':
        if re.match(r'^\d{4}-\d\d-\d\d[T ]', text):
            try:
                return datetime.fromisoformat(
                    text.replace('Z', '+00:00')).date().isoformat()
            except ValueError:
                return ''
        match = _DATE.fullmatch(text)
        if not match:
            return ''
        y, m, d = match.groups()
        try:
            value = date(int(y), int(m or 1), int(d or 1))
        except ValueError:
            return ''
        return value.isoformat()[:10 if d else 7 if m else 4]
    return text


def normalize_base_profiles(profiles):
    """Normalize derived profiles, keeping changed source spellings.

    `profiles` is the re-iterable collection belonging to this one snapshot.
    A city shorthand is expanded only with an unambiguous full city in its own
    province in that snapshot. Never append 市 to a guessed city or district.
    """
    local_cities = {}
    for p in profiles:
        prov = basic_value('province', p.get('province'))
        city = basic_value('city', p.get('city'))
        if prov and city:
            for suffix in _CITY_ENDINGS:
                if city.endswith(suffix) and len(city) > len(suffix):
                    key = (prov, city[:-len(suffix)])
                    local_cities.setdefault(key, set()).add(city)
                    break
    for p in profiles:
        def put(key, value):
            old = p.get(key)
            if old != value and old not in ('', None):
                p.setdefault('source_values', {}).setdefault(key, old)
            p[key] = value
        put('headcount_band', headcount_band(p.get('headcount_band'))
            or headcount_band(p.get('size')))
        for key in ('size', 'industry', 'industry_l1', 'industry_l2',
                    'industry_l3', 'industry_l4', 'enterprise_type',
                    'oper_status', 'province', 'city', 'district', 'found_time'):
            normalized = basic_value(key, p.get(key))
            if key == 'city' and not normalized.endswith(_CITY_ENDINGS):
                options = local_cities.get((p['province'], normalized))
                if options and len(options) == 1:
                    normalized = next(iter(options))
            put(key, normalized)
        p['legal_form'] = _legal_form(p['enterprise_type'])
        labels = (basic_value('keywords', term) for term in p.get('keywords') or ())
        put('keywords', list(dict.fromkeys(filter(None, labels))))
