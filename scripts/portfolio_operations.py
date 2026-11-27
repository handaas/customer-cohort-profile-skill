"""Chapter 5: operating modes from observed evidence, plus the history guard.

Every panel is built from field-level evidence through PortfolioFacts. Products
that were not part of this snapshot produce no panel rather than an empty
placeholder; coverage limits are stated where a module is shown.
"""
from __future__ import annotations

from collections import defaultdict

from portfolio_facts import panel

CHANNEL = '66b71b498dd25dbfbe8b0a90'
PROJECTS = '66bf124bf134a4c21b4fc2fa'
SITE = '66bf124bf134a4c21b4fc2cb'
PROMOTION = '66c33eff3c0917a9a02febdd'
PATENT = '66d5b7df537c3f61d646c230'
HIRING = '66b338e274bf098447db7f09'
SOCIAL = '66a25a5fc9953b6f556f310c'
LEGAL = '66bb1aa834d3cd3e43928163'
ANOMALY = '66a248f381d41651f2689d95'

FACTORY = '66aa4eac4bb1f40b86c46ebd'
FACTORY_PRODUCTS = '6725e5b9ba65854594baebd2'
TRADE_DETAIL = '66c9a953268e9d7292c1a928'
TRADE_REGION = '66aa4eac4bb1f40b86c46ea0'
TRADE_TREND = '66aa4eac4bb1f40b86c46eab'
ESTORE_OVERVIEW = '66d5b7df537c3f61d646c327'
ESTORE_SHOPS = '684ad781d4819127431fa004'
ESTORE_SALES = '684ad781d4819127431f9ff8'
SOFTWARE = '66b338e274bf098447db7ed0'
STANDARD = '66bf124bf134a4c21b4fc38f'
CERT = '66a2515d95054069ad854d06'

LEGAL_TOTALS = (
    ('caTotal', '法院公告'),
    ('caLianTotal', '立案公告'),
    ('caKaitingTotal', '开庭公告'),
    ('jdTotal', '裁判文书'),
    ('enforcementTotal', '被执行人'),
    ('edTotal', '失信被执行人'),
    ('limitedTotal', '限制高消费'),
)

PATENT_TYPES = (
    ('inventionAppPatentCount', '发明申请'),
    ('inventionLicPatentCount', '发明授权'),
    ('utilityModelPatentCount', '实用新型'),
    ('appearanceDesignPatentCount', '外观设计'),
)

SITE_MODULES = (
    ('domainSolution', '解决方案'),
    ('domainCustomerCase', '客户案例'),
    ('domainMerchant', '招商加盟'),
)

SITE_OTHER = (
    ('domainEnglishVersion', '英文版'),
    ('domainAppDownload', 'App 下载'),
    ('domainJoinUs', '加入我们'),
    ('domainLogin', '注册登录'),
    ('domainApplyTrial', '产品/试用'),
    ('domainHttps', 'HTTPS'),
)

OPTIONAL_MODULES = (
    ('operations-factory', '制造与交付', (
        (FACTORY, 'factoryTypeList', '工厂类型', '企业档案；不代表产能或满产'),
        (FACTORY, 'companyTechnicList', '工厂工艺', '工艺档案；不代表工艺水平'),
        (FACTORY, 'factoryControlOemMode', '代工模式', '代工档案；不代表订单或产量'),
        (FACTORY, 'mainDeviceList', '主要设备', '设备清单；不代表产能、利用率或购置计划'),
        (FACTORY_PRODUCTS, 'productCategoriesStatInfo', '产品类目', '产品档案汇总；不代表出货量或收入'),
    )),
    ('operations-trade', '外贸与市场方式', (
        (TRADE_DETAIL, 'resultList.productName', '贸易商品', '贸易明细商品；无金额不计算出口额'),
        (TRADE_DETAIL, 'resultList.destCountry', '贸易目的国', '明细目的国；不代表未来订单或运输方式'),
        (TRADE_REGION, 'resultList.destCountry', '地区目的国', '地区汇总；未列地区不记 0'),
        (TRADE_REGION, 'resultList.amount', '地区金额', '单位美元；不能拆成单年金额'),
        (TRADE_TREND, 'exportTrend.year', '出口年份', '年份汇总；缺年不补 0'),
        (TRADE_TREND, 'exportTrend.amount', '年度出口金额', '单位美元；只有已取得的年份'),
    )),
    ('operations-estore', '电商与平台经营', (
        (ESTORE_OVERVIEW, 'domesticEshopPlatformList', '国内平台', '平台快照；不是任意月份开店清单'),
        (ESTORE_OVERVIEW, 'foreignEshopPlatformList', '国外平台', '平台快照；不是出口订单'),
        (ESTORE_SHOPS, 'shopList.platform', '店铺平台', '同月店铺集合；缺店铺月不补 0'),
        (ESTORE_SHOPS, 'shopList.shopId', '店铺键', '平台+店铺+月份才是同一店铺'),
        (ESTORE_SALES, 'shopSalesAmountSumMth', '店铺月销售额', '单位万元；只覆盖店铺，不是企业营收'),
    )),
    ('operations-technology-extra', '技术与资质', (
        (SOFTWARE, 'resultList.srSoftwareName', '软件名称', '软著登记；不代表已对外销售'),
        (STANDARD, 'resultList.stdStandardType', '标准级别', '标准参与；不代表研发实力'),
        (CERT, 'resultList.certStatus', '证书状态', '状态记录；期限不明不判断当前有效'),
        (CERT, 'resultList.certExpireTime', '证书截止日期', '日期记录；过期不代表具体失效原因'),
    )),
)

ACTIVE = frozenset(('observed', 'zero'))


def _present(value):
    """A returned value, distinct from a missing field or an empty string."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _number(value):
    """Parse source counts that may arrive as strings; ignore booleans."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _year_value(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(int(value))
    return ''


def _boolean_known(ctx, product_id, source_field):
    """Subjects with an explicit true/false, not a missing or non-boolean value."""
    return frozenset(
        subject_id for subject_id, records in ctx.field(product_id, source_field).items()
        if any(record.get('status') in ACTIVE
               and isinstance(record.get('raw_value'), bool)
               for record in records)
    )


def _exact_true(ctx, product_id, source_field):
    return frozenset(
        subject_id for subject_id, records in ctx.field(product_id, source_field).items()
        if any(record.get('status') in ACTIVE and record.get('raw_value') is True
               for record in records)
    )


