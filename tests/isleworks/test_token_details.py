import json
import tempfile
import threading
import unittest
from pathlib import Path
from isleworks.analysis.token_details import decision_token_details
from isleworks.domain import ScenarioConfig
from isleworks.runner import Runner
from isleworks.storage import Store


def call(id, *, phase='labor', day=1, resident='r1', prompt=100, output=10, **kwargs):
    return {'id':id,'purpose':'decision','phase':phase,'day':day,'resident_id':resident,
            'usage':{'prompt_tokens':prompt,'completion_tokens':output,'prompt_cache_hit_tokens':40},
            'status':'completed','input':json.dumps({'self':{'secret':'PRIVATE_INPUT'},'phase':phase}),
            'system':'PRIVATE_SYSTEM','response':{'secret':'PRIVATE_OUTPUT'},**kwargs}


class TokenDetailsTests(unittest.TestCase):
    def test_groups_initial_correction_risk_and_cache_without_double_count(self):
        calls=[call('a',status='error'),call('b',retry=1),call('c',input=json.dumps({'risk_feedback':{'shortage':1}})),
               call('d',input=json.dumps({'risk_feedback':{}}),retry=1),call('e',resident='r2',prompt=800)]
        p=decision_token_details(calls)
        self.assertEqual(p['rows'][0]['resident_id'],'r2')
        r=p['rows'][1];self.assertEqual(r['total_tokens'],440)
        self.assertEqual(r['prompt_tokens'],400);self.assertEqual(r['prompt_cache_hit_tokens'],160)
        self.assertEqual(r['category_tokens'],{'correction':110,'initial':110,'risk_correction':110,'risk_reassessment':110})
        self.assertEqual(r['failed_calls'],1)
        self.assertNotIn('PRIVATE_',json.dumps(p))
        self.assertNotIn('response',r['calls'][0]);self.assertNotIn('input',r['calls'][0])
        self.assertEqual(r['calls'][0]['largest_input_fields'][0]['field'],'self')

    def test_filter_pagination_summary_and_review_separation(self):
        calls=[call(str(i),day=i,resident='r2' if i%2 else 'r1') for i in range(1,5)]
        calls.append({'id':'review','purpose':'review','usage':{'prompt_tokens':9,'completion_tokens':1}})
        p=decision_token_details(calls,resident='r2',limit=1,page=2)
        self.assertEqual(p['total'],2);self.assertEqual(len(p['rows']),1)
        self.assertEqual(p['summary']['known_total_tokens'],220)
        self.assertEqual(p['filters']['days'],[1,2,3,4]);self.assertEqual(p['review_usage']['calls'],1)
        p=decision_token_details(calls,day=2,phase='labor')
        self.assertEqual(p['rows'][0]['resident_id'],'r1')
        self.assertEqual(len(p['rows']),1)

    def test_zero_call_reuse_and_missing_usage_are_distinct(self):
        decisions=[{'day':1,'resident_id':'r1','phase':'labor','status':'reused','decision':{'details':{'source':'model_reused'}}}]
        bad=call('bad',resident='r2');bad.pop('usage');bad['status']='pending'
        partial=call('partial',resident='r2');partial['usage']={'prompt_tokens':7}
        p=decision_token_details([bad,partial],decisions)
        unknown=p['rows'][0];zero=p['rows'][1]
        self.assertIsNone(unknown['total_tokens']);self.assertEqual(unknown['known_total_tokens'],7)
        self.assertEqual(unknown['missing_usage_calls'],2)
        self.assertEqual(zero['total_tokens'],0);self.assertEqual(zero['call_count'],0)
        self.assertEqual(zero['source'],'model_reused')

    def test_legacy_calls_and_invalid_filters(self):
        c=call('old');c.pop('phase')
        self.assertEqual(decision_token_details([c])['rows'][0]['phase'],'legacy')
        for kw in ({'day':0},{'day':True},{'page':0},{'limit':101},{'limit':False}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):decision_token_details([],**kw)

    def test_store_updates_same_call_without_counting_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'db.sqlite3');r=Runner(s).create(ScenarioConfig(days=1),review_enabled=False)
            s.save_call(r,call('a',status='pending'));s.save_call(r,call('a'))
            self.assertEqual(s.decision_token_usage(r)['summary']['call_count'],1)
            with self.assertRaises(KeyError):s.decision_token_usage('absent')

    def test_cli_read_only_tokens_command(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from isleworks.interfaces.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'db.sqlite3';s=Store(db);r=Runner(s).create(ScenarioConfig(days=1),review_enabled=False)
            s.save_call(r,call('a'))
            output=StringIO()
            with redirect_stdout(output):main(['--db',str(db),'tokens',r,'--resident','r1','--day','1'])
            p=json.loads(output.getvalue());self.assertEqual(p['summary']['known_total_tokens'],110)
            self.assertEqual(len(s.calls(r)),1)

    def test_browser_table_and_filter_without_model_calls(self):
        import shutil,subprocess
        if shutil.which('node') is None:self.skipTest('node not installed')
        fixture=decision_token_details([call('a')])
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'fixture.json';path.write_text(json.dumps(fixture))
            root=Path(__file__).resolve().parents[2]
            result=subprocess.run(['node',str(Path(__file__).with_name('token_usage_dom.cjs')),str(path),
                                   str(root/'src/isleworks/interfaces/web/usage.js')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('passed',result.stdout)

    def test_http_api_and_page_are_read_only_and_bounded(self):
        import http.client
        from isleworks.interfaces.server import make_server
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'db.sqlite3');r=Runner(s).create(ScenarioConfig(days=1),review_enabled=False)
            s.save_call(r,call('a'));s.save_call(r,call('b',resident='r2',prompt=500))
            server=make_server(s,0);t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                def get(path):
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_address[1],timeout=3)
                    conn.request('GET',path);resp=conn.getresponse();body=resp.read().decode();code=resp.status;conn.close();return code,body
                code,body=get(f'/api/runs/{r}/token-usage?resident=r2&limit=1')
                self.assertEqual(code,200);p=json.loads(body)
                self.assertEqual(p['rows'][0]['resident_id'],'r2');self.assertEqual(p['rows'][0]['total_tokens'],510)
                self.assertNotIn('PRIVATE_',body)
                self.assertEqual(get(f'/api/runs/{r}/token-usage?limit=999')[0],400)
                self.assertEqual(get('/usage.html')[0],200);self.assertEqual(get('/usage.js')[0],200)
                self.assertEqual(len(s.calls(r)),2)
            finally:server.shutdown();server.server_close();t.join(2)


if __name__=='__main__':unittest.main()
