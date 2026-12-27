import json
import unittest
from evals.live_hinglish_v17 import CASES, run_case, select_cases


class Response:
    def __init__(self, data=None, text=''): self.data=data; self.text=text
    def raise_for_status(self): pass
    def json(self): return self.data


class FakeClient:
    def __init__(self, **kwargs): self.calls=[]
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def get(self,path):
        if path.endswith('/source'): return Response({'source':'independent-synthetic-v1','availability_policy':'strict'})
        return Response({'cart':{'items':[],'constraints':{}},'order_id':None})
    def post(self,path,json):
        if path.endswith('/session'): return Response({'provider':'groq'})
        self.calls.append(json['message'])
        return Response(text='event: done\ndata: '+__import__('json').dumps({'provider':'groq','mcp_calls':0,'input_tokens':4,'output_tokens':2})+'\n\n')


class HinglishRunnerTests(unittest.TestCase):
    def test_development_and_holdout_are_separate_customer_turns(self):
        self.assertEqual(len({case[0] for case in CASES}),len(CASES))
        self.assertGreaterEqual(sum(case[1]=='development' for case in CASES),12)
        self.assertGreaterEqual(sum(case[1]=='held_out' for case in CASES),6)
        self.assertTrue(all(len(case[2])>=2 and all(isinstance(turn,str) for turn in case[2]) for case in CASES))
        self.assertEqual(len(select_cases('held_out',2)),2)
        self.assertTrue(all(case[1]=='held_out' for case in select_cases('held_out')))
        with self.assertRaises(ValueError):select_cases('held_out',99)

    def test_never_supplies_interpretation_or_claims_success(self):
        created=[]
        def factory(**kwargs):
            c=FakeClient(**kwargs);created.append(c);return c
        case=('x','held_out',('Pehla sawal','Dusra sawal'))
        result=run_case('http://localhost',case,factory)
        self.assertEqual(created[0].calls,list(case[2]))
        self.assertEqual(result['status'],'indeterminate')
        self.assertEqual(len(result['turns']),2)
        self.assertEqual(result['turns'][0]['input_tokens'],4)

    def test_stops_on_ungrounded_question(self):
        class QuestionClient(FakeClient):
            def post(self,path,json):
                if path.endswith('/session'): return super().post(path,json)
                self.calls.append(json['message'])
                return Response(text='event: text\ndata: {"text":"Which one?"}\n\nevent: done\ndata: {}\n\n')
        created=[]
        def factory(**kwargs):
            c=QuestionClient(**kwargs);created.append(c);return c
        result=run_case('http://localhost',('x','development',('Pehla','Dusra')),factory)
        self.assertEqual(created[0].calls,['Pehla'])
        self.assertEqual(result['reason'],'clarification_requires_review')

if __name__=='__main__': unittest.main()