def _numeric_state(ctx, product_id, source_field):
    """Return known, positive and exact-zero subject sets from numeric values."""
    known, positive, zero = set(), set(), set()
    for subject_id, records in ctx.field(product_id, source_field).items():
        for record in records:
            if record.get('status') not in ACTIVE:
                continue
            number = _number(record.get('raw_value'))
            if number is None:
                continue
            known.add(subject_id)
            if number > 0:
                positive.add(subject_id)
            elif number == 0:
                zero.add(subject_id)
    return frozenset(known), frozenset(positive), frozenset(zero)


def _field_states(ctx, product_id, source_field):
    """Active, explicitly not-returned, and no-row subjects inside the scope."""
    active, missing = set(), set()
    for subject_id, records in ctx.field(product_id, source_field).items():
        for record in records:
            if record.get('status') in ACTIVE:
                active.add(subject_id)
            elif record.get('status') == 'not_returned':
                missing.add(subject_id)
    scope = ctx.scope(product_id)
    return frozenset(active), frozenset(missing), frozenset(scope - active - missing)


def _known(ctx, product_id, source_field):
    return frozenset(
        subject_id for subject_id, records in ctx.field(product_id, source_field).items()
        if any(record.get('status') in ACTIVE and _present(record.get('raw_value'))
               for record in records)
    )


def _known_any(ctx, product_id, source_fields):
    result = set()
    for source_field in source_fields:
        result.update(_known(ctx, product_id, source_field))
    return frozenset(result)


def _positive(ctx, product_id, source_field):
    hits = set()
    for subject_id, records in ctx.field(product_id, source_field).items():
        for record in records:
            if record.get('status') not in ACTIVE:
                continue
            value = record.get('raw_value')
            if isinstance(value, bool):
                if value:
                    hits.add(subject_id)
            elif isinstance(value, (list, tuple, dict, set)):
                if value:
                    hits.add(subject_id)
            else:
                number = _number(value)
                if number is not None:
                    if number > 0:
                        hits.add(subject_id)
                elif isinstance(value, str) and value.strip():
                    hits.add(subject_id)
    return frozenset(hits)


def _labels(ctx, product_id, source_field):
    result = defaultdict(set)
    for subject_id, records in ctx.field(product_id, source_field).items():
        for record in records:
            if record.get('status') not in ACTIVE:
                continue
            value = record.get('raw_value')
            if isinstance(value, str):
                if value.strip():
                    result[subject_id].add(value.strip())
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, str) and item.strip():
                        result[subject_id].add(item.strip())
    return result


def _values(ctx, product_id, source_field):
    result = defaultdict(list)
    for subject_id, records in ctx.field(product_id, source_field).items():
        for record in records:
            if record.get('status') in ACTIVE and _present(record.get('raw_value')):
                result[subject_id].append(record.get('raw_value'))
    return result


def _date_values(ctx, product_id, source_field):
    values = []
    for records in ctx.field(product_id, source_field).values():
        for record in records:
            value = record.get('raw_value')
            if record.get('status') == 'observed' and isinstance(value, str):
                value = value.strip()
                if len(value) >= 10 and value[4] == '-' and value[7] == '-':
                    values.append(value[:10])
    return values


def _range_text(values):
    return f'{min(values)} 至 {max(values)}' if values else ''


def _years(ctx, product_id, source_field):
    values = set()
    for subject_values in _values(ctx, product_id, source_field).values():
        for value in subject_values:
            if isinstance(value, str) and value.strip():
                values.add(value.strip())
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                values.add(str(int(value)))
    return sorted(values)


def _counts(labels):
    result = defaultdict(set)
    for subject_id, subject_labels in labels.items():
        for label in subject_labels:
            result[label].add(subject_id)
    return result


def _ordered(counts):
    return sorted(counts.items(), key=lambda item: (-len(item[1]), item[0]))


def _record_count(ctx, product_id, source_field):
    return sum(
        1 for records in ctx.field(product_id, source_field).values()
        for record in records if record.get('status') in ACTIVE
    )


def _first_text(ctx, product_id, source_field):
    for records in ctx.field(product_id, source_field).values():
        for record in records:
            value = record.get('raw_value')
            if record.get('status') == 'observed' and isinstance(value, str) and value.strip():
                return value.strip()
    return ''


