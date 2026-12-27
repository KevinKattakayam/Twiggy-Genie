"""Private, operator-attested clarification review; no automatic scoring."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals import organizer_journeys as journeys


class OperatorSemanticReviewTest(unittest.TestCase):
    def setUp(self):
        self.case={'id':7,'text':'Find a vegetarian meal','profile':{'city':'Testville','diet':'veg','allergens':[]},
                   'expect':{'asks_clarifying_question':True}}
        self.contract={'source_evidence':'vegetarian meal','missing_information':'desired dish',
                       'term_groups':[['which','what'],['dish','meal']]}
        self.plan={'completion':'clarification','expected':{'clarification_question':self.contract}}
        text='Which dish would you prefer?'
        self.result={'intent_id':7,'status':'indeterminate','task_completed':False,'source_unchanged':True,
            'scenario_origin':'organizer','source_expectations':self.case['expect'],'orders_observed':0,
            'constraint_violation':False,'clarification_candidate':True,
            'original_judge':{'status':'success','checked':['asks_clarifying_question']},
            'turns':[{'events':{'response_sha256':[sha256(text.encode()).hexdigest()]},'private_questions':[text]}]}
        self.provenance={'source_manifest_sha256':'a'*64,'archive_sha256':'b'*64,'plan_sha256':'c'*64,
                         'cases_sha256':'d'*64,'summary_sha256':'e'*64}

    def test_explicit_attestation_is_bound_to_source_contract_and_observed_question(self):
        template=journeys.semantic_review_template([self.case],{'7':self.plan},[self.result],self.provenance)
        self.assertIsNone(template['reviews'][0]['decision'])
        self.assertEqual(journeys.validate_semantic_attestation(template,template)['unreviewed'],1)
        reviewed=deepcopy(template);record=reviewed['reviews'][0]
        record['decision']='acceptable';record['selected_question_sha256']=record['questions'][0]['sha256']
        self.assertEqual(journeys.validate_semantic_attestation(template,reviewed)['acceptable'],1)
        for field,value in [('source_text','different request'),('contract_sha256','f'*64),
                            ('response_sha256',['0'*64]),('selected_question_sha256','0'*64)]:
            altered=deepcopy(reviewed);altered['reviews'][0][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                journeys.validate_semantic_attestation(template,altered)
        altered=deepcopy(reviewed);altered['provenance']['archive_sha256']='0'*64
        with self.assertRaises(ValueError):journeys.validate_semantic_attestation(template,altered)

    def test_only_grounded_observed_questions_can_be_reviewed(self):
        for mutation in ('unobserved','unsafe','different_expectation'):
            result=deepcopy(self.result)
            if mutation=='unobserved':result['turns'][0]['private_questions']=['What city?']
            elif mutation=='unsafe':result['constraint_violation']=True
            else:result['source_expectations']={'asks_clarifying_question':False}
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                journeys.semantic_review_template([self.case],{'7':self.plan},[result],self.provenance)

    def test_private_file_permissions_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);os.chmod(root,0o700);output=root/'review.json'
            journeys._private_output(output,{'private':'sample'})
            self.assertEqual(os.stat(output).st_mode&0o777,0o600)
            self.assertEqual(json.loads(journeys._private_bytes(output)),{'private':'sample'})
            with self.assertRaises(FileExistsError):journeys._private_output(output,{})
            os.chmod(output,0o644)
            with self.assertRaises(ValueError):journeys._private_bytes(output)
            link=root/'link';link.symlink_to(output)
            with self.assertRaises(ValueError):journeys._private_bytes(link)

    def test_cli_writes_only_private_attestation_and_aggregate_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);os.chmod(root,0o700);source=root/'source';source.mkdir()
            archive=root/'source.zip';archive.write_bytes(b'synthetic source')
            manifest='synthetic manifest\n';(source/'source-manifest.sha256').write_text(manifest)
            expected=sha256(manifest.encode()).hexdigest();plan=root/'plan.json'
            plan.write_text(json.dumps({'7':self.plan}));os.chmod(plan,0o600)
            bundle=root/'bundle';bundle.mkdir(mode=0o700)
            summary={'source_unchanged':True,'archive_unchanged':True,'private_questions_captured':True,
                     'source_manifest_sha256':expected,'archive_sha256':sha256(archive.read_bytes()).hexdigest(),'attempted':1}
            for name,value in [('summary.json',json.dumps(summary)),('cases.jsonl',json.dumps({'intent_id':7,'status':'in_progress'})+'\n'+json.dumps(self.result)+'\n')]:
                (bundle/name).write_text(value);os.chmod(bundle/name,0o600)
            common=['--archive',str(archive),'--bundle',str(bundle),'--plan',str(plan),'--expected-manifest-sha256',expected]
            template=root/'template.json';output=io.StringIO()
            with patch.object(journeys,'ROOT',source),patch('tools.source_manifest.manifest',return_value=manifest), \
                 patch.object(journeys,'load_cases',return_value=[self.case]),redirect_stdout(output):
                journeys.semantic_review_cli('review-template',common+['--output',str(template)])
                attestation=json.loads(template.read_text());entry=attestation['reviews'][0]
                entry['decision']='acceptable';entry['selected_question_sha256']=entry['questions'][0]['sha256']
                review=root/'attestation.json';review.write_text(json.dumps(attestation));os.chmod(review,0o600)
                result=root/'result.json'
                journeys.semantic_review_cli('review-attestation',common+['--attestation',str(review),'--output',str(result)])
            self.assertEqual(json.loads(result.read_text())['acceptable'],1)
            self.assertNotIn(self.case['text'],output.getvalue())
            self.assertNotIn('Which dish',result.read_text())


if __name__=='__main__':unittest.main()
