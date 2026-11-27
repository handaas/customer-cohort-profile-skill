"""One frozen roster, field evidence indexed by subject, and auditable chart cells."""
from __future__ import annotations

from collections import defaultdict

from analysis import _calendar_age, _full_calendar_date, _labels_from_record
from baseline_values import basic_value, headcount_band, normalize_base_profiles
from common import ROUTES, SkillError

FACE = '66dbccbec7a7e3460f5e613f'
TAGS = '669e531ce1fd7bff82321d8d'
SIZE = '67f395f086f49583db6a7939'
INDUSTRY = '669fabd89dc832f54db93e56'
PRODUCT = '66c33eff3c0917a9a02feb6f'


def panel(key, title, finding, *, rows=(), sources=(), period='', limit='', interpretation='', display='text'):
    return dict(key=key, title=title, finding=finding, rows=list(rows),
                sources=[{'product_id': pid, 'source_field': field} for pid, field in dict.fromkeys(sources)],
                period=period, limit=limit, interpretation=interpretation, display=display)


class PortfolioFacts:
    def __init__(self, report, *, include_archived=False):
        self.report = report
        subject, core = report['subject'], report['core_analysis']
        self.as_of = subject.get('as_of') or report['data_source'].get('as_of') or ''
        self.business, self.goal = subject.get('business') or '', subject.get('goal') or ''
        self.period = subject.get('period') or ''
        raw_profiles = core.get('profiles', [])
        self.profiles = {}
        for profile in raw_profiles:
            sid = profile.get('subject_id')
            if not sid or sid in self.profiles:
                raise SkillError('冻结报告的企业主键缺失或重复，不能按企业计数。')
            # Documented public columns only. In particular no legacy collection groups or local columns.
            self.profiles[sid] = {k: profile[k] for k in (
                'subject_id', 'enterprise_name', 'social_credit_code', 'source_row_ids', 'resolution_status',
                'duplicate_row_count', 'evidence_ids', 'evidence_count', 'evidence_ids_truncated', 'as_of',
            ) if k in profile}
        self.ids = frozenset(self.profiles)
        self.N = len(self.ids)
        if subject.get('enterprise_count') != self.N:
            raise SkillError('冻结报告的确权企业数与一企一行的主体清单不符。')
        self._scope, self._queried, self._covered = (defaultdict(set) for _ in range(3))
        unavailable = defaultdict(set)
        for pid, route in ROUTES.items():
            if route['topic'] == 'base':
                self._scope[pid].update(self.ids)
        for choice in core.get('confirmed_scope', {}).get('selections', []):
            for pid in choice.get('product_ids', []):
                self._scope[pid].update(self.ids.intersection(choice.get('subject_ids', [])))
        for record in core.get('coverage', []):
            sid, pid, state = record.get('subject_id'), record.get('product_id'), record.get('state')
            if sid not in self.ids or not pid:
                continue
            if state == 'not_applicable':
                unavailable[pid].add(sid)
            elif state in ('covered', 'empty', 'error'):
                # An archived combined freeze may contain earlier authorized queries on a
                # different subset. Reuse only recorded attempts, never the rest of the list.
                # Direct publication of a new confirmation keeps its own narrower scope.
                if include_archived or ROUTES.get(pid, {}).get('topic') == 'supplement':
                    self._scope[pid].add(sid)
                if sid in self._scope[pid]:
                    self._queried[pid].add(sid)
                    if state == 'covered':
                        self._covered[pid].add(sid)
        for pid, ids in unavailable.items():
            for ledger in (self._scope, self._queried, self._covered):
                ledger[pid].difference_update(ids)
        self._fields = defaultdict(lambda: defaultdict(list))
        for record in core.get('evidence', []):
            sid = record.get('subject_id') or record.get('entity_id')
            pid, field = record.get('product_id'), record.get('source_field')
            if field and sid in self._scope.get(pid, ()):
                self._fields[pid, field][sid].append(record)
        self._normalize_profiles()

    def field(self, product_id, source_field):
        return self._fields.get((product_id, source_field), {})

    def scope(self, pid):
        return self._scope.get(pid, frozenset())

    def queried(self, pid):
        return self._queried.get(pid, frozenset())

    def covered(self, pid):
        return self._covered.get(pid, frozenset())

    def boolean_union(self, pid, fields):
        """Return (true, explicitly false): one true decides OR; false needs every field."""
        positive = set()
        all_false = None
        for field in fields:
            negative = set()
            for sid, records in self.field(pid, field).items():
                states = {r['raw_value'] for r in records if r.get('status') in ('observed', 'zero')
                          and isinstance(r.get('raw_value'), bool)}
                if states == {True}:
                    positive.add(sid)
                elif states == {False}:
                    negative.add(sid)
            all_false = negative if all_false is None else all_false & negative
        return positive, (all_false or set()) - positive

    def _normalize_profiles(self):
        fields = {'industry_l1': 'industry.firstIndustry', 'industry_l2': 'industry.secondIndustry',
                  'industry_l3': 'industry.thirdIndustry', 'industry_l4': 'industry.fourthIndustry',
                  'province': 'addressValue.province', 'city': 'addressValue.city',
                  'district': 'addressValue.district', 'found_time': 'foundTime',
                  'oper_status': 'operStatus', 'enterprise_type': 'enterpriseType', 'business_scope': 'business'}
        cutoff = _full_calendar_date(self.as_of)
        for sid, profile in self.profiles.items():
            def value(pid, field, normalize):
                # Conflicting same-field values cannot silently become a category via row order.
                values = {v for row in self.field(pid, field).get(sid, ())
                          if row.get('status') == 'observed' and (v := normalize(row.get('raw_value')))}
                return values.pop() if len(values) == 1 else ''

            for key, field in fields.items():
                profile[key] = value(FACE, field, lambda v: basic_value(key, v))
                if key.startswith('industry_l') and not profile[key]:
                    leaf = field.rsplit('.', 1)[-1]
                    profile[key] = value(INDUSTRY, leaf, lambda v: basic_value(key, v))
                    if profile[key]:
                        profile[key + '_source'] = INDUSTRY
                elif key.startswith('industry_l'):
                    profile[key + '_source'] = FACE
            profile['industry'] = profile['industry_l2']
            profile['size'] = value(SIZE, 'enterpriseSize', lambda v: basic_value('size', v))
            profile['size_source'] = '企业指标.enterpriseSize' if profile['size'] else ''
            profile['headcount_band'] = value(FACE, 'calEnterpriseScale', headcount_band)
            terms, sources, partial = {}, [], False
            for pid, field, label in ((TAGS, 'businessTags', '企业标签:businessTags'),
                                      (PRODUCT, 'tagNames', '企业产品标签:tagNames')):
                for record in self.field(pid, field).get(sid, ()):
                    if record.get('status') not in ('observed', 'truncated'):
                        continue
                    words, complete = _labels_from_record(record, limit=2**31 - 1)
                    if words:
                        sources.append(label)
                        terms.update(dict.fromkeys(words))
                    partial |= not complete or record['status'] == 'truncated'
            profile.update(keywords=list(terms), keyword_sources=list(dict.fromkeys(sources)),
                           keywords_complete=bool(terms) and not partial, keywords_truncated=partial)
            roles = {term for record in self.field(TAGS, 'enterpriseClassification').get(sid, ())
                     if record.get('status') in ('observed', 'truncated') for term in _labels_from_record(record)[0]}
            profile['enterprise_classification'] = '、'.join(sorted(roles))
            founded = _full_calendar_date(profile['found_time'])
            profile['age_years'] = _calendar_age(cutoff, founded) if cutoff and founded else None
        normalize_base_profiles(self.profiles.values())

    def row(self, label, members, *, known=None, scope=None, column='', note=''):
        hits = frozenset(members)
        applicable = self.ids if scope is None else frozenset(scope)
        determinate = None if known is None else frozenset(known)
        if not (hits <= (applicable if determinate is None else determinate) <= applicable <= self.ids):
            raise SkillError('报告格的命中、可判与适用主体不相容：' + str(label))
        result = dict(label=label, column=column, note=note, N=self.N, A=len(applicable),
                      K=None if determinate is None else len(determinate), H=len(hits),
                      subject_ids=sorted(hits), known_ids=None if determinate is None else sorted(determinate))
        if applicable != self.ids:
            result['scope_ids'] = sorted(applicable)
        return result