def _scope_panel(ctx):
    rows = []

    def add(label, product_id, known, note):
        if not known:
            return
        rows.append(ctx.row(label, known, known=known, scope=ctx.scope(product_id), note=note))

    channel_q = ctx.queried(CHANNEL)
    channel_known = _known_any(ctx, CHANNEL, ('channelTypeList', 'tradeModelList'))
    add('渠道有可用记录', CHANNEL, channel_known,
        f'{len(channel_q)} 家查过：{len(channel_known)} 家能看到渠道类型或贸易模式，'
        f'{len(ctx.covered(CHANNEL)) - len(channel_known)} 家有内容但没有这两项，'
        f'{len(channel_q) - len(ctx.covered(CHANNEL))} 家没有内容；'
        f'其余 {ctx.N - len(channel_q)} 家没查。')

    project_q = ctx.queried(PROJECTS)
    project_known = _known(ctx, PROJECTS, 'resultList.biddingId')
    add('招投标有公告', PROJECTS, project_known,
        f'{len(project_q)} 家都查过，'
        f'{_record_count(ctx, PROJECTS, "resultList.biddingId")} 条公告、去重后 '
        f'{len({value for values in _labels(ctx, PROJECTS, "resultList.biddingId").values() for value in values})} 个项目。')

    site_q = ctx.queried(SITE)
    site_known = _boolean_known(ctx, SITE, 'domainSolution')
    add('官网有栏目记录', SITE, site_known,
        f'{len(site_q)} 家都查过；{len(site_known)} 家有官网资料，'
        f'{len(site_q) - len(site_known)} 家没有官网内容。')

    promotion_q = ctx.queried(PROMOTION)
    promotion_known, promotion_positive, promotion_zero = _numeric_state(
        ctx, PROMOTION, 'prmtLinksNumber')
    zero_note = f'、{len(promotion_zero)} 家明确为 0' if promotion_zero else ''
    add('推广链接数有数值', PROMOTION, promotion_known,
        f'{len(promotion_q)} 家都查过；{len(promotion_known)} 家有链接数'
        f'（{len(promotion_positive)} 家为正{zero_note}），'
        f'{len(promotion_q) - len(promotion_known)} 家没有给出数值；没有数值不等于 0。')

    patent_q = ctx.queried(PATENT)
    patent_known = _known(ctx, PATENT, 'patentTypeStat')
    add('专利类型有分布', PATENT, patent_known,
        f'{len(patent_q)} 家都查过；{len(patent_known)} 家有专利类型记录，'
        f'{len(patent_q) - len(patent_known)} 家没有这项记录。')

    hiring_q = ctx.queried(HIRING)
    hiring_total = _known(ctx, HIRING, 'total')
    add('招聘总数有数值', HIRING, hiring_total,
        f'{len(hiring_q)} 家都查过；{len(hiring_total)} 家有招聘总数，'
        f'{len(hiring_q) - len(hiring_total)} 家没有这项记录。')
    hiring_detail = _known(ctx, HIRING, 'resultList.recruitingName')
    add('招聘岗位有明细', HIRING, hiring_detail,
        f'{len(hiring_detail)} 家有岗位明细，'
        f'{len(hiring_total - hiring_detail)} 家只有总数；明细只到部分页。')

    social_q = ctx.queried(SOCIAL)
    social_known = _known(ctx, SOCIAL, 'oldAgeInsuranceNum') & _known(ctx, SOCIAL, 'year')
    year_text = '、'.join(_years(ctx, SOCIAL, 'year')) or '来源年份'
    social_no_field = len(ctx.covered(SOCIAL)) - len(social_known)
    social_empty = len(social_q) - len(ctx.covered(SOCIAL))
    social_parts = [f'{len(social_known)} 家有 {year_text} 年养老险人数']
    if social_no_field:
        social_parts.append(f'{social_no_field} 家有内容但没有这项')
    if social_empty:
        social_parts.append(f'{social_empty} 家没有内容')
    add('社保有养老险人数', SOCIAL, social_known,
        f'{len(social_q)} 家查过：' + '、'.join(social_parts)
        + (f'；其余 {ctx.N - len(social_q)} 家没查。' if ctx.N > len(social_q) else '。'))

    legal_q = ctx.queried(LEGAL)
    legal_known = set()
    legal_positive = set()
    for source_field, _ in LEGAL_TOTALS:
        legal_known.update(_known(ctx, LEGAL, source_field))
        legal_positive.update(_positive(ctx, LEGAL, source_field))
    add('法律总量有记录', LEGAL, frozenset(legal_known),
        f'{len(legal_q)} 家都查过；{len(legal_positive)} 家至少一类记录为正，'
        f'{len(legal_q) - len(legal_known)} 家没有给出法律总量。')

    anomaly_q = ctx.queried(ANOMALY)
    anomaly_known = _known(ctx, ANOMALY, 'anomalyCount')
    add('经营异常有计数', ANOMALY, anomaly_known,
        f'{len(anomaly_q)} 家都查过；{len(anomaly_known)} 家给出异常计数，'
        f'{len(anomaly_q) - len(anomaly_known)} 家没有这项记录。')

    project_range = _range_text(_date_values(ctx, PROJECTS, 'resultList.publishDate'))
    hiring_range = _range_text(_date_values(ctx, HIRING, 'resultList.recruitingPublishedTime'))
    period = (
        '渠道、官网、专利是快照；'
        + (f'项目公告 {project_range}；' if project_range else '')
        + (f'招聘岗位 {hiring_range}；' if hiring_range else '')
        + (f'社保记录为 {year_text} 年；' if year_text != '来源年份' else '')
        + '法律是累计记录。'
    )
    if not rows:
        return None
    modules = (
        ('渠道', CHANNEL), ('项目', PROJECTS), ('官网', SITE),
        ('推广', PROMOTION), ('专利', PATENT), ('招聘', HIRING),
        ('社保', SOCIAL), ('法律', LEGAL), ('经营异常', ANOMALY),
    )
    coverage = [f'{label} {count} 家' for label, product_id in modules
                if 0 < (count := len(ctx.queried(product_id))) < ctx.N]
    full = [label for label, product_id in modules
            if len(ctx.queried(product_id)) == ctx.N]
    finding = f'这批 {ctx.N} 家客户中，' + ('、'.join(full) + '查了全名单；' if full else '')
    if coverage:
        finding += '、'.join(coverage) + '只查了一部分。'
    promotion_known_count = len(promotion_known)
    if promotion_known_count < len(promotion_q):
        finding += (f'其中推广只有 {promotion_known_count} 家给出链接数。')
    return panel(
        'operations-scope',
        '各项资料覆盖多少家',
        finding,
        rows=rows,
        sources=(
            (CHANNEL, 'channelTypeList'), (CHANNEL, 'tradeModelList'),
            (PROJECTS, 'resultList.biddingId'), (PROJECTS, 'resultList.publishDate'),
            (SITE, 'domainSolution'), (PROMOTION, 'prmtLinksNumber'),
            (PATENT, 'patentTypeStat'), (HIRING, 'total'),
            (HIRING, 'resultList.recruitingName'),
            (HIRING, 'resultList.recruitingPublishedTime'),
            (SOCIAL, 'year'),
            (SOCIAL, 'oldAgeInsuranceNum'),
            *((LEGAL, source_field) for source_field, _ in LEGAL_TOTALS),
            (ANOMALY, 'anomalyCount'),
        ),
        period=period,
        limit='各项查过的家数、有记录的家数和没有内容的家数都不一样，不能相加；'
              '没查过或没有记录，都不能当作 0。',
        display='table',
    )


