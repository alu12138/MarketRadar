"""MarketRadar keyword heat monitoring (GPL-3.0, same as the project).
Only counts and hashed identifiers are persisted; no credentials or articles.
"""
import hashlib
import json
import os
import re
import statistics
import unicodedata
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

CST = timezone(timedelta(hours=8))
HOUR = 3600
DAY = 24 * HOUR
STATE_VERSION = 1


def fingerprint(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]


def title_key(title):
    return ''.join(c for c in unicodedata.normalize('NFKC', title).casefold() if c.isalnum())


def url_key(url):
    if not url:
        return ''
    try:
        u = urlsplit(url)
        if not u.netloc:
            return ''
        query = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                       if not k.lower().startswith('utm_') and k.lower() not in {'fbclid', 'gclid'})
        return urlunsplit(('https', u.netloc.lower(), u.path.rstrip('/'), urlencode(query), ''))
    except ValueError:
        return ''


def empty_state():
    return {'version': STATE_VERSION, 'last': 0, 'seen': {}, 'samples': [], 'alerts': {}, 'daily': ''}


def collect(stats, rss_stats):
    groups = {}
    for is_rss, data in ((False, stats), (True, rss_stats)):
        for stat in data or []:
            word = stat.get('word', '')
            if not word:
                continue
            for item in stat.get('titles', []):
                title = str(item.get('title') or '').strip()
                headline = title.rsplit(' - ', 1)[0] if is_rss else title
                if not re.search(r'[\u3400-\u9fff]', headline):
                    continue
                key = title_key(headline)
                if not key:
                    continue
                keys = ['t:' + fingerprint(key)]
                url = url_key(item.get('url') or item.get('mobileUrl') or '')
                if url:
                    keys.append('u:' + fingerprint(url))
                # RSS keyword feeds can overlap and are not independent platforms.
                channel = 'RSS' if is_rss else str(item.get('source_name') or '热榜')
                groups.setdefault(word, []).append((keys, channel, headline))
    return groups


def evaluate(state, stats, rss_stats, configured_groups, now, complete=True):
    """Returns a state and unsent messages. Caller persists after delivery attempt."""
    last = state['last']
    elapsed = now - last if last else 0
    if last and elapsed < HOUR / 2:
        return state, [], '间隔不足30分钟，跳过重复统计'
    if not complete:
        return state, [], '数据源覆盖不足，跳过本轮热度统计'
    current = collect(stats, rss_stats)
    names = sorted(set(configured_groups) | set(current))
    # Start and recovery runs seed seen fingerprints instead of treating old headlines as new.
    valid = bool(last and HOUR / 2 <= elapsed <= 2.5 * HOUR)
    samples = [s for s in state['samples'] if s['time'] >= now - 30 * DAY]
    seen = {g: {k: t for k, t in keys.items() if t >= now - 7 * DAY}
            for g, keys in state['seen'].items() if g in names}
    counts, sources, policy = {}, {}, {}
    for name in names:
        known = seen.setdefault(name, {})
        fresh_keys = set()
        new_channels = set()
        n = 0
        for keys, channel, headline in current.get(name, []):
            if fresh_keys.intersection(keys):
                new_channels.add(channel)
                fresh_keys.update(keys)
            elif not any(k in known for k in keys):
                n += 1
                fresh_keys.update(keys)
                new_channels.add(channel)
                if (name == '中国光刻机' and re.search(r'法案|出口管制|出口限制|制裁', headline)
                        and re.search(r'通过|签署|生效|出台|公布|发布|征求意见', headline)):
                    policy.setdefault(name, []).append(headline[:160])
            for k in keys:
                known[k] = now
        counts[name] = n if valid else 0
        sources[name] = len(new_channels) if valid else 0
    alerts = {g: a for g, a in state['alerts'].items() if g in names and a['time'] >= now - DAY}
    messages, marks = [], {}
    if valid:
        for name in names:
            history = [s['rates'][name] for s in samples if s['time'] >= now - DAY
                       and s.get('valid') and name in s.get('rates', {})]
            if len(history) < 6:
                continue
            rate = counts[name] * HOUR / elapsed
            baseline = statistics.mean(history)
            ratio = rate / max(baseline, 1.0)
            level = (3 if ratio >= 5 and rate >= 20 and sources[name] >= 3 else
                     2 if ratio >= 3 and rate >= 10 and sources[name] >= 2 else
                     1 if ratio >= 2 and rate >= 5 else 0)
            previous = alerts.get(name, {'time': 0, 'level': 0})
            if level and (now - previous['time'] >= 6 * HOUR or level > previous['level']):
                label = {1: '黄色·升温', 2: '橙色·异动', 3: '红色·爆发'}[level]
                messages.append(f'【{label}】{name}\n新增去重 {counts[name]} 条（{elapsed / HOUR:.1f}小时），折算 {rate:.1f} 条/小时\n过去24小时有效样本均值 {baseline:.1f} 条/小时，热度 {ratio:.1f} 倍（基准下限1）\n覆盖采集渠道 {sources[name]} 个（RSS合计为1个）')
                marks[name] = {'time': now, 'level': level}
        for name, headlines in policy.items():
            messages.append('【重大政策线索·待核实】' + name + '\n' + '\n'.join('• ' + t for t in headlines[:3]) + '\n请查原始公告/法案，不代表已确认通过。')
    rates = {g: round(n * HOUR / elapsed, 3) for g, n in counts.items()} if valid else {}
    samples.append({'time': now, 'valid': valid, 'counts': counts, 'rates': rates, 'seconds': elapsed if valid else 0})
    day = lambda t: datetime.fromtimestamp(t, CST).date().isoformat()
    yesterday = day(now - DAY)
    prior = [s for s in samples if s['valid'] and day(s['time']) == yesterday]
    digest = ''
    if prior and state.get('daily') != yesterday:
        totals = {}
        for sample in prior:
            for g, n in sample['counts'].items():
                totals[g] = totals.get(g, 0) + n
        ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
        hours = sum(s['seconds'] for s in prior) / HOUR
        messages.append(f'【昨日关键词热度排行】{yesterday}\n有效采集覆盖约 {hours:.1f} 小时；按采集发现时间统计\n' + '\n'.join(f'{i}. {g}：{n}条' for i, (g, n) in enumerate(ranked[:10], 1)))
        digest = yesterday
    state.update(last=now, seen=seen, samples=samples, alerts=alerts)
    return state, (messages, marks, digest), '有效统计' if valid else '首次或间隔过长：仅建立去重基线'


