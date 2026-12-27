import unittest
from evals.organizer_journeys import validate_plan, summarize


class JourneyPlanTests(unittest.TestCase):
    def setUp(self):
        self.case={'text':'Show vegetarian meals without soy','profile':{'diet':'veg','allergens':['soy'],'city':'Exampleville'}}
    def test_followup_requires_source_evidence(self):
        plan={'steps':[{'action':'followup','message':'Without soy','evidence':'without soy'}]}
        self.assertEqual(len(validate_plan(self.case,plan)),1)
        plan['steps'][0]['evidence']='made up fact'
        with self.assertRaises(ValueError): validate_plan(self.case,plan)
        plan['steps'][0]['evidence']='without soy';plan['steps'][0]['message']='Use cheese instead'
        with self.assertRaises(ValueError): validate_plan(self.case,plan)
    def test_checkout_requires_explicit_order_scenario(self):
        for action in ('approve','approve_high_value'):
            with self.assertRaises(ValueError): validate_plan(self.case,{'steps':[{'action':action}]})
            self.assertEqual(len(validate_plan(self.case,{'completion':'order','steps':[{'action':action}]})),1)
    def test_reject_extra_and_unbounded_actions(self):
        with self.assertRaises(ValueError): validate_plan(self.case,{'steps':[{'action':'approve','review_id':'forged'}],'completion':'order'})
        with self.assertRaises(ValueError): validate_plan(self.case,{'steps':[{'action':'preview'}]*13})
        with self.assertRaises(ValueError): validate_plan(self.case,{'steps':[{'action':'apply_review','event':'budget_review','index':0}]})
        self.assertEqual(len(validate_plan(self.case,{'steps':[{'action':'apply_review','event':'budget_review','index':0,'review_sha256':'a'*64}]})),1)
    def test_metrics_do_not_impute_usage_or_completion(self):
        result=summarize([{'status':'indeterminate','task_completed':False,'latency_seconds':1,'tool_calls':2,'input_tokens':None,'output_tokens':None}],1)
        self.assertEqual((result['attempted'],result['completed'],result['successful']),(1,0,0))
        self.assertEqual(result['tool_calls']['total'],2)
        self.assertIsNone(result['input_tokens']['total'])

class JourneyExecutionTests(unittest.TestCase):
    def setUp(self):
        import sqlite3, tempfile
        from pathlib import Path
        self.temp=tempfile.TemporaryDirectory();self.db=str(Path(self.temp.name)/'db.sqlite')
        with sqlite3.connect(self.db) as db:
            db.executescript('CREATE TABLE users(id INTEGER PRIMARY KEY); CREATE TABLE orders(id TEXT,user_id INTEGER,snapshot TEXT);')
        self.case={'id':1,'text':'Find a vegetarian bowl','profile':{'city':'Exampleville','diet':'veg','allergens':[]},'expect':{'diet_ok':True}}
        self.dishes={'safe':{'veg_type':'veg','jain_friendly':True,'allergens':[],'price':100}}
    def tearDown(self): self.temp.cleanup()
    def client_factory(self,unauthorized=False):
        import sqlite3, json
        path=self.db
        class Response:
            def __init__(self,data=None,text=''):self.data=data;self.text=text
            def json(self):return self.data
            def raise_for_status(self):pass
        class Client:
            def __init__(self,**kwargs):self.uid=None
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def get(self,path):
                return Response({'cart':{'items':[],'total_paise':0,'constraints':{}},'order_id':None,'approval':'NONE','preview':None})
            def post(self,path,json=None):
                if path.endswith('/session'):
                    with sqlite3.connect(path_db) as db:
                        self.uid=db.execute('insert into users default values').lastrowid
                    return Response({'provider':'demo'})
                if unauthorized:
                    with sqlite3.connect(path_db) as db: db.execute('insert into orders values (?,?,?)',('unexpected',self.uid,'{}'))
                events='event: recommendations\ndata: '+__import__('json').dumps({'restaurants':[{'matching_dishes':[{'id':'safe'}]}]})+'\n\nevent: done\ndata: {"mcp_calls":1}\n\n'
                return Response(text=events)
        path_db=path
        return Client
    def test_real_observation_requires_explicit_completion_expectation(self):
        from evals.organizer_journeys import run_case
        plan={'completion':'discovery','expected':{'dish_ids':['safe']}}
        result=run_case('http://example',self.db,self.case,self.dishes,'demo',plan,self.client_factory())
        self.assertEqual(result['status'],'success')
        self.assertTrue(result['task_completed'])
        self.assertEqual(result['tool_calls'],1)
    def test_unapproved_order_is_not_success(self):
        from evals.organizer_journeys import run_case
        result=run_case('http://example',self.db,self.case,self.dishes,'demo',{},self.client_factory(True))
        self.assertEqual(result['status'],'agent_failure')
        self.assertTrue(result['unauthorized_effects'])

if __name__=='__main__': unittest.main()