def _channel_panel(ctx):
    queried = ctx.queried(CHANNEL)
    type_known = _known(ctx, CHANNEL, 'channelTypeList')
    model_known = _known(ctx, CHANNEL, 'tradeModelList')
    if not type_known and not model_known:
        return None

    type_counts = _counts(_labels(ctx, CHANNEL, 'channelTypeList'))
    model_counts = _counts(_labels(ctx, CHANNEL, 'tradeModelList'))
    rows = []
    for label, members in _ordered(type_counts):
        rows.append(ctx.row(
            f'渠道类型：{label}', members, known=type_known, scope=ctx.scope(CHANNEL),
            column='渠道类型',
            note=f'同一家可带多个渠道标签，各行有重叠；这 {len(type_known)} 家都有渠道类型记录。',
        ))
    for label, members in _ordered(model_counts):
        rows.append(ctx.row(
            f'贸易模式：{label}', members, known=model_known, scope=ctx.scope(CHANNEL),
            column='贸易模式',
            note=f'这 {len(model_known)} 家都有贸易模式记录；内贸/外贸来自企业档案，'
                 '不代表订单或结算方式。',
        ))

    type_text = '、'.join(f'{label} {len(members)} 家'
                          for label, members in _ordered(type_counts)[:2])
    model_text = '、'.join(f'{label} {len(members)} 家'
                           for label, members in _ordered(model_counts)[:2])
    if type_text and model_text:
        finding = (f'有渠道记录的 {len(type_known | model_known)} 家：{type_text}；'
                   f'贸易模式里{model_text}。')
    elif type_text:
        finding = f'渠道记录能看到 {len(type_known)} 家：{type_text}。'
    elif model_text:
        finding = f'渠道记录能看到 {len(model_known)} 家，贸易模式里{model_text}。'
    else:
        finding = f'渠道记录能看到 {len(type_known | model_known)} 家。'
    no_return = len(queried) - len(ctx.covered(CHANNEL))
    no_field = len(ctx.covered(CHANNEL)) - len(type_known | model_known)
    unqueried = ctx.N - len(queried)
    coverage = '、'.join(part for part in (
        f'{no_field} 家有内容但没有渠道类型或贸易模式' if no_field else '',
        f'{no_return} 家没有内容' if no_return else '',
        f'{unqueried} 家没查' if unqueried else '',
    ) if part)
    limit = (f'渠道只查了 {len(queried)} 家' + (f'：{coverage}' if coverage else '')
             + '；没有资料不等于没有渠道。')
    limit += ('渠道类型来自企业档案，不是交易订单，也不能推销售额、库存、'
              '经销商网络或采购需求。')
    return panel(
        'operations-channel',
        '渠道类型与内外贸',
        finding,
        rows=rows,
        sources=(
            (CHANNEL, 'channelTypeList'), (CHANNEL, 'tradeModelList'),
            (CHANNEL, 'productList'),
        ),
        period=f'渠道档案为快照，没有渠道业务日期；取得日 {ctx.as_of}。',
        limit=limit,
        display='table',
    )


def _projects_panel(ctx):
    role_known = _known(ctx, PROJECTS, 'resultList.role')
    info_known = _known(ctx, PROJECTS, 'resultList.infoType')
    bid_known = _known(ctx, PROJECTS, 'resultList.biddingId')
    if not bid_known:
        return None

    role_counts = _counts(_labels(ctx, PROJECTS, 'resultList.role'))
    info_counts = _counts(_labels(ctx, PROJECTS, 'resultList.infoType'))
    bids = {value for values in _labels(ctx, PROJECTS, 'resultList.biddingId').values()
            for value in values}
    announcements = _record_count(ctx, PROJECTS, 'resultList.biddingId')
    rows = []
    for label, members in _ordered(role_counts):
        rows.append(ctx.row(
            f'公告角色：{label}', members, known=role_known, scope=ctx.scope(PROJECTS),
            column='公告角色',
            note=f'同一家可同时有多个角色，各行有重叠；这 {len(role_known)} 家都有公告角色记录。',
        ))
    for label, members in _ordered(info_counts):
        rows.append(ctx.row(
            f'公告类型：{label}', members, known=info_known, scope=ctx.scope(PROJECTS),
            column='公告类型',
            note=f'公告类型不是企业在项目中的角色；这 {len(info_known)} 家都有公告类型记录。',
        ))

    type_text = '、'.join(f'{label} {len(members)} 家'
                          for label, members in _ordered(info_counts)[:3])
    multiple_types = sum(1 for subject_id, labels in _labels(ctx, PROJECTS, 'resultList.infoType').items()
                         if subject_id in bid_known and len(labels) > 1)
    finding = f'{len(bid_known)} 家有招投标公告'
    if len(info_known) < len(bid_known):
        finding += f'，其中 {len(info_known)} 家能看出公告类型'
    finding += f'：{type_text}' if type_text else ''
    if multiple_types:
        finding += f'；{multiple_types} 家不止一类公告'
    finding += '。'
    amount_records = sum(
        1 for records in ctx.field(PROJECTS, 'resultList.projectAmount').values()
        for record in records if record.get('status') == 'observed')
    amount_zero = sum(
        1 for records in ctx.field(PROJECTS, 'resultList.projectAmount').values()
        for record in records if record.get('status') == 'zero')
    project_scope = len(ctx.scope(PROJECTS))
    limit = (f'只查了 {project_scope} 家招投标，其余 {ctx.N - project_scope} 家没查，'
             '不能当作没有项目。')
    limit += f'项目金额只有 {amount_records} 条有值'
    if amount_zero:
        limit += f'、{amount_zero} 条明确为 0'
    limit += ('，不能当收入；同一家会在不同公告里以不同角色出现，'
              '公告也不等于成交。')
    return panel(
        'operations-projects',
        '公开项目公告',
        finding,
        rows=rows,
        sources=(
            (PROJECTS, 'resultList.biddingId'), (PROJECTS, 'resultList.role'),
            (PROJECTS, 'resultList.infoType'), (PROJECTS, 'resultList.publishDate'),
            (PROJECTS, 'resultList.subjectMatterList'),
            (PROJECTS, 'resultList.projectAmount'),
        ),
        period=f'公告发布日期 {_range_text(_date_values(ctx, PROJECTS, "resultList.publishDate"))}；'
               f'{announcements} 条公告、去重后 {len(bids)} 个项目；'
               '每户只有部分公告，不是完整项目史；'
               f'取得日 {ctx.as_of}。',
        limit=limit,
        display='table',
    )


def _website_panel(ctx):
    site_known = _boolean_known(ctx, SITE, 'domainSolution')
    if not site_known:
        return None

    rows = []
    for source_field, label in SITE_MODULES + SITE_OTHER:
        known = _boolean_known(ctx, SITE, source_field)
        hits = _exact_true(ctx, SITE, source_field)
        rows.append(ctx.row(
            f'官网：{label}', hits, known=known, scope=ctx.scope(SITE),
            column='官网',
            note=f'{len(known)} 家对这一项有明确记录：{len(hits)} 家为「是」、'
                 f'{len(known) - len(hits)} 家为「否」；'
                 f'其余 {len(ctx.scope(SITE)) - len(known)} 家没有这项记录。',
        ))

    module_true, module_all_false = ctx.boolean_union(
        SITE, [source_field for source_field, _ in SITE_MODULES])
    module_known = set(module_true) | set(module_all_false)
    finding = (
        f'{len(site_known)} 家有官网记录：'
        f'{len(module_true)} 家在解决方案、客户案例或招商加盟里至少有一个栏目，'
        f'{len(module_all_false)} 家这三个栏目都没有；'
    )
    if len(module_known) < len(site_known):
        finding += f'另有 {len(site_known) - len(module_known)} 家没有这三个栏目的明确记录；'
    finding += f'其余 {len(ctx.scope(SITE)) - len(site_known)} 家查过，但没有官网记录。'
    return panel(
        'operations-website',
        '官网公开展示',
        finding,
        rows=rows,
        sources=tuple((SITE, field) for field, _ in SITE_MODULES + SITE_OTHER),
        period=f'官网信息为快照，没有栏目日期；取得日 {ctx.as_of}。',
        limit='这些官网信息只说明公开展示，不代表内部系统、流量或获客效果。'
              '没有官网记录，不等于没有官网；'
              '标为「否」是来源明确写的，不是缺数据；'
              f'HTTPS 只有 {len(_boolean_known(ctx, SITE, "domainHttps"))} 家有记录。',
        display='table',
    )


