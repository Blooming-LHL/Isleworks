"""Read-only decision/request cost attribution; never returns prompt contents."""
from __future__ import annotations
import json
from collections import Counter

TOKEN_FIELDS = ('prompt_tokens', 'completion_tokens', 'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _input_shape(call):
    text = call.get('input') or ''
    if not isinstance(text, str): return {}, False
    try:
        value, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return {}, False
    if not isinstance(value, dict): return {}, False
    # Sizes, not original content, go to the observer.
    sizes = {k: len(json.dumps(v, ensure_ascii=False, separators=(',', ':')))
             for k, v in value.items()}
    return sizes, 'risk_feedback' in value


def call_details(call):
    usage = call.get('usage') or {}
    counts = {key: _number(usage.get(key)) for key in TOKEN_FIELDS}
    sizes, risk = _input_shape(call)
    retry = call.get('retry', 0)
    category = 'risk_correction' if risk and retry else 'correction' if retry else 'risk_reassessment' if risk else 'initial'
    complete = counts['prompt_tokens'] is not None and counts['completion_tokens'] is not None
    return {'call_id': call['id'], 'attempt': call.get('attempt'), 'retry': retry,
            'category': category, 'status': call.get('status', 'unknown'),
            **counts, 'total_tokens': counts['prompt_tokens'] + counts['completion_tokens'] if complete else None,
            'known_total_tokens': sum(counts[key] or 0 for key in ('prompt_tokens', 'completion_tokens')),
            'usage_complete': complete,
            'error_code': (call.get('error_detail') or {}).get('code'),
            'input_characters': len(call.get('input') or ''),
            'system_characters': len(call.get('system') or ''),
            'largest_input_fields': [{'field': key, 'characters': size} for key, size in sorted(sizes.items(), key=lambda x: (-x[1], x[0]))[:6]]}


def decision_token_details(calls, decisions=(), *, resident=None, day=None, phase=None, page=1, limit=25):
    if type(page) is not int or page < 1 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('page must be positive and limit must be 1-100')
    if day is not None and (type(day) is not int or day < 1):
        raise ValueError('day must be a positive integer')
    groups = {}
    def group(key):
        return groups.setdefault(key, {'day': key[0], 'resident_id': key[1], 'phase': key[2],
                                      'source': 'uncommitted', 'decision_status': 'uncommitted', 'calls': []})
    for row in decisions:
        key = (row['day'], row['resident_id'], row['phase'])
        entry = group(key)
        entry['decision_status'] = row['status']
        details = row.get('decision', {}).get('details', {})
        entry['source'] = details.get('source', {'model':'model_new','reused':'model_reused','degraded':'fallback'}.get(row['status'],row['status']))
        entry['replan_reason'] = details.get('replan_reason')
        entry['source_decision'] = details.get('source_decision')
    review = Counter()
    for call in calls:
        if call.get('purpose') != 'decision':
            if call.get('purpose') == 'review':
                review['calls'] += 1
                for k in ('prompt_tokens', 'completion_tokens'):
                    review[k] += _number((call.get('usage') or {}).get(k)) or 0
            continue
        key = (call.get('day'), call.get('resident_id') or 'unknown', call.get('phase') or 'legacy')
        group(key)['calls'].append(call_details(call))
    residents = sorted({key[1] for key in groups})
    phases = sorted({key[2] for key in groups})
    days = sorted({key[0] for key in groups if type(key[0]) is int})
    rows = []
    for key, row in groups.items():
        if resident is not None and key[1] != resident: continue
        if day is not None and key[0] != day: continue
        if phase is not None and key[2] != phase: continue
        items = row['calls']
        row['call_count'] = len(items)
        row['missing_usage_calls'] = sum(not c['usage_complete'] for c in items)
        row['known_total_tokens'] = sum(c['known_total_tokens'] for c in items)
        row['total_tokens'] = row['known_total_tokens'] if not row['missing_usage_calls'] else None
        row['successful_calls'] = sum(c['status'] == 'completed' for c in items)
        row['failed_calls'] = sum(c['status'] == 'error' for c in items)
        for name in TOKEN_FIELDS: row[name] = sum(c[name] or 0 for c in items)
        row['category_tokens'] = dict(Counter({name: sum(c['known_total_tokens'] for c in items if c['category'] == name)
                                   for name in sorted({c['category'] for c in items})}))
        rows.append(row)
    rows.sort(key=lambda r: (-r['known_total_tokens'], r['day'] if type(r['day']) is int else -1, r['resident_id'], r['phase']))
    summary = {'decision_count':len(rows), 'call_count':sum(r['call_count'] for r in rows),
               'known_total_tokens':sum(r['known_total_tokens'] for r in rows),
               'missing_usage_calls':sum(r['missing_usage_calls'] for r in rows),
               'zero_call_decisions':sum(r['call_count']==0 for r in rows)}
    summary['highest_known_decision'] = {k:rows[0][k] for k in ('day','resident_id','phase','known_total_tokens')} if rows else None
    start=(page-1)*limit
    return {'summary':summary, 'rows':rows[start:start+limit], 'page':page, 'limit':limit,
            'total':len(rows), 'has_more':start+limit<len(rows),
            'filters':{'residents':residents,'days':days,'phases':phases}, 'review_usage':dict(review),
            'sort':'known_total_tokens_desc',
            'note':'同一居民、同一天、同一阶段为一次决策；包含首次、纠错和风险复议。缺失用量仅展示已知下限；缓存命中已包含在输入中，不重复相加。字符大小不是 token 归因。'}
