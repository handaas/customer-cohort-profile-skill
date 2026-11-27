"""Evidence for the plastics research edition of a frozen baseline report."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import re
from unicodedata import normalize

from portfolio_business_profiles import INTRO
from portfolio_business_terms import (
    CUE_BY_LABEL, ENGINEERING_PLASTIC, INJECTION_MOLDING, MODIFIED_PLASTIC,
    PLASTIC_PROCESSING,
)
from portfolio_facts import (
    FACE, INDUSTRY, PRODUCT, TAGS, PortfolioFacts, panel,
)

REGISTRY = (FACE, 'business')
BUSINESS_TAGS = (TAGS, 'businessTags')
PRODUCT_TAGS = (PRODUCT, 'tagNames')
INTRODUCTION = (INTRO, 'desc')
INDUSTRY_FIELDS = ((FACE, 'industry.secondIndustry'), (INDUSTRY, 'secondIndustry'))
MFG = '材料生产或加工'
SALE = '材料销售或批发'
ROLES = (MFG, SALE, PLASTIC_PROCESSING, INJECTION_MOLDING)

_MATERIALS = (
    ('PA（尼龙）', '尼龙 / PA', r'尼龙|聚酰胺|(?<![a-z])PA(?:66|610|612|6T|6|12|46|56|9T|10T)?(?![a-z0-9])'),
    ('PC', 'PC、ABS 与共混料', r'聚碳酸酯(?!型\s*TPU)|(?<![a-z])PC(?![a-z0-9])'),
    ('ABS', 'PC、ABS 与共混料', r'(?<![a-z])ABS(?![a-z0-9])'),
    ('PC/ABS', 'PC、ABS 与共混料', r'(?<![a-z])(?:PC\s*[/+＋-]\s*ABS|ABS\s*[/+＋-]\s*PC)(?![a-z0-9])'),
    ('PBT', '聚酯 / PBT、PET', r'聚对苯二甲酸丁二醇酯|(?<![a-z])PBT(?![a-z0-9])'),
    ('PET', '聚酯 / PBT、PET', r'聚对苯二甲酸乙二醇酯|(?<![a-z])PET(?![a-z0-9])'),
    ('PP', '聚烯烃 / PP、PE', r'聚丙烯|(?<![a-z])PP(?![a-z0-9])'),
    ('PE', '聚烯烃 / PP、PE', r'聚乙烯|(?<![a-z])(?:PE|HDPE|LDPE|LLDPE)(?![a-z0-9])'),
    ('LCP', 'LCP、PPS、PEEK', r'液晶聚合物|(?<![a-z])LCP(?![a-z0-9])'),
    ('PPS', 'LCP、PPS、PEEK', r'聚苯硫醚|(?<![a-z])PPS(?![a-z0-9])'),
    ('PEEK', 'LCP、PPS、PEEK', r'聚醚醚酮|(?<![a-z])PEEK(?![a-z0-9])'),
    ('POM', '聚甲醛 / POM', r'聚甲醛|(?<![a-z])POM(?![a-z0-9])'),
)
_ATOMS = {name: re.compile(expr, re.I) for name, _, expr in _MATERIALS}
_FAMILY = {name: family for name, family, _ in _MATERIALS}
_PROPERTIES = {
    '阻燃': re.compile(r'阻燃|难燃|防火'),
    '玻纤增强': re.compile(r'玻纤|加纤|加玻|(?<![a-z])GF(?![a-z])', re.I),
    '耐热': re.compile(r'耐热|耐高温'),
    '增韧': re.compile(r'增韧|耐冲击|抗冲'),
    '导电或抗静电': re.compile(r'导电|抗静电'),
}
_ADDITIVE = re.compile(r'阻燃剂|相容剂|增韧剂|增容剂|抗氧剂|滑石|填料|色母(?:粒|料)|助剂|添加剂')
_NEGATION = re.compile(r'^\s*(?:不含|不涉及|不从事|禁止|不得|除外)')
_QUALIFIER = re.compile(r'\([^()]*\)')
_CLAUSE = re.compile(r'[。；;\n]')
_MATERIAL = (
    r'(?:工程(?:塑料|塑胶)(?:及合成树脂|(?!及合成树脂))|改性(?:工程)?(?:塑料|塑胶)'
    r'|(?:塑料|塑胶)(?:原料|颗粒|粒子))'
    r'(?!(?:用|级)?(?:助剂|添加剂|滑石|填料)|制品|零件|模具|薄膜|板材)'
)
_ACTION = r'(?:生产|制造|加工|销售|经销|批发|零售|产销)'
_ACTIONS = rf'{_ACTION}(?:\s*[,、和及/]\s*{_ACTION}|{_ACTION})*'
_AFTER = re.compile(
    rf'{_MATERIAL}\s*的?\s*(?P<actions>{_ACTIONS})(?=$|[\s,、/。:])'
)
_BEFORE = re.compile(rf'(?P<actions>{_ACTIONS})\s*{_MATERIAL}')
_RESTRICTION = re.compile(r'[,，、]\s*(?=不含|不涉及|不从事|禁止|不得|除外)')
_MANUFACTURE = re.compile('生产|制造|加工|产销')
_SALES = re.compile('销售|经销|批发|零售|产销')


def _words(value):
    return [value] if isinstance(value, str) else value if isinstance(value, list) else []


def _observations(ctx, source, status='observed'):
    for sid, records in ctx.field(*source).items():
        for record in records:
            if record.get('status') == status and record.get('evidence_id'):
                yield sid, record['evidence_id'], record.get('raw_value')


def _put(group, sid, eid, quote=''):
    group.setdefault(sid, {}).setdefault(eid, quote)


def _join(*groups):
    if not groups:
        return {}
    ids = set(groups[0]).intersection(*groups[1:])
    return {sid: {eid: quote for g in groups for eid, quote in g[sid].items()} for sid in ids}


def _combine(*groups):
    result = {}
    for group in groups:
        for sid, refs in group.items():
            result.setdefault(sid, {}).update(refs)
    return result


class MaterialsStudy:
    """An index of positive statements. Absence never becomes a business label."""

    def __init__(self, report):
        self.ctx = PortfolioFacts(report)
        self.records = {e['evidence_id']: e for e in report['core_analysis']['evidence'] if e.get('evidence_id')}
        self.offer = report['core_analysis']['offer_roster']
        self.atoms = defaultdict(dict)
        self.roles = defaultdict(dict)
        self.atoms_by_subject = defaultdict(set)
        self.families = defaultdict(dict)
        self.properties = defaultdict(dict)
        for source in (REGISTRY, BUSINESS_TAGS, PRODUCT_TAGS):
            for sid, eid, value in _observations(self.ctx, source):
                for word in _words(value):
                    if not isinstance(word, str) or not word.strip():
                        continue
                    clean = normalize('NFKC', word).strip()
                    self._read_roles(sid, eid, clean)
                    if source != REGISTRY:
                        self._read_material(sid, eid, word, clean)
        self.offer_rows = {}
        for row in self.offer['rows']:
            group = {}
            for eid in row['evidence_ids']:
                record = self.records[eid]
                sid = record.get('subject_id') or record.get('entity_id')
                _put(group, sid, eid, row.get('feature', row['label']))
            self.offer_rows[row.get('feature', row['label'])] = group
        for role in ROLES[2:]:
            self.roles[role] = self.offer_rows.get(role, {})

    def _read_material(self, sid, eid, word, clean):
        if _ADDITIVE.search(clean) or _NEGATION.search(clean):
            return
        blend = _ATOMS['PC/ABS']
        properties = [key for key, pattern in _PROPERTIES.items() if pattern.search(clean)]
        without_blend = blend.sub('', clean)
        for atom, pattern in _ATOMS.items():
            if not pattern.search(without_blend if atom in ('PC', 'ABS') else clean):
                continue
            family = _FAMILY[atom]
            _put(self.atoms[atom], sid, eid, word)
            _put(self.families[family], sid, eid, word)
            self.atoms_by_subject[sid].add(atom)
            for prop in properties:
                _put(self.properties[family, prop], sid, eid, word)

    def _read_roles(self, sid, eid, text):
        for part in _CLAUSE.split(_QUALIFIER.sub('', text)):
            asserted = _RESTRICTION.split(part, maxsplit=1)[0]
            if _NEGATION.search(asserted):
                continue
            for pattern in (_AFTER, _BEFORE):
                for match in pattern.finditer(asserted):
                    phrase, action = match.group(), match['actions']
                    if _MANUFACTURE.search(action):
                        _put(self.roles[MFG], sid, eid, phrase)
                    if _SALES.search(action):
                        _put(self.roles[SALE], sid, eid, phrase)

    def coverage(self, source, status='observed'):
        group = {}
        for sid, eid, val in _observations(self.ctx, source, status):
            if status != 'observed' or any(isinstance(w, str) and w.strip() for w in _words(val)):
                _put(group, sid, eid)
        return group

    def row(self, label, group, *, column='', note='', coverage=False):
        ids = sorted({eid for refs in group.values() for eid in refs})
        known = self.ctx.ids if coverage else None
        return (self.ctx.row(label, group, column=column, note=note, known=known)
                | {'evidence_ids': ids})

    def panel(self, key, title, finding, rows, *, limit, display='text', **extra):
        sources = sorted({(self.records[eid]['product_id'], self.records[eid]['source_field'])
                          for row in rows for eid in row['evidence_ids']})
        return panel(key, title, finding, rows=rows, sources=sources, period=self.ctx.as_of,
                     limit=limit, display=display) | extra

    def cross_cells(self):
        return {(f, role): joint for f, group in self.families.items() for role in ROLES[:3]
                if (joint := _join(group, self.roles[role]))}

    def company_rows(self):
        """Keep positive records per company, apart from its frozen profile."""
        rows = {sid: dict(materials=[], operations=[], offer_fit=[], evidence_ids=[])
                for sid in sorted(self.ctx.ids)}
        for key, groups in (
            ('materials', sorted(self.atoms.items())),
            ('operations', ((role, self.roles[role]) for role in ROLES)),
            ('offer_fit', ((role, self.offer_rows.get(role, {}))
                           for role in (MODIFIED_PLASTIC, ENGINEERING_PLASTIC))),
        ):
            for label, group in groups:
                for sid, refs in group.items():
                    rows[sid][key].append(label)
                    rows[sid]['evidence_ids'].extend(refs)
        for row in rows.values():
            row['evidence_ids'] = list(dict.fromkeys(row['evidence_ids']))
        return rows

    def injection_quotes(self, sid):
        pattern = CUE_BY_LABEL[INJECTION_MOLDING].pattern
        evidence = self.roles[INJECTION_MOLDING].get(sid, {})
        return list(dict.fromkeys(word for eid in evidence
                                  if self.records[eid]['source_field'] in {'businessTags', 'tagNames'}
                                  for word in _words(self.records[eid]['raw_value'])
                                  if isinstance(word, str) and pattern.search(word.strip())))

    def _sector(self, sid):
        return self.ctx.profiles[sid].get('industry_l2') or ''

    def _name(self, sid):
        return self.ctx.profiles[sid].get('enterprise_name') or sid

    def _industry_record(self, group):
        result = {}
        for product, field in INDUSTRY_FIELDS:
            for sid, records in self.ctx.field(product, field).items():
                if sid not in group:
                    continue
                for record in records:
                    if record.get('status') == 'observed' and record.get('raw_value') == self._sector(sid):
                        _put(result, sid, record['evidence_id'], self._sector(sid))
        return result

    def cases(self):
        """Choose a repeatable concrete signature, not a nearest-neighbour score."""
        buckets = defaultdict(set)
        for sid, atoms in self.atoms_by_subject.items():
            if not self._sector(sid):
                continue
            for a, b in combinations(sorted(atoms), 2):
                if _FAMILY[a] == _FAMILY[b]:
                    continue
                for role in ROLES[:3]:
                    if sid in self.roles[role]:
                        buckets[a, b, role].add(sid)
        ranked = [(key, ids, len({self._sector(s) for s in ids})) for key, ids in buckets.items()]
        if not (cross := [item for item in ranked if item[2] > 1]):
            return None
        (a, b, role), ids, sectors = min(cross, key=lambda x: (-len(x[1]), -x[2], x[0]))
        combo = _join(self.atoms[a], self.atoms[b], self.roles[role])
        group = _combine({sid: combo[sid] for sid in ids}, self._industry_record(ids))
        ordered = sorted(ids, key=self._name)
        left = ordered[0]
        right = next(sid for sid in ordered if self._sector(sid) != self._sector(left))
        named = []
        for sid in (left, right):
            texts = [next(iter(item[sid].values())) for item in (self.atoms[a], self.atoms[b], self.roles[role])]
            named.append((sid, '、'.join(dict.fromkeys(texts))))
        controls = [sid for sid, atoms in self.atoms_by_subject.items() if sid not in ids
                    and self._sector(sid) == self._sector(left) and {a, b}.isdisjoint(atoms)
                    and any(sid in self.roles[k] for k in ROLES[:3])]
        contrast = None
        if controls:
            sid = min(controls, key=lambda s: (s in self.roles[role], self._name(s)))
            atom = min(self.atoms_by_subject[sid])
            other_role = next(k for k in ROLES[:3] if sid in self.roles[k])
            contrast = (left, sid, atom, other_role,
                        _combine({left: group[left]}, {sid: self.atoms[atom][sid] | self.roles[other_role][sid]},
                                 self._industry_record({sid})))
        return (a, b, role), sectors, group, named, contrast

    def name(self, sid):
        return self._name(sid)

    def sector(self, sid):
        return self._sector(sid)