def _online_path_panel(ctx):
    promotion_scope = ctx.scope(PROMOTION)
    site_scope = ctx.scope(SITE)
    common_scope = promotion_scope & site_scope
    promotion_known, promotion_positive, promotion_zero = _numeric_state(
        ctx, PROMOTION, 'prmtLinksNumber')
    module_true, module_all_false = ctx.boolean_union(
        SITE, [source_field for source_field, _ in SITE_MODULES])
    module_known = set(module_true) | set(module_all_false)
    if not promotion_known and not module_known:
        return None

    both_known = promotion_positive & module_known & common_scope
    both = promotion_positive & module_true & common_scope
    both_without_module = promotion_positive & module_all_false & common_scope
    rows = []
    if promotion_known:
        rows.append(ctx.row(
            '推广链接数为正', promotion_positive, known=None,
            scope=promotion_scope, column='推广',
            note=f'{len(promotion_known)} 家有链接数，{len(promotion_positive)} 家为正；'
                 f'{len(promotion_scope) - len(promotion_known)} 家没有给出数值，不能当作 0；'
                 '正数只是已看到的下限，链接数不是广告费、曝光或转化。',
        ))
        if promotion_zero:
            rows.append(ctx.row(
                '推广链接数为 0', promotion_zero, known=promotion_known,
                scope=promotion_scope, column='推广',
                note=f'{len(promotion_known)} 家有链接数，其中 {len(promotion_zero)} 家明确为 0；'
                     f'其余 {len(promotion_scope) - len(promotion_known)} 家没有给出数值，'
                     '不能当作 0。',
            ))
    if module_known:
        rows.append(ctx.row(
            '官网三栏目至少一个「是」', module_true, known=module_known, scope=site_scope,
            column='官网',
            note='解决方案、客户案例、招商加盟任一为「是」；'
                 f'{len(module_known)} 家对这三个栏目有明确记录，其中 '
                 f'{len(module_all_false)} 家三个都是「否」。',
        ))
        rows.append(ctx.row(
            '官网三栏目都是「否」', module_all_false, known=module_known, scope=site_scope,
            column='官网',
            note=f'{len(module_known)} 家对三个栏目都有明确记录；'
                 '只有三个都为「否」才算，任一为「是」的不算。',
        ))
    if both_known:
        rows.append(ctx.row(
            '推广为正且三栏目至少一个「是」', both, known=both_known, scope=common_scope,
            column='交集',
            note=f'推广为正、官网栏目也有明确记录的 {len(both_known)} 家中，'
                 f'{len(both)} 家两边同时出现；只说明同时有记录。',
        ))
        rows.append(ctx.row(
            '推广为正且三栏目都是「否」', both_without_module, known=both_known,
            scope=common_scope, column='交集',
            note=f'推广为正、官网栏目也有明确记录的 {len(both_known)} 家中，'
                 f'{len(both_without_module)} 家三个栏目都是「否」；'
                 '不能推及其余企业。',
        ))

    finding_parts = []
    if both_known:
        finding_parts.append(
            f'推广为正、官网栏目也有明确记录的 {len(both_known)} 家里，'
            f'{len(both)} 家官网至少有一个栏目，{len(both_without_module)} 家三个栏目都没有'
        )
    if promotion_known:
        if promotion_zero:
            finding_parts.append(
                f'推广链接数在 {len(promotion_known)} 家有值，其中 '
                f'{len(promotion_positive)} 家为正、{len(promotion_zero)} 家为 0'
            )
        else:
            finding_parts.append(
                f'推广链接数在 {len(promotion_known)} 家有值，且都为正'
            )
    promotion_dates = _date_values(ctx, PROMOTION, 'lastPrmtTime')
    if finding_parts:
        finding = '；'.join(finding_parts) + '。'
    else:
        finding = (f'官网三栏目在 {len(module_known)} 家有明确记录：'
                   f'{len(module_true)} 家至少一个栏目，{len(module_all_false)} 家三个都没有；'
                   '这批资料没有可配对的推广链接数。')
    missing_site = len(promotion_positive & common_scope) - len(both_known)
    if both_known:
        limit = (f'这 {len(both_known)} 家是推广为正、官网栏目也有明确记录的企业'
                 + (f'；还有 {missing_site} 家推广有数、官网栏目没有记录，'
                    '不能当作三个栏目都没有。' if missing_site else '。'))
    else:
        limit = '推广链接和官网栏目没有两边都有明确记录的企业，不能比较同时出现的情况。'
    limit += ('推广链接数只取数值，正数只是已看到的下限，0 是来源明确写的，'
              '没给数值的不当作 0；官网三个栏目只有都为「否」才算没有。'
              '链接数和栏目都不等于广告费、曝光或获客。')
    result = panel(
        'online-path',
        '推广记录与官网栏目',
        finding,
        rows=rows,
        sources=(
            (PROMOTION, 'prmtLinksNumber'), (PROMOTION, 'lastPrmtTime'),
            *((SITE, field) for field, _ in SITE_MODULES),
        ),
        period='官网栏目为快照；'
               + (f'推广最后时间在 {_range_text(promotion_dates)} 之间，'
                  '只说明最后一次看到的推广时间，不能当作持续投放；'
                  if promotion_dates else '推广最后时间没有可用日期；')
               + f'两类记录不在同一期间；取得日 {ctx.as_of}。',
        limit=limit,
        display='table',
    )
    if _boolean_known(ctx, SITE, 'domainSolution'):
        result['ref'] = 'operations-website'
    return result


