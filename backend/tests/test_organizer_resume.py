import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools.organizer_resume import reserve


class OrganizerResumeTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.private=Path(self.temp.name); self.prior=self.private/'run'; self.prior.mkdir(mode=0o700)
        self.archive=self.private/'archive.zip'; self.archive.write_bytes(b'synthetic')
        self.source='a'*64
        (self.prior/'source-manifest-sha256.txt').write_text(self.source+'\n')
        (self.prior/'source-after-sha256.txt').write_text(self.source+'\n')
        (self.prior/'source-after.exit').write_text('0\n')
        (self.prior/'archive-sha256.txt').write_text(hashlib.sha256(b'synthetic').hexdigest()+'\n')
        (self.prior/'archive-after-sha256.txt').write_text(hashlib.sha256(b'synthetic').hexdigest()+'\n')
        (self.prior/'configured-model.txt').write_text('openai/gpt-oss-120b\n')
        (self.prior/'runner.exit').write_text('1\n')
        self.cases=[{'id':i,'text':'question '+str(i)} for i in (1,2,3)]
        self.rows=[{'intent_id':c['id'], 'request_text_sha256':hashlib.sha256(c['text'].encode()).hexdigest(),
                    'execution_attempted':False,'status':'not_attempted','reasons':['not_dispatched']}
                   for c in self.cases]
        self.rows[0].update(status='in_progress',execution_attempted=True,reasons=['dispatch_started'])
        self.rows[1].update(status='blocked',reasons=['stopped_after_provider_failure'])
        self.save()

    def save(self):
        (self.prior/'results.json').write_text(json.dumps({'provider':'groq','supplied':3,'cases':self.rows}))

    def run_reserve(self):
        with patch('tools.organizer_resume.load_cases',return_value=self.cases):
            return reserve(self.prior,self.private,self.source,self.archive,40)

    def test_only_explicit_unattempted_records_and_one_shot_claim(self):
        self.assertEqual(self.run_reserve(),[2,3])
        with self.assertRaises(FileExistsError): self.run_reserve()

    def test_malformed_or_mismatched_evidence_is_refused(self):
        self.rows[1]['request_text_sha256']='bad'; self.save()
        with self.assertRaises(ValueError): self.run_reserve()
        self.assertFalse((self.private/'organizer-continuation-claims').exists())

    def test_missing_record_is_never_inferred_unattempted(self):
        self.rows=self.rows[:1]; self.save()
        with self.assertRaises(ValueError): self.run_reserve()

    def test_unfinalized_prior_is_refused(self):
        (self.prior/'runner.exit').unlink()
        with self.assertRaises(ValueError): self.run_reserve()

    def test_post_run_integrity_failure_is_refused(self):
        (self.prior/'source-after.exit').write_text('1\n')
        with self.assertRaises(ValueError): self.run_reserve()

    def test_synthetic_archive_is_validated_without_mocking_loader(self):
        cases=[dict(c,profile={'diet':'veg','allergens':[],'city':'Example'},expect={}) for c in self.cases]
        with zipfile.ZipFile(self.archive,'w') as archive:
            for name,content in (('restaurants.json',[]),('dishes.json',[]),('intents.json',cases)):
                archive.writestr('twiggy_genie_v1/'+name,json.dumps(content))
        digest=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        for name in ('archive-sha256.txt','archive-after-sha256.txt'):
            (self.prior/name).write_text(digest+'\n')
        self.assertEqual(reserve(self.prior,self.private,self.source,self.archive,40),[2,3])


if __name__ == '__main__': unittest.main()
