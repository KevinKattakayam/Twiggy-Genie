import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from evals.organizer_discovery import load_cases

class OrganizerEvaluationTest(unittest.TestCase):
    def archive(self, path, intents):
        with zipfile.ZipFile(path, 'w') as z:
            for name, value in [('restaurants.json',[]), ('dishes.json',[]), ('intents.json',intents)]:
                z.writestr('twiggy_genie_v1/'+name,json.dumps(value))
    def test_real_format_and_missing_budget_are_preserved(self):
        case={'id':1,'profile':{'diet':'veg','allergens':['peanut'],'city':'Pune'},'text':'request','expect':{'diet_ok':True}}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'input.zip'; self.archive(path,[case]); self.assertEqual(load_cases(path),[case])
    def test_duplicate_ids_are_rejected(self):
        case={'id':1,'profile':{'diet':'veg','allergens':[],'city':'Pune'},'text':'request','expect':{}}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'input.zip'; self.archive(path,[case,case])
            with self.assertRaises(ValueError): load_cases(path)