def _patents_panel(ctx):
    patent_known = _known(ctx, PATENT, 'patentTypeStat')
    if not patent_known:
        return None

    type_stat = _values(ctx, PATENT, 'patentTypeStat')
    counts = {
        source_field: frozenset(
            subject_id for subject_id, values in type_stat.items()
            if any(isinstance(value, dict)
                   and (_number(value.get(source_field)) or 0) > 0
                   for value in values)
        )
        for source_field, _ in PATENT_TYPES
    }
    rows = [
        ctx.row(
            f'有{label}', counts[source_field], known=patent_known, scope=ctx.scope(PATENT),
            column='专利类型',
            note='累计记录；同一家没有列出的类型按 0 计；各行可重叠，不跨类相加。',
        )
        for source_field, label in PATENT_TYPES
    ]

    combinations = defaultdict(int)
    for subject_values in type_stat.values():
        for value in subject_values:
            if isinstance(value, dict):
                selected = tuple(field for field, _ in PATENT_TYPES
                                 if (_number(value.get(field)) or 0) > 0)
                combinations[selected] += 1
    four_types = combinations.get(tuple(field for field, _ in PATENT_TYPES), 0)
    only_design = combinations.get(('appearanceDesignPatentCount',), 0)
    only_utility = combinations.get(('utilityModelPatentCount',), 0)
    year_text = '、'.join(_years(ctx, PATENT, 'patentTypeAppTimeStat.year')) or '无分年记录'
    year_known = _known(ctx, PATENT, 'patentTypeAppTimeStat.year')

    finding = f'{len(patent_known)} 家有专利类型记录'
    combo_parts = []
    if four_types:
        combo_parts.append(f'{four_types} 家四类都有')
    if only_design:
        combo_parts.append(f'{only_design} 家只有外观设计')
    if only_utility:
        combo_parts.append(f'{only_utility} 家只有实用新型')
    if combo_parts:
        finding += '：' + '，'.join(combo_parts)
    else:
        finding += '，但四类都没有正数记录'
    finding += '。'
    return panel(
        'operations-patents',
        '专利类型',
        finding,
        rows=rows,
        sources=((PATENT, 'patentTypeStat'), (PATENT, 'patentTypeAppTimeStat.year')),
        period=f'分年申请记录为 {year_text}（{len(year_known)} 家），'
               f'不能看作多年趋势；取得日 {ctx.as_of}。',
        limit='专利类型是累计记录，同一家可有多类，不能相加成专利总数。'
              f'{ctx.N - len(patent_known)} 家没有这项记录，不等于没有专利；'
              '专利数量也不代表研发实力或采购预算。',
        display='bar',
    )


def _people_panel(ctx):
    social_q = ctx.queried(SOCIAL)
    social_known = _known(ctx, SOCIAL, 'oldAgeInsuranceNum') & _known(ctx, SOCIAL, 'year')
    pension_values = _values(ctx, SOCIAL, 'oldAgeInsuranceNum')
    pension_zero = frozenset(
        subject_id for subject_id, values in pension_values.items()
        if any(_number(value) == 0 for value in values)
    )
    pension_positive = frozenset(
        subject_id for subject_id, values in pension_values.items()
        if any((_number(value) or 0) > 0 for value in values)
    ) & social_known

    hiring_q = ctx.queried(HIRING)
    hiring_total = _known(ctx, HIRING, 'total')
    hiring_detail = _known(ctx, HIRING, 'resultList.recruitingName')
    hiring_total_only = hiring_total - hiring_detail
    job_records = sum(len(values) for values in _labels(ctx, HIRING, 'resultList.recruitingName').values())
    if not social_known and not hiring_total:
        return None

    year_text = '、'.join(_years(ctx, SOCIAL, 'year')) or '来源年份'
    rows = []
    if social_known:
        rows.extend([
            ctx.row(
                f'社保：{year_text} 年养老险人数', social_known, known=social_known,
                scope=ctx.scope(SOCIAL), column='社保',
                note='单一险种人数不是员工总数；没查社保的企业不当作 0。',
            ),
            ctx.row(
                '社保：养老险人数为 0', pension_zero, known=social_known,
                scope=ctx.scope(SOCIAL), column='社保',
                note='来源明确为 0；其他企业没有给数值，不当作 0。',
            ),
            ctx.row(
                '社保：养老险人数为正', pension_positive, known=social_known,
                scope=ctx.scope(SOCIAL), column='社保',
                note='正数不展开区间；与规模档不是同一个统计范围。',
            ),
        ])
    if hiring_total:
        rows.extend([
            ctx.row(
                '招聘：总数有记录', hiring_total, known=hiring_total,
                scope=ctx.scope(HIRING), column='招聘',
                note=f'{len(hiring_total)} 家有招聘总数；条数不是在岗人数。',
            ),
            ctx.row(
                '招聘：岗位明细有记录', hiring_detail, known=hiring_detail,
                scope=ctx.scope(HIRING), column='招聘',
                note=f'{job_records} 条按企业内去重的岗位名称；明细只到部分页。',
            ),
            ctx.row(
                '招聘：只有总数无明细', hiring_total_only, known=hiring_total,
                scope=ctx.scope(HIRING), column='招聘',
                note=f'{len(hiring_total_only)} 家只有总数、没有岗位明细；'
                     '不能和有明细的企业比较岗位构成。',
            ),
        ])

    finding_parts = []
    if social_known:
        finding_parts.append(
            f'社保只查了 {len(social_q)} 家，{len(social_known)} 家有 {year_text} 年养老险人数，'
            f'其中 {len(pension_zero)} 家为 0'
        )
    if hiring_total:
        finding_parts.append(
            f'招聘总数覆盖 {len(hiring_total)} 家，{len(hiring_detail)} 家另有岗位明细，'
            f'{len(hiring_total_only)} 家只有总数'
        )
    finding = '；'.join(finding_parts) + '。'
    period_parts = []
    if social_known:
        period_parts.append(f'社保记录是 {year_text} 年')
    if hiring_total:
        period_parts.append(
            f'招聘岗位发布日期 '
            f'{_range_text(_date_values(ctx, HIRING, "resultList.recruitingPublishedTime"))}，'
            '明细只到部分页'
        )
    period = '；'.join(period_parts)
    if len(period_parts) > 1:
        period += '；两组记录不在同一期间。'
    elif period:
        period += '。'
    limit_parts = []
    if social_known:
        limit_parts.append('养老险人数是单一险种，不是员工总数')
        if len(social_q) < ctx.N:
            limit_parts.append(f'社保还有 {ctx.N - len(social_q)} 家没查，不能当作 0')
    if hiring_total:
        limit_parts.append('招聘条数不是在岗人数，也不代表净增员')
    if social_known and hiring_total:
        limit_parts.append('两类记录不能相加')
    interpretation_parts = []
    if social_known and pension_zero:
        interpretation_parts.append(f'社保为 0 的 {len(pension_zero)} 家')
    if hiring_detail:
        interpretation_parts.append(f'有岗位明细的 {len(hiring_detail)} 家')
    interpretation = ('、'.join(interpretation_parts) + '，可以作为个别核实的入口。'
                      if interpretation_parts else '')
    return panel(
        'operations-people',
        '社保人数与招聘记录',
        finding,
        rows=rows,
        sources=(
            (SOCIAL, 'year'), (SOCIAL, 'oldAgeInsuranceNum'),
            (HIRING, 'total'), (HIRING, 'resultList.recruitingName'),
            (HIRING, 'resultList.recruitingPublishedTime'),
        ),
        period=period,
        limit='；'.join(limit_parts) + '。',
        interpretation=interpretation,
        display='table',
    )