def send(text):
    import requests
    urls = [u.strip() for u in os.environ.get('FEISHU_WEBHOOK_URL', '').split(';') if u.strip()]
    if not urls:
        print('[热度] 未配置飞书Webhook，未发送预警')
        return False
    success = True
    for url in urls:
        try:
            # Pure text message avoids rendering markup from untrusted news titles.
            r = requests.post(url, json={'msg_type': 'text', 'content': {'text': text}}, timeout=20)
            data = r.json()
            if r.status_code != 200 or not (data.get('code') == 0 or data.get('StatusCode') == 0):
                success = False
        except Exception:
            success = False  # Exception details may include the secret webhook URL.
    print('[热度] 飞书预警/日报发送' + ('成功' if success else '失败'))
    return success


def run_heat_monitor(stats, rss_stats, configured_groups, failed_count, platform_total, rss_failed, rss_total):
    path = os.environ.get('MARKET_RADAR_HEAT_STATE')
    if not path:
        return
    try:
        f = Path(path)
        if f.exists():
            state = json.loads(f.read_text(encoding='utf-8'))
            if state.get('version') != STATE_VERSION:
                raise ValueError('unknown state version')
        else:
            state = empty_state()
        now = int(datetime.now(timezone.utc).timestamp())
        complete = (platform_total + rss_total > 0 and
                    (platform_total - failed_count + rss_total - rss_failed) / (platform_total + rss_total) >= 0.75)
        print(f'[热度] 来源覆盖 {platform_total + rss_total - failed_count - rss_failed}/{platform_total + rss_total}，'
              f'距上次统计 {(now - state["last"]) // 60 if state["last"] else 0} 分钟')
        state, result, status = evaluate(state, stats, rss_stats, configured_groups, now, complete)
        if not result:
            print('[热度] ' + status)
            return
        messages, marks, digest = result
        state.pop('heat_delivery_failed', None)
        if messages and send('\n\n'.join(messages) + '\n\n热度仅代表资讯变化，不构成买卖建议。'):
            state['alerts'].update(marks)
            if digest:
                state['daily'] = digest
        elif messages:
            state['heat_delivery_failed'] = True
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix('.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        tmp.replace(f)
        print(f'[热度] {status}；历史样本 {len(state["samples"])}；本轮待通知 {len(messages)} 项')
    except Exception as exc:
        print(f'[热度] 统计异常（{type(exc).__name__}），不影响原新闻推送')
