import unittest
from trendradar.market_heat import empty_state, evaluate, HOUR, DAY

NAME='中国光刻机'
T=1798502400

def stats(items):
    return [{'word': NAME, 'titles': [{'title': title, 'source_name': source, 'url': url}
                                     for title,source,url in items]}]

class HeatTests(unittest.TestCase):
    def test_seed_and_repeat(self):
        s, r, _ = evaluate(empty_state(), stats([('光刻机旧闻','微博','https://example.com/a')]), [], [NAME], T)
        self.assertFalse(r[0])
        self.assertFalse(s['samples'][-1]['valid'])
        s, r, _ = evaluate(s, stats([('光刻机旧闻','微博','https://example.com/a?utm_source=x')]), [], [NAME], T+HOUR)
        self.assertEqual(s['samples'][-1]['counts'][NAME], 0)
        self.assertFalse(any('【黄色' in x for x in r[0]))
    def test_warmup_spike_cooldown_and_rss_dedup(self):
        s=empty_state()
        for i in range(7):
            s, r, _ = evaluate(s, stats([(f'光刻机资讯{i}','微博','')]), [], [NAME], T+i*HOUR)
        headlines=[(f'光刻机新讯{i}', ['微博','百度','知乎'][i%3], '') for i in range(25)]
        s,r,_=evaluate(s,stats(headlines),stats([('光刻机新讯0 - 媒体','关键词中文','')]),[NAME],T+7*HOUR)
        self.assertEqual(s['samples'][-1]['counts'][NAME],25)
        self.assertTrue(any('红色' in x for x in r[0]))
        s['alerts'].update(r[1])
        s,r,_=evaluate(s,stats([(f'光刻机下一轮{i}', ['微博','百度','知乎'][i%3],'') for i in range(50)]),[],[NAME],T+8*HOUR)
        self.assertFalse(any('爆发' in x for x in r[0]))
    def test_english_partial_gap(self):
        s,_,_=evaluate(empty_state(),[],[],[NAME],T)
        s,r,_=evaluate(s,stats([('English title','X','')]),[],[NAME],T+HOUR)
        self.assertEqual(s['samples'][-1]['counts'][NAME],0)
        t=s['last']
        s,r,_=evaluate(s,stats([('光刻机新闻','微博','')]),[],[NAME],T+2*HOUR,False)
        self.assertEqual(s['last'],t)
        s,r,_=evaluate(s,stats([('光刻机新闻','微博','')]),[],[NAME],T+6*HOUR)
        self.assertFalse(s['samples'][-1]['valid'])
    def test_policy_and_retention(self):
        s,_,_=evaluate(empty_state(),[],[],[NAME],T)
        s,r,_=evaluate(s,stats([('光刻机出口管制法案通过','百度','')]),[],[NAME],T+HOUR)
        self.assertTrue(any('政策线索' in x for x in r[0]))
        s,r,_=evaluate(s,[],[],[NAME],T+32*DAY)
        self.assertEqual(len(s['samples']),1)
        self.assertEqual(s['seen'][NAME],{})
    def test_daily_digest(self):
        s,_,_=evaluate(empty_state(),[],[],[NAME],T)
        s,_,_=evaluate(s,stats([('光刻机新闻','微博','')]),[],[NAME],T+HOUR)
        s,r,_=evaluate(s,[],[],[NAME],T+DAY)
        self.assertTrue(any('昨日关键词热度排行' in x for x in r[0]))

if __name__ == '__main__': unittest.main()