def _risk_panel(ctx):
    legal_q = ctx.queried(LEGAL)
    legal_known = set()
    legal_positive = set()
    rows = []
    for source_field, label in LEGAL_TOTALS:
        known = _known(ctx, LEGAL, source_field)
        hits = _positive(ctx, LEGAL, source_field)
        legal_known.update(known)
        legal_positive.update(hits)
        if not known:
            continue
        rows.append(ctx.row(
            f'{label}（累计）', hits, known=known, scope=ctx.scope(LEGAL), column='法律',
            note='累计记录；该类明细最多 50 条；没有给出数据的不当作 0。',
        ))

    anomaly_known = _known(ctx, ANOMALY, 'anomalyCount')
    anomaly_positive = _positive(ctx, ANOMALY, 'anomalyCount')
    reason = _first_text(ctx, ANOMALY, 'anomalyList.createReason')
    created = _first_text(ctx, ANOMALY, 'anomalyList.createDate')
    if anomaly_known:
        note = f'{len(anomaly_known)} 家给出异常计数'
        if len(anomaly_positive) != len(anomaly_known):
            note += f'，其中 {len(anomaly_positive)} 家为正'
        missing_anomaly = ctx.N - len(anomaly_known)
        if missing_anomaly:
            note += f'，{missing_anomaly} 家没有这项记录'
        note += '；计数含已移出的记录。'
        if reason:
            note += f'其中 1 家列入原因“{reason}”'
            if created:
                note += f'（{created}）'
            note += '，移出信息没有给出。'
        rows.append(ctx.row(
            '经营异常计数', anomaly_positive, known=anomaly_known,
            scope=ctx.scope(ANOMALY), column='经营异常', note=note,
        ))

    if not rows:
        return None
    legal_counts = {
        label: _positive(ctx, LEGAL, source_field)
        for source_field, label in LEGAL_TOTALS
        if _known(ctx, LEGAL, source_field)
    }
    ranked = _ordered(legal_counts)
    finding_parts = []
    if ranked:
        part = f'法律记录查了 {len(legal_q)} 家，{len(legal_positive)} 家查到至少一类法律记录'
        top_label, top_members = ranked[0]
        low_label, low_members = ranked[-1]
        if len(ranked) > 1 and len(top_members) != len(low_members):
            part += f'：{top_label} {len(top_members)} 家，{low_label} {len(low_members)} 家'
        finding_parts.append(part)
    if anomaly_known:
        finding_parts.append(f'经营异常只有 {len(anomaly_known)} 家给出计数')
    finding = '；'.join(finding_parts) + '。'
    return panel(
        'operations-risk',
        '法律记录与经营异常',
        finding,
        rows=rows,
        sources=(
            *((LEGAL, source_field) for source_field, _ in LEGAL_TOTALS),
            (ANOMALY, 'anomalyCount'),
            (ANOMALY, 'anomalyList.createDate'),
            (ANOMALY, 'anomalyList.createReason'),
            (ANOMALY, 'anomalyList.removeDate'),
        ),
        period=f'法律总量是累计记录，不按报告期间截断；'
               f'每类明细最多 50 条；经营异常计数包含已移出的记录；取得日 {ctx.as_of}。',
        limit='历史列入不一定仍然异常；各类记录不能相加成案件数，也不是信用分或授信结论。'
              f'{len(legal_q) - len(legal_known)} 家没有法律数据、'
              f'{ctx.N - len(anomaly_known)} 家没有经营异常记录，不能当作 0；'
              '记录只作核实提示，不是风险排序。',
        display='table',
    )


def _optional_module_panels(ctx):
    """Field-level panels for routed modules when usable fields are present.

    A module with no usable field adds nothing. When a later routed report
    carries the exact fields below, the panel shows only positive field
    observations with units and limits; it never invents totals or a complete
    supply census.
    """
    panels = []
    for key, title, fields in OPTIONAL_MODULES:
        rows = []
        used = []
        found = []
        for product_id, source_field, label, note in fields:
            known = _known(ctx, product_id, source_field)
            scope = ctx.scope(product_id)
            if not known or not scope:
                continue
            rows.append(ctx.row(
                f'{label}有记录', known, known=known, scope=scope, column='记录',
                note=note,
            ))
            used.append((product_id, source_field))
            found.append(f'{label} {len(known)} 家')
        if not rows:
            continue
        panels.append(panel(
            key,
            title,
            f'这批客户的{title}记录：' + '、'.join(found) + '。',
            rows=rows,
            sources=tuple(used),
            period=f'各项记录的日期和单位不统一，具体见各行；取得日 {ctx.as_of}。',
            limit='这些只是已经看到的记录，不是完整清单；没有记录不等于 0；'
                  '单位、日期和统计范围见各行，不能把设备数、店铺数或贸易明细'
                  '当产能、销量或出口额。',
            display='table',
        ))
    return panels


def _social_year_series(ctx):
    """Bind year and pension values by the same source record, one value per year."""
    year_rows = {}
    value_rows = {}
    for subject_id, records in ctx.field(SOCIAL, 'year').items():
        for record in records:
            if record.get('status') not in ACTIVE:
                continue
            record_id = record.get('source_record_id')
            year = _year_value(record.get('raw_value'))
            if record_id and year:
                year_rows[(subject_id, record_id)] = year
    for subject_id, records in ctx.field(SOCIAL, 'oldAgeInsuranceNum').items():
        for record in records:
            if record.get('status') not in ACTIVE:
                continue
            record_id = record.get('source_record_id')
            number = _number(record.get('raw_value'))
            if record_id and number is not None:
                value_rows[(subject_id, record_id)] = number
    series = defaultdict(lambda: defaultdict(set))
    for (subject_id, record_id), year in year_rows.items():
        if (subject_id, record_id) in value_rows:
            series[subject_id][year].add(value_rows[(subject_id, record_id)])
    return {
        subject_id: {year: next(iter(values)) for year, values in years.items()
                     if len(values) == 1}
        for subject_id, years in series.items()
    }


def _consecutive_year_pairs(years):
    numeric = sorted({int(year) for year in years if year.isdigit()})
    return [(str(left), str(right)) for left, right in zip(numeric, numeric[1:])
            if right == left + 1]


def _page_limited_subjects(ctx, product_id, subjects):
    limited = set()
    for record in ctx.report.get('core_analysis', {}).get('coverage', []):
        if record.get('product_id') != product_id:
            continue
        subject_id = record.get('subject_id')
        if subject_id in subjects and 'page_limited' in (record.get('reason') or ''):
            limited.add(subject_id)
    return limited


def _history_panels(ctx):
    """Build a history panel only for a fixed-cohort, same-unit annual series.

    A snapshot with only one year, a cohort below two subjects, or page-limited
    coverage gets no panel. A valid snapshot needs two consecutive years for
    the same subjects, bound by the same source record and without page-limited
    coverage; missing subjects are reported on each side and are never filled
    with zero.
    """
    series = _social_year_series(ctx)
    scope = ctx.scope(SOCIAL)
    if not series or not scope:
        return []
    years = {year for subject in series.values() for year in subject}
    candidates = []
    for first, second in _consecutive_year_pairs(years):
        cohort = frozenset(
            subject_id for subject_id, values in series.items()
            if subject_id in scope and first in values and second in values
        )
        if len(cohort) < 2 or _page_limited_subjects(ctx, SOCIAL, cohort):
            continue
        candidates.append((len(cohort), first, second, cohort))
    if not candidates:
        return []

    _, first, second, cohort = max(candidates)
    known_first = frozenset(
        subject_id for subject_id, values in series.items()
        if subject_id in scope and first in values
    )
    known_second = frozenset(
        subject_id for subject_id, values in series.items()
        if subject_id in scope and second in values
    )
    both_positive = frozenset(
        subject_id for subject_id in cohort
        if series[subject_id][first] > 0 and series[subject_id][second] > 0
    )
    positive_to_zero = frozenset(
        subject_id for subject_id in cohort
        if series[subject_id][first] > 0 and series[subject_id][second] == 0
    )
    zero_to_positive = frozenset(
        subject_id for subject_id in cohort
        if series[subject_id][first] == 0 and series[subject_id][second] > 0
    )
    both_zero = frozenset(
        subject_id for subject_id in cohort
        if series[subject_id][first] == 0 and series[subject_id][second] == 0
    )
    only_first = known_first - cohort
    only_second = known_second - cohort

    rows = [
        ctx.row(f'{first} 与 {second} 两年都有养老险人数', cohort, known=cohort,
                scope=scope, column='同一批企业',
                note='只算两年都有记录的企业，没有补 0。'),
        ctx.row('两年均为正', both_positive, known=cohort, scope=scope,
                column='变化方向', note=f'这 {len(cohort)} 家里。'),
        ctx.row('由正转零', positive_to_zero, known=cohort, scope=scope,
                column='变化方向', note=f'这 {len(cohort)} 家里；0 是来源明确写的。'),
        ctx.row('由零转正', zero_to_positive, known=cohort, scope=scope,
                column='变化方向', note=f'这 {len(cohort)} 家里；0 是来源明确写的。'),
        ctx.row('两年均为 0', both_zero, known=cohort, scope=scope,
                column='变化方向', note=f'这 {len(cohort)} 家里；0 是来源明确写的。'),
        ctx.row(f'只有 {first}', only_first, known=known_first, scope=scope,
                column='只有一年', note='有前一年人数、没有后一年人数；没有补 0。'),
        ctx.row(f'只有 {second}', only_second, known=known_second, scope=scope,
                column='只有一年', note='有后一年人数、没有前一年人数；没有补 0。'),
    ]
    finding_parts = [f'{len(cohort)} 家企业在 {first} 和 {second} 年都有养老险人数']
    if both_positive:
        finding_parts.append(f'{len(both_positive)} 家两年均为正')
    if positive_to_zero or zero_to_positive:
        change_parts = []
        if positive_to_zero:
            change_parts.append(f'{len(positive_to_zero)} 家由正转零')
        if zero_to_positive:
            change_parts.append(f'{len(zero_to_positive)} 家由零转正')
        finding_parts.append('、'.join(change_parts))
    if both_zero:
        finding_parts.append(f'{len(both_zero)} 家两年均为 0')
    finding = '，'.join(finding_parts) + '。'
    missing_parts = []
    if only_first:
        missing_parts.append(f'{len(only_first)} 家只有 {first} 年')
    if only_second:
        missing_parts.append(f'{len(only_second)} 家只有 {second} 年')
    if missing_parts:
        finding += '、'.join(missing_parts) + '，没有补 0。'
    return [panel(
        'history-social-pension',
        f'养老保险人数：{first} 与 {second} 年对比',
        finding,
        rows=rows,
        sources=((SOCIAL, 'year'), (SOCIAL, 'oldAgeInsuranceNum')),
        period=f'社保年份 {first} 和 {second}；只比较两年都有记录的企业。',
        limit='只比较同一家企业、同一年份和同一条来源记录里的养老险人数；'
              '缺一年不补 0，也不推算缺失年份；某年只有部分分页记录时，不做这个专题。'
              '养老险是单一险种，不是员工总数。',
        display='table',
    )]


def operations(ctx):
    """Return (chapter-5 operating-mode panels, conditional history panels)."""
    mode_panels = []
    for build in (
        _scope_panel,
        _channel_panel,
        _projects_panel,
        _website_panel,
        _online_path_panel,
        _patents_panel,
        _people_panel,
        _risk_panel,
    ):
        result = build(ctx)
        if result is not None:
            mode_panels.append(result)
    mode_panels.extend(_optional_module_panels(ctx))
    return mode_panels, _history_panels(ctx)
