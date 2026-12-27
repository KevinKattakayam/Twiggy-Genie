"""Independent fixture assertions for session-bound recommendation evidence."""
import json
from pathlib import Path
import tempfile
import unittest
import asyncio
from contextlib import asynccontextmanager, closing
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from starlette.requests import Request
from fastapi import HTTPException
from backend import commerce, genie, meal_intent, proposals, recommendation_assurance as assurance
from backend.catalog import mapped_records, validate_canonical
from backend.dev_api import connect
from backend.tests import test_groq
from tools.import_catalog import _database

FIXTURE=Path(__file__).resolve().parents[2]/'data/fixtures/independent_catalog'

class RecommendationAssuranceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.db=str(Path(self.temp.name)/'test.sqlite3')
        raw={name:json.loads((FIXTURE/(name+'.json')).read_text()) for name in ('restaurants','dishes')}
        mapping=json.loads((FIXTURE/'mapping.json').read_text())
        catalog=validate_canonical(mapped_records(raw,mapping),source='independent-synthetic-v1',availability_policy='strict')[0]
        _database(self.db,catalog,'independent-synthetic-v1','synthetic')
        with connect(self.db) as db:
            db.executemany('INSERT INTO users(id,diet,allergens,city,budget) VALUES(?,?,?,?,?)',[
                (1,'jain','["peanut"]','Mysuru',500),(2,'veg','[]','Mysuru',500)])
        self.owner={'uid':1}; self.other={'uid':2}
        self.results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':'ck-103'},{'id':'ck-101'},{'id':'ck-100'}]}]}
        self.ref=assurance.issue(self.db,self.owner,self.results,now=10)

    def tearDown(self): self.temp.cleanup()

    def check(self,ids,**kw):
        return assurance.verify(self.db,self.owner,{'context_id':self.ref['context_id'],'candidate_ids':ids,**kw},now=11)

    def test_scoped_request_reuses_feasibility_but_not_stale_authority(self):
        from backend import catalog_revision, customer_preferences, recommendation_recomputation
        req=assurance.food_continuation.FoodContinuation()
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req,quantity_confirmed=True,
                            allow_selection=True,now=10)
        selection={'context_id':ref['context_id'],'candidate_ids':['ck-103']}
        self.assertEqual(assurance.verify(self.db,self.owner,selection,now=11)['candidates'][0]['status'],'VERIFIED')
        baseline=self.owner['recommendation_recomputation_baseline']
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in menu for d in r['dishes'] if d['id']=='ck-105')['price_paise']+=1
            self.assertEqual(catalog_revision.replace_catalog(db,menu)['completeness'],'complete')
        customer_preferences.save(self.db,1,{'expected_revision':0,'enabled':True,'preferred_spice':2})
        result=recommendation_recomputation.recompute(self.db,self.owner,baseline,now=11)
        full=recommendation_recomputation.recompute(self.db,self.owner,baseline,now=11,force_full=True)
        self.assertEqual(result['decisions'],full['decisions'])
        self.assertTrue(result['dependency_impact']['ranking_changed'])
        self.assertEqual(result['dependency_impact']['preserved_feasibility_candidates'],['ck-103'])
        self.assertEqual(result['operational_recomputation']['reused'],1)
        self.assertTrue(result['decisions'][0]['actionable_reference_stale'])
        self.assertEqual(assurance.verify(self.db,self.owner,selection,now=11)['status'],'STALE')

    def test_unicode_equivalent_request_matches_in_verification_and_recomputation(self):
        from backend import recommendation_recomputation as recompute
        with closing(connect(self.db)) as db,db:
            catalog=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
            restaurant=next(r for r in catalog if r['id']=='v-21')
            restaurant['name']='Étoile Kitchen'; restaurant['cuisine']='Café cuisine'
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog,ensure_ascii=False),))
        req=assurance.food_continuation.FoodContinuation(cuisine='Cafe\u0301',restaurant_requirement='E\u0301toile')
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req,quantity_confirmed=True,now=10)
        result=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']},now=11)
        self.assertEqual(result['candidates'][0]['status'],'CONDITIONAL')
        # Conditional candidates are not normally in a selectable baseline.
        # Exercise the non-authorizing recomputation path directly with one
        # candidate to verify its independent name comparison remains aligned.
        baseline=dict(self.owner['recommendation_recomputation_baseline']);baseline['candidate_ids']=['ck-103']
        checked=recompute.recompute(self.db,self.owner,baseline,now=11,force_full=True)
        self.assertEqual(checked['decisions'][0]['fresh_feasibility'],'VERIFIED')
        self.assertFalse(result['candidates'][0].get('checkout_authorization'))

    def test_multi_candidate_selective_execution_and_full_agreement(self):
        from backend import catalog_revision, recommendation_recomputation as recompute
        with connect(self.db) as db:
            db.execute("UPDATE users SET diet='nonveg',allergens='[]' WHERE id=1")
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-100','ck-103','ck-105')]}]}
        ref=assurance.issue(self.db,self.owner,results,now=10)
        verified=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids']},now=11)
        self.assertEqual([row['status'] for row in verified['candidates']],['VERIFIED']*3)
        baseline=self.owner['recommendation_recomputation_baseline']
        recompute.recompute(self.db,self.owner,baseline,now=11)
        with connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            menu=json.loads(db.execute('SELECT restaurants FROM development_catalog').fetchone()[0])
            next(d for r in menu for d in r['dishes'] if d['id']=='ck-100')['price_paise']+=100
            result=catalog_revision.replace_catalog(db,menu)
            self.assertEqual(result['completeness'],'complete')
        selective=recompute.recompute(self.db,self.owner,baseline,now=11)
        full=recompute.recompute(self.db,self.owner,baseline,now=11,force_full=True)
        self.assertEqual(selective['decisions'],full['decisions'])
        self.assertEqual((selective['operational_recomputation']['recomputed'],selective['operational_recomputation']['reused']),(1,2))
        self.assertEqual(selective['authorization'],'NOT_GRANTED')
        with connect(self.db) as db:
            raw=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            db.execute('UPDATE development_catalog SET restaurants=?',(raw+' ',))
        fallback=recompute.recompute(self.db,self.owner,baseline,now=11)
        self.assertEqual((fallback['operational_recomputation']['recomputed'],fallback['operational_recomputation']['reused']),(3,0))
        self.assertEqual(fallback['decisions'],recompute.recompute(self.db,self.owner,baseline,now=11,force_full=True)['decisions'])

    def test_change_and_revert_makes_recommendation_context_stale(self):
        with connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog').fetchone()[0]
            before=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
            changed=json.loads(original)
            next(d for r in changed for d in r['dishes'] if d['id']=='ck-103')['price_paise'] += 1
            db.execute('UPDATE development_catalog SET restaurants=?',(json.dumps(changed),))
            db.execute('UPDATE development_catalog SET restaurants=?',(original,))
            after=db.execute('SELECT generation,revision FROM catalog_revision_state').fetchone()
        self.assertEqual(after,(before[0],before[1]+2))
        self.assertEqual(self.check(['ck-103'])['status'],'STALE')
        renewed=assurance.issue(self.db,self.owner,self.results,now=12)
        result=assurance.verify(self.db,self.owner,{'context_id':renewed['context_id'],'candidate_ids':['ck-103']},now=13)
        self.assertEqual(result['status'],'OK')

    def test_verified_identity_and_unknown_or_incompatible_are_distinct(self):
        rows=self.check(['ck-103','ck-101','ck-100'])['candidates']
        self.assertEqual([r['status'] for r in rows],['VERIFIED','UNKNOWN','REJECTED'])
        self.assertIn('JAIN_NOT_CONFIRMED',rows[2]['reasons'])
        self.assertEqual((rows[0]['name'],rows[0]['unit_price_paise'],rows[0]['food_subtotal_paise']),('Golden Lentil Millet',19000,19000))
        self.assertIn('cross_contact',rows[0]['unknown_facts'])
        self.assertIn('eta',rows[0]['unknown_facts'])
        self.assertTrue(rows[0]['approval_required_for_order'])
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])

    def test_verified_recommendation_graph_is_owner_bound_and_non_authorizing(self):
        from backend import intent_graph
        first=self.check(['ck-103','ck-101'])
        graph=first['decision_graph']
        self.assertEqual(graph['authorization'],'NOT_GRANTED')
        self.assertEqual(graph['selective_invalidation'],'DISABLED')
        self.assertEqual(sum(n['type']=='recommendation_candidate' for n in graph['nodes']),1)
        self.assertEqual(graph,self.check(['ck-103','ck-101'])['decision_graph'])
        import copy
        broken=copy.deepcopy(graph); broken['edges'].pop()
        with self.assertRaises(ValueError):intent_graph.recommendation_affected(broken,[])
        broken=copy.deepcopy(graph); broken['nodes'][0]['owner']=2
        with self.assertRaises(ValueError):intent_graph.recommendation_affected(broken,[])
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        with self.assertRaises(ValueError):
            intent_graph.recommendation_evidence_graph(2,self.owner['recommendation_context'],first['candidates'],catalog)

    def test_known_jain_conflict_retains_unknown_allergen_evidence(self):
        from backend import allocation_verifier
        with closing(connect(self.db)) as db:
            user=commerce.profile(db,1); conf=commerce.settings(db,1); catalog=commerce.catalog(db)
        dish=next(d for r in catalog for d in r['dishes'] if d['id']=='ck-100')
        self.assertIs(dish['jain_friendly'],False)
        dish['allergens']=None
        result=allocation_verifier.verify(user,conf,catalog,[{'quantity':1,'requirements':{}}],['ck-100'])
        self.assertEqual(result['status'],'INVALID')
        self.assertIn('JAIN_NOT_CONFIRMED',result['reasons'])
        self.assertIn('ALLERGEN_DATA_UNKNOWN',result['reasons'])

    async def test_application_recomputation_compares_conservative_graph_after_changes(self):
        from backend import recommendation_recomputation, intent_graph
        with connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
        scenarios=[('price','VERIFIED'),('unrelated_price','VERIFIED'),('availability','REJECTED'),
                   ('diet','REJECTED'),('allergen_unknown','UNKNOWN'),('account','VERIFIED'),('budget','VERIFIED'),('combined','VERIFIED'),('missing','UNKNOWN'),('cart_revision','VERIFIED')]
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/recommendations/recompute',
                         'query_string':b'','headers':[]})
        for scenario,expected in scenarios:
            with self.subTest(scenario=scenario):
                with connect(self.db) as db:
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(original,))
                    db.execute("UPDATE users SET allergens='[\"peanut\"]',budget=500 WHERE id=1")
                    db.execute('UPDATE cart_settings SET version=0,budget_paise=NULL WHERE user_id=1')
                ref=assurance.issue(self.db,self.owner,self.results)
                initial=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
                self.assertEqual(initial['candidates'][0]['status'],'VERIFIED')
                with connect(self.db) as db:
                    if scenario=='account': db.execute("UPDATE users SET allergens='[\"peanut\",\"soy\"]' WHERE id=1")
                    elif scenario=='cart_revision': db.execute('UPDATE cart_settings SET version=version+1 WHERE user_id=1')
                    elif scenario=='budget': db.execute('UPDATE cart_settings SET budget_paise=49900 WHERE user_id=1')
                    else:
                        restaurants=json.loads(original)
                        target=next(d for r in restaurants for d in r['dishes'] if d['id']==('ck-105' if scenario=='unrelated_price' else 'ck-103'))
                        if scenario in ('price','unrelated_price','combined'):target['price_paise']+=100
                        if scenario=='combined':db.execute("UPDATE users SET allergens='[\"peanut\",\"soy\"]' WHERE id=1")
                        if scenario=='missing':
                            for restaurant in restaurants:restaurant['dishes']=[d for d in restaurant['dishes'] if d['id']!='ck-103']
                        elif scenario=='availability':target['available']=False
                        elif scenario=='diet':target['kind']='egg'
                        elif scenario=='allergen_unknown':target['allergens']=None
                        db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(restaurants),))
                with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner):
                    compared=await genie.recompute_recommendation_evidence(genie.RecommendationRecomputation(context_id=ref['context_id']),request,'1','owner')
                self.assertEqual(compared['status'],'STALE')
                self.assertEqual(compared['decisions'][0]['fresh_feasibility'],expected)
                self.assertTrue(compared['decisions'][0]['evidence_stale'])
                self.assertTrue(compared['decisions'][0]['actionable_reference_stale'])
                self.assertFalse(compared['decisions'][0]['read_only_reusable'])
                self.assertEqual(compared['comparison'],{'required':1,'graph_selected':1,'missed':0,'unnecessary':0,'scope':'whole_context_conservative','selective_invalidation':'DISABLED'})
                self.assertEqual(assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})['status'],'STALE')
                with patch.object(genie,'DB',self.db),patch.object(genie,'guard'),patch.object(genie,'ensure_active'),patch.object(genie,'require_resolved'),patch.object(genie,'session_for',return_value=self.owner):
                    with self.assertRaises(HTTPException) as stale:
                        await genie.review_recommendation_selection(genie.RecommendationSelection(context_id=ref['context_id'],candidate_id='ck-103',quantity=1,expected_cart_version=0),request,'1','owner')
                    self.assertEqual(stale.exception.status_code,409)
                with connect(self.db) as db:self.assertEqual(commerce.rows(db,1),{})
        cross=recommendation_recomputation.recompute(self.db,{'uid':2},self.owner['recommendation_recomputation_baseline'])
        self.assertEqual(cross['status'],'REJECTED')

    def test_read_only_selective_recomputation_agrees_with_full_reference(self):
        from backend import recommendation_recomputation as recompute
        import copy
        ref=assurance.issue(self.db,self.owner,self.results,now=10)
        assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']},now=11)
        baseline=self.owner['recommendation_recomputation_baseline']
        initial=recompute.recompute(self.db,self.owner,baseline,now=11)
        self.assertEqual(initial['operational_recomputation']['recomputed'],1)
        with connect(self.db) as db:
            original=db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0]
            catalog=json.loads(original)
            unrelated=next(d for r in catalog for d in r['dishes'] if d['id']=='ck-105')
            unrelated['price_paise']+=100
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        selected=recompute.recompute(self.db,self.owner,baseline,now=11)
        reference=recompute.recompute(self.db,self.owner,baseline,now=11,force_full=True)
        self.assertEqual(selected['operational_recomputation']['reused'],1)
        self.assertEqual(selected['decisions'],reference['decisions'])
        self.assertEqual(selected['status'],'STALE')
        self.assertTrue(selected['decisions'][0]['actionable_reference_stale'])
        self.assertFalse(selected['decisions'][0]['read_only_reusable'])
        self.assertEqual(selected['authorization'],'NOT_GRANTED')
        self.assertEqual(assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']},now=11)['status'],'STALE')
        broken=copy.deepcopy(baseline);broken['graph']['edges'].pop()
        fallback=recompute.recompute(self.db,self.owner,broken,now=11)
        self.assertEqual(fallback['operational_recomputation']['reused'],0)
        self.assertEqual(fallback['decisions'],recompute.recompute(self.db,self.owner,broken,now=11,force_full=True)['decisions'])
        missing=copy.deepcopy(baseline);missing['graph']=None
        self.assertEqual(recompute.recompute(self.db,self.owner,missing,now=11)['operational_recomputation']['reused'],0)
        self.assertEqual(recompute.recompute(self.db,{'uid':2},baseline,now=11)['status'],'REJECTED')
        with connect(self.db) as db:
            catalog=json.loads(original)
            target=next(d for r in catalog for d in r['dishes'] if d['id']=='ck-103')
            target['available']=False
            db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(catalog),))
        affected=recompute.recompute(self.db,self.owner,baseline,now=11)
        self.assertEqual(affected['operational_recomputation']['reused'],0)
        self.assertEqual(affected['decisions'],recompute.recompute(self.db,self.owner,baseline,now=11,force_full=True)['decisions'])
        self.assertEqual(affected['decisions'][0]['fresh_feasibility'],'REJECTED')

    def test_recomputation_expiry_and_request_revision_never_authorize_reuse(self):
        from backend import recommendation_recomputation, request_store
        req=assurance.food_continuation.FoodContinuation(food_query='lentil',quantity=1)
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req,allow_selection=True,quantity_confirmed=True,now=10)
        result=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']},now=11)
        baseline=self.owner['recommendation_recomputation_baseline']
        self.assertEqual(len(baseline['candidate_ids']),1)
        expired=recommendation_recomputation.recompute(self.db,self.owner,baseline,now=400)
        self.assertEqual(expired['reason'],'context_expired')
        self.assertTrue(all(d['actionable_reference_stale'] and not d['read_only_reusable'] for d in expired['decisions']))
        draft=request_store.read(self.db,1,result['request_id'])
        state=draft['state'];state['revision']+=1
        request_store.revise(self.db,1,draft['request_id'],draft['revision'],state)
        changed=recommendation_recomputation.recompute(self.db,self.owner,baseline,now=11)
        self.assertEqual(changed['reason'],'request_changed')
        self.assertTrue(all(d['fresh_feasibility']=='UNKNOWN' for d in changed['decisions']))

    def test_compatibility_event_exposes_only_verified_candidates_and_real_evidence(self):
        evidence=self.check(['ck-103','ck-101','ck-100'])
        event=genie.grounded_recommendation_event(evidence,'synthetic')
        dishes=[d for restaurant in event['restaurants'] for d in restaurant['matching_dishes']]
        self.assertEqual([d['id'] for d in dishes],['ck-103'])
        self.assertEqual(dishes[0]['price_paise'],19000)
        self.assertEqual(dishes[0]['constraint_evidence'],evidence['candidates'][0]['constraint_evidence'])
        self.assertIn('cross_contact',dishes[0]['unknown_facts'])
        self.assertTrue(any('cannot rule out kitchen cross-contact' in x for x in dishes[0]['eligibility_checks']))
        self.assertEqual(event['grounded_evidence'],evidence)
        unknown=genie.grounded_recommendation_event(self.check(['ck-101']))
        self.assertEqual(unknown['restaurants'],[])
        self.assertIn('within the available search results',unknown['notice'])

    def test_cross_session_fabrication_expiry_and_strict_model_arguments(self):
        p={'context_id':self.ref['context_id'],'candidate_ids':['ck-103']}
        self.assertEqual(assurance.verify(self.db,self.other,p,now=11)['status'],'REJECTED')
        self.assertEqual(assurance.verify(self.db,{'uid':1},p,now=11)['status'],'REJECTED')
        self.assertEqual(self.check(['invented'])['reason'],'candidate_outside_context')
        self.assertEqual(assurance.verify(self.db,self.owner,p,now=310)['status'],'STALE')
        for bad in ({**p,'price_paise':1},{**p,'quantity':0},{**p,'candidate_ids':['ck-103','ck-103']}):
            with self.assertRaises(ValidationError): assurance.verify(self.db,self.owner,bad,now=11)

    def test_scope_requires_plain_browse_and_strict_selection_quantity(self):
        self.assertTrue(genie.grounded_selection_scope('Show me dishes'))
        for text in ('show dishes without sesame', 'show dishes under 200', 'show my meals', 'what if I order food'):
            self.assertFalse(genie.grounded_selection_scope(text))
        with self.assertRaises(ValidationError):
            genie.CartEdit(dish_id='ck-103', quantity='1', recommendation_context='x'*20)

    async def test_mock_model_claims_and_fabricated_references_are_not_authoritative(self):
        self.ref=assurance.issue(self.db,self.owner,self.results,allow_selection=True)
        self.owner.update(history=[],token='synthetic')
        run=test_groq.GroqTest('test_model_cannot_approve_a_review').run_turn
        arguments=json.dumps({'context_id':self.ref['context_id'],'candidate_ids':['ck-103']})
        with patch.object(genie,'DB',self.db):
            events,_,_=await run([test_groq.reply(test_groq.tool_call('propose_grounded_recommendations',arguments,'p1')),
                test_groq.reply(text='This dish costs one rupee and is guaranteed allergen-free.')],
                message='Recommend food',session=self.owner)
        evidence=next(data for kind,data in events if kind=='grounded_recommendations')
        self.assertEqual(evidence['candidates'][0]['unit_price_paise'],19000)
        text=''.join(data['text'] for kind,data in events if kind=='text')
        self.assertNotIn('one rupee',text); self.assertNotIn('allergen-free',text)
        bad=json.dumps({'context_id':self.ref['context_id'],'candidate_ids':['fabricated'],'price_paise':1})
        with patch.object(genie,'DB',self.db):
            events,_,_=await run([test_groq.reply(test_groq.tool_call('propose_grounded_recommendations',bad,'p2')),
                test_groq.reply(text='The fabricated dish costs one rupee.')],message='Recommend food',session=self.owner)
        self.assertFalse(any(kind=='grounded_recommendations' for kind,_ in events))
        self.assertNotIn('one rupee',''.join(data['text'] for kind,data in events if kind=='text'))

    async def test_model_cannot_batch_a_recommendation_with_a_cart_mutation(self):
        self.ref=assurance.issue(self.db,self.owner,self.results,allow_selection=True)
        self.owner.update(history=[],token='synthetic')
        run=test_groq.GroqTest('test_model_cannot_approve_a_review').run_turn
        args=json.dumps({'context_id':self.ref['context_id'],'candidate_ids':['ck-103']})
        tool=AsyncMock()
        with patch.object(genie,'DB',self.db):
            events,_,_=await run([test_groq.reply(
                test_groq.tool_call('propose_grounded_recommendations',args,'p1'),
                test_groq.tool_call('add_to_cart','{"dish_id":"ck-103"}','p2'))],
                message='Show me dishes',session=self.owner,call=tool)
        tool.assert_not_awaited()
        self.assertFalse(any(kind=='grounded_recommendations' for kind,_ in events))

    async def test_unsaved_request_context_cannot_authorize_selection(self):
        self.ref=assurance.issue(self.db,self.owner,self.results)
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        genie.SESSIONS['owner']=self.owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/cart',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        body=genie.CartEdit(dish_id='ck-103',quantity=1,expected_cart_version=0,
                            recommendation_context=self.ref['context_id'])
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'),patch.object(genie,'call',new_callable=AsyncMock) as call:
                with self.assertRaises(HTTPException): await genie.edit_cart(body,request,'1','owner')
                call.assert_not_awaited()
        finally: genie.SESSIONS.pop('owner',None)

    def test_stale_after_catalog_profile_cart_or_meal_revision_change(self):
        actions=["UPDATE users SET budget=499 WHERE id=1", "UPDATE cart_settings SET version=version+1 WHERE user_id=1",
                 "UPDATE development_catalog SET restaurants=replace(restaurants, 'Golden Lentil Millet', 'Changed listing') WHERE id=1"]
        for action in actions:
            with self.subTest(action=action):
                self.ref=assurance.issue(self.db,self.owner,self.results,now=10)
                with connect(self.db) as db: db.execute(action)
                self.assertEqual(self.check(['ck-103'])['status'],'STALE')
        self.ref=assurance.issue(self.db,self.owner,self.results,now=10)
        meal_intent.edit(self.db,1,{'expected_revision':0,'operation':'add_slot','slot_id':'x','quantity':1})
        self.assertEqual(self.check(['ck-103'])['status'],'STALE')

    def test_quantity_budget_ranking_and_no_cross_restaurant_substitution(self):
        self.assertEqual(self.check(['ck-103'],quantity=3)['candidates'][0]['status'],'REJECTED')
        self.assertEqual(self.check(['ck-103'],ranking='lowest_subtotal')['candidates'][0]['ranking_reason'],'lower known food subtotal, then candidate ID')
        fake={'restaurants':[{'id':'wrong','matching_dishes':[{'id':'ck-103'}]}]}
        self.ref=assurance.issue(self.db,self.owner,fake,now=10)
        self.assertEqual(self.check(['ck-103'])['candidates'][0]['status'],'STALE')

    def test_temporary_requirements_are_bound_verified_and_read_only(self):
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain',quantity=2,
             request_allergens=['soy'],min_spice_level=2,max_spice_level=3)
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
        result=self.check(['ck-103','ck-101'],quantity=2)
        self.assertTrue(result['read_only'])
        self.assertEqual(result['request_intelligence']['state']['revision'],result['draft_revision'])
        self.assertIn('quantity_provenance',result['request_intelligence']['composition']['unresolved'])
        self.assertEqual(result['request_requirements']['scope'],'conversation')
        self.assertEqual(result['candidates'][0]['status'],'CONDITIONAL')
        self.assertIn('quantity_provenance',result['candidates'][0]['unknown_facts'])
        self.assertEqual(result['candidates'][0]['food_subtotal_paise'],38000)
        event=genie.grounded_recommendation_event(result,'synthetic')
        card=event['restaurants'][0]['matching_dishes'][0]
        self.assertTrue(event['read_only'])
        self.assertEqual((card['grounding_status'],card['grounded_quantity'],card['grounded_subtotal']),
                         ('CONDITIONAL',2,38000))
        self.assertTrue(any('Conditional match' in check for check in card['eligibility_checks']))
        self.assertEqual(result['candidates'][1]['status'],'UNKNOWN')
        self.assertEqual(self.check(['ck-103'],quantity=1)['reason'],'request_quantity_mismatch')
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])

    def test_request_revision_change_invalidates_existing_references(self):
        request=assurance.food_continuation.FoodContinuation(requested_diet='jain')
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=request,now=10)
        self.owner['recommendation_request_revision'] += 1
        result=self.check(['ck-103'])
        self.assertEqual((result['status'],result['reason']),('STALE','request_changed'))

    def test_quantity_clarification_revises_owned_draft_and_rechecks_candidates(self):
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain')
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
        evidence=self.check(['ck-103'])
        clarification=evidence['request_intelligence']['clarification']
        args={'context_id':self.ref['context_id'], 'request_id':evidence['request_id'],
              'expected_revision':evidence['draft_revision'],
              'clarification_id':clarification['clarification_id'], 'quantity':2}
        self.assertEqual(assurance.answer_quantity(self.db,self.other,**args,now=11)['status'],'REJECTED')
        self.assertEqual(assurance.answer_quantity(self.db,self.owner,**{**args,'quantity':True},now=11)['reason'],'invalid_quantity')
        result=assurance.answer_quantity(self.db,self.owner,**args,now=11)
        self.assertEqual(result['status'],'OK')
        self.assertNotEqual(result['context_id'],args['context_id'])
        self.assertEqual(result['draft_revision'],2)
        row=next(row for row in result['candidates'] if row['candidate_id']=='ck-103')
        self.assertEqual((row['quantity'],row['food_subtotal_paise'],row['status']),(2,38000,'CONDITIONAL'))
        self.assertNotIn('quantity_provenance',row['unknown_facts'])
        self.assertTrue(result['read_only'])
        self.assertEqual(assurance.answer_quantity(self.db,self.owner,**args,now=11)['status'],'REJECTED')
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])

    def test_clarification_refuses_stale_catalog_and_expired_context(self):
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain')
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
        evidence=self.check(['ck-103']); c=evidence['request_intelligence']['clarification']
        args={'context_id':self.ref['context_id'],'request_id':evidence['request_id'],
              'expected_revision':evidence['draft_revision'],'clarification_id':c['clarification_id'],'quantity':1}
        self.assertEqual(assurance.answer_quantity(self.db,self.owner,**args,now=310)['reason'],'context_expired')
        with connect(self.db) as db: db.execute('UPDATE users SET budget=499 WHERE id=1')
        self.assertEqual(assurance.answer_quantity(self.db,self.owner,**args,now=11)['reason'],'state_changed')

    async def test_confirmed_selection_is_reviewed_and_committed_transactionally(self):
        with connect(self.db) as db:
            db.execute("UPDATE cart_settings SET request_allergens='[\"soy\"]' WHERE user_id=1")
            db.execute("INSERT INTO cart_order_diet VALUES(1,'jain')")
            db.execute('INSERT INTO cart_spice_levels VALUES(1,2,3)')
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain',request_allergens=['soy'],
                                                          min_spice_level=2,max_spice_level=3)
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req)
        evidence=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
        c=evidence['request_intelligence']['clarification']
        result=assurance.answer_quantity(self.db,self.owner,context_id=ref['context_id'],request_id=evidence['request_id'],
            expected_revision=evidence['draft_revision'],clarification_id=c['clarification_id'],quantity=2)
        self.assertFalse(result['read_only'])
        self.assertEqual(result['candidates'][0]['status'],'VERIFIED')
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        genie.SESSIONS['owner']=self.owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/recommendations/selection/review',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        body=genie.RecommendationSelection(context_id=result['context_id'],candidate_id='ck-103',quantity=2,expected_cart_version=0)
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                review=await genie.review_recommendation_selection(body,request,'1','owner')
                token=review['proposals'][0]['proposal_id']
                with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
                self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,token)
                applied=proposals.apply(self.db,1,token)
                self.assertEqual((applied['items'][0]['dish_id'],applied['items'][0]['quantity']),('ck-103',2))
                with self.assertRaises(HTTPException):
                    await genie.review_recommendation_selection(body,request,'1','owner')
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
                self.assertEqual(commerce.view(self.db,1,catalog)['total_paise'],38000)
                preview=commerce.preview(self.db,1,catalog)
                with connect(self.db) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],0)
                with self.assertRaises(commerce.Rejected):
                    commerce.place(self.db,2,catalog,preview['confirmation_id'])
                placed=commerce.place(self.db,1,catalog,preview['confirmation_id'])
                self.assertTrue(placed['simulated'])
                self.assertTrue(commerce.place(self.db,1,catalog,preview['confirmation_id'])['retry'])
                with connect(self.db) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE user_id=1').fetchone()[0],1)
        finally: genie.SESSIONS.pop('owner',None)

    async def test_temporary_restrictions_require_explicit_order_review(self):
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain',request_allergens=['soy'],
                                                          min_spice_level=2,max_spice_level=3)
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req)
        first=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
        c=first['request_intelligence']['clarification']
        confirmed=assurance.answer_quantity(self.db,self.owner,context_id=ref['context_id'],request_id=first['request_id'],
            expected_revision=first['draft_revision'],clarification_id=c['clarification_id'],quantity=2)
        self.assertTrue(confirmed['read_only'])
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        genie.SESSIONS['owner']=self.owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/recommendations/requirements/review',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        body=genie.RequestRequirementsReview(context_id=confirmed['context_id'],request_id=confirmed['request_id'],
                      expected_revision=confirmed['draft_revision'],expected_cart_version=0)
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                review=await genie.review_request_requirements(body,request,'1','owner')
                token=review['proposals'][0]['proposal_id']
                with connect(self.db) as db:
                    self.assertEqual(commerce.settings(db,1)['request_allergens'],[])
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,2,token)
                result=proposals.apply(self.db,1,token)
                self.assertEqual(result['constraints']['request_allergens'],['soy'])
                self.assertEqual(result['constraints']['request_diet'],'jain')
                self.assertEqual(result['constraints']['min_spice_level'],2)
                with connect(self.db) as db:
                    self.assertEqual(commerce.profile(db,1)['allergens'],['peanut'])
                new=assurance.issue(self.db,self.owner,self.results,requirements=req.model_copy(update={'quantity':2}),
                                   allow_selection=True,quantity_confirmed=True)
                eligible=assurance.verify(self.db,self.owner,{'context_id':new['context_id'],'candidate_ids':['ck-103'],'quantity':2})
                self.assertFalse(eligible['read_only'])
                self.assertEqual(eligible['candidates'][0]['status'],'VERIFIED')
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
        finally: genie.SESSIONS.pop('owner',None)

    async def test_literal_constrained_chat_emits_one_conditional_event_without_cart_write(self):
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW',history=[])
        genie.SESSIONS['owner']=self.owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/chat',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        @asynccontextmanager
        async def fake_client(_): yield object()
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        cart=commerce.view(self.db,1,catalog)
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'), \
                 patch.object(genie,'client',fake_client),patch.object(genie,'view',AsyncMock(return_value=cart)), \
                 patch.object(genie,'search_continuation',AsyncMock(return_value={'status':'OK','data':self.results})):
                response=await genie.chat(genie.Chat(message='find vegetarian golden lentil millet without soy'),request,'1','owner')
                frames=[part async for part in response.body_iterator]
            recommendation=[frame for frame in frames if frame.startswith('event: recommendations\n')]
            self.assertEqual(len(recommendation),1)
            self.assertFalse(any(frame.startswith('event: grounded_recommendations\n') for frame in frames))
            payload=json.loads(next(line[6:] for line in recommendation[0].splitlines() if line.startswith('data: ')))
            self.assertTrue(payload['read_only'])
            self.assertEqual(payload['grounded_evidence']['request_requirements']['values']['request_allergens'],['soy'])
            self.assertEqual(payload['restaurants'][0]['matching_dishes'][0]['grounding_status'],'CONDITIONAL')
            self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])
        finally: genie.SESSIONS.pop('owner',None)

    async def test_recovered_request_researches_and_issues_fresh_owner_bound_context(self):
        req=assurance.food_continuation.FoodContinuation(food_query='Golden Lentil Millet',requested_diet='jain')
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req)
        first=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
        c=first['request_intelligence']['clarification']
        answered=assurance.answer_quantity(self.db,self.owner,context_id=ref['context_id'],request_id=first['request_id'],
            expected_revision=first['draft_revision'],clarification_id=c['clarification_id'],quantity=2)
        renewed={'uid':1,'token':'synthetic','lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
        other={'uid':2,'token':'synthetic','lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
        genie.SESSIONS.update(renewed=renewed,other=other)
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/requests/resume',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        @asynccontextmanager
        async def fake_client(_): yield object()
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        cart=commerce.view(self.db,1,catalog)
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'), \
                 patch.object(genie,'client',fake_client),patch.object(genie,'view',AsyncMock(return_value=cart)), \
                 patch.object(genie,'search_continuation',AsyncMock(return_value={'status':'OK','data':self.results})):
                body=genie.ResumeRequest(expected_revision=answered['draft_revision'])
                with self.assertRaises(HTTPException):
                    await genie.resume_commerce_request(answered['request_id'],body,request,'1','other')
                restored=await genie.resume_commerce_request(answered['request_id'],body,request,'1','renewed')
                self.assertEqual(restored['request_id'],answered['request_id'])
                self.assertNotEqual(restored['context_id'],answered['context_id'])
                self.assertEqual(restored['draft_revision'],answered['draft_revision'])
                self.assertTrue(restored['read_only'])
                self.assertEqual(restored['candidates'][0]['quantity'],2)
                self.assertEqual(assurance.verify(self.db,renewed,{'context_id':answered['context_id'],'candidate_ids':['ck-103'],'quantity':2})['status'],'REJECTED')
                with self.assertRaises(HTTPException):
                    await genie.resume_commerce_request(answered['request_id'],genie.ResumeRequest(expected_revision=1),request,'1','renewed')
        finally:
            genie.SESSIONS.pop('renewed',None); genie.SESSIONS.pop('other',None)

    async def test_order_review_preserves_incompatible_cart_and_blocks_stale_checkout(self):
        with connect(self.db) as db:
            commerce.settings(db,2)
            db.execute("INSERT INTO cart_items(user_id,dish_id,quantity) VALUES(2,'ck-100',1)")
        with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
        preview=commerce.preview(self.db,2,catalog)
        owner={'uid':2,'token':'synthetic','lock':asyncio.Lock(),'approval':'NO_PENDING_PREVIEW'}
        req=assurance.food_continuation.FoodContinuation(requested_diet='jain')
        ref=assurance.issue(self.db,owner,self.results,requirements=req)
        evidence=assurance.verify(self.db,owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
        c=evidence['request_intelligence']['clarification']
        evidence=assurance.answer_quantity(self.db,owner,context_id=ref['context_id'],request_id=evidence['request_id'],
            expected_revision=evidence['draft_revision'],clarification_id=c['clarification_id'],quantity=1)
        genie.SESSIONS['owner2']=owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/recommendations/requirements/review',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        body=genie.RequestRequirementsReview(context_id=evidence['context_id'],request_id=evidence['request_id'],
                    expected_revision=evidence['draft_revision'],expected_cart_version=evidence['cart_version'])
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                review=await genie.review_request_requirements(body,request,'1','owner2')
                self.assertFalse(review['proposals'][0]['review']['snapshot']['checkout_ready'])
                result=proposals.apply(self.db,2,review['proposals'][0]['proposal_id'])
                self.assertFalse(result['checkout_ready'])
                with connect(self.db) as db:
                    self.assertEqual(commerce.rows(db,2),{'ck-100':1})
                with self.assertRaises(commerce.Rejected): commerce.place(self.db,2,catalog,preview['confirmation_id'])
                with self.assertRaises(commerce.Rejected): commerce.preview(self.db,2,catalog)
        finally: genie.SESSIONS.pop('owner2',None)

    async def test_requirement_review_fails_after_concurrent_draft_change(self):
        req=assurance.food_continuation.FoodContinuation(request_allergens=['soy'])
        ref=assurance.issue(self.db,self.owner,self.results,requirements=req)
        first=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
        c=first['request_intelligence']['clarification']
        current=assurance.answer_quantity(self.db,self.owner,context_id=ref['context_id'],request_id=first['request_id'],
            expected_revision=first['draft_revision'],clarification_id=c['clarification_id'],quantity=1)
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        self.other.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        genie.SESSIONS.update(owner=self.owner,other=self.other)
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/recommendations/requirements/review',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        body=genie.RequestRequirementsReview(context_id=current['context_id'],request_id=current['request_id'],
                    expected_revision=current['draft_revision'],expected_cart_version=current['cart_version'])
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'):
                with self.assertRaises(HTTPException):
                    await genie.review_request_requirements(body,request,'1','other')
                review=await genie.review_request_requirements(body,request,'1','owner')
                state=current['request_intelligence']['state']; state['revision']+=1
                assurance.request_store.revise(self.db,1,current['request_id'],current['draft_revision'],state)
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,review['proposals'][0]['proposal_id'])
                with connect(self.db) as db: self.assertEqual(commerce.settings(db,1)['request_allergens'],[])
        finally:
            genie.SESSIONS.pop('owner',None); genie.SESSIONS.pop('other',None)

    def test_selection_review_rejects_catalog_and_request_changes_before_commit(self):
        for change in ('catalog','request'):
            with self.subTest(change=change):
                req=assurance.food_continuation.FoodContinuation()
                ref=assurance.issue(self.db,self.owner,self.results,requirements=req)
                evidence=assurance.verify(self.db,self.owner,{'context_id':ref['context_id'],'candidate_ids':['ck-103']})
                c=evidence['request_intelligence']['clarification']
                updated=assurance.answer_quantity(self.db,self.owner,context_id=ref['context_id'],request_id=evidence['request_id'],
                    expected_revision=1,clarification_id=c['clarification_id'],quantity=1)
                ctx=self.owner['recommendation_context']
                review=proposals.create(self.db,1,'recommendation_selection',expected_state_hash=ctx['fingerprint'],
                    expected_cart_version=ctx['cart_version'],recommendation={'candidate_id':'ck-103','quantity':1,
                    'request_id':ctx['request_id'],'request_revision':ctx['draft_revision'],
                    'requirements':ctx['requirements'],'intent_revision':ctx['intent_revision']})
                token=review['proposals'][0]['proposal_id']
                if change=='catalog':
                    with connect(self.db) as db:
                        db.execute("UPDATE development_catalog SET restaurants=replace(restaurants, 'Golden Lentil Millet', 'Changed menu item') WHERE id=1")
                else:
                    state=updated['request_intelligence']['state']; state['revision']+=1
                    assurance.request_store.revise(self.db,1,ctx['request_id'],ctx['draft_revision'],state)
                with self.assertRaises(commerce.Rejected): proposals.apply(self.db,1,token)
                with closing(connect(self.db)) as db: catalog=commerce.catalog(db)
                self.assertEqual(commerce.view(self.db,1,catalog)['items'],[])

    def test_persisted_request_revision_invalidates_existing_references(self):
        request=assurance.food_continuation.FoodContinuation(requested_diet='jain')
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=request,now=10)
        before=self.check(['ck-103'])
        request_id=before['request_id']
        state=before['request_intelligence']['state']
        state['revision']=2
        assurance.request_store.revise(self.db,1,request_id,1,state)
        self.assertEqual(self.check(['ck-103'])['reason'],'request_changed')
        with self.assertRaises(commerce.Rejected):
            assurance.request_store.read(self.db,2,request_id)

    def test_request_allergen_eta_and_unsupported_category_do_not_become_safe_facts(self):
        cases=[({'request_allergens':['milk'],'max_eta_minutes':20},'UNKNOWN'),
               ({'spice_required':True},'UNKNOWN'),
               ({'catalog_context':'lunch'},'CONDITIONAL')]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                req=assurance.food_continuation.FoodContinuation(**fields)
                self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
                self.assertEqual(self.check(['ck-103'])['candidates'][0]['status'],expected)
        with self.assertRaises(ValueError):
            assurance.issue(self.db,self.owner,self.results,requirements={'requested_diet':'veg'},now=10)

    def test_request_spice_conflict_cannot_weaken_saved_restrictions(self):
        req=assurance.food_continuation.FoodContinuation(min_spice_level=3)
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
        self.assertEqual(self.check(['ck-103'])['candidates'][0]['status'],'REJECTED')
        req=assurance.food_continuation.FoodContinuation(request_allergens=['peanut'])
        self.ref=assurance.issue(self.db,self.owner,self.results,requirements=req,now=10)
        self.assertEqual(self.check(['ck-101'])['candidates'][0]['status'],'UNKNOWN')

    def test_price_and_availability_changes_invalidate_context(self):
        for field,value in [('price_paise',21000),('available',False)]:
            with self.subTest(field=field):
                self.ref=assurance.issue(self.db,self.owner,self.results,now=10)
                with connect(self.db) as db:
                    restaurants=json.loads(db.execute('SELECT restaurants FROM development_catalog WHERE id=1').fetchone()[0])
                    target=next(d for r in restaurants for d in r['dishes'] if d['id']=='ck-103')
                    target[field]=value
                    db.execute('UPDATE development_catalog SET restaurants=? WHERE id=1',(json.dumps(restaurants),))
                self.assertEqual(self.check(['ck-103'])['status'],'STALE')

    def test_preference_ranking_keeps_unknown_spice_last(self):
        results={'restaurants':[{'id':'v-21','matching_dishes':[{'id':x} for x in ('ck-101','ck-100','ck-105','ck-103')]}]}
        ref=assurance.issue(self.db,self.other,results,now=10)
        p={'context_id':ref['context_id'],'candidate_ids':ref['candidate_ids'],
           'ranking':'closest_spice','spice_preference':2}
        evidence=assurance.verify(self.db,self.other,p,now=11)
        self.assertEqual([r['candidate_id'] for r in evidence['candidates']],['ck-103','ck-105','ck-100','ck-101'])
        self.assertIn('unknown',evidence['candidates'][-1]['ranking_reason'])
        with self.assertRaises(ValidationError): assurance.verify(self.db,self.other,{**p,'spice_preference':None},now=11)

    async def test_explicit_selection_revalidates_and_uses_existing_cart_call(self):
        self.ref=assurance.issue(self.db,self.owner,self.results,allow_selection=True)
        self.owner.update(token='synthetic',lock=asyncio.Lock(),approval='NO_PENDING_PREVIEW')
        genie.SESSIONS['owner']=self.owner
        request=Request({'type':'http','method':'POST','scheme':'http','path':'/api/genie/cart',
                         'query_string':b'','headers':[(b'host',b'localhost')]})
        @asynccontextmanager
        async def client(_token): yield object()
        tool=AsyncMock(return_value={'status':'OK','message':'added','data':{}})
        try:
            with patch.object(genie,'DB',self.db),patch.object(genie,'require_resolved'), \
                 patch.object(genie,'client',client),patch.object(genie,'call',tool), \
                 patch.object(genie,'view',AsyncMock(return_value={'items':[]})):
                body=genie.CartEdit(dish_id='ck-103',quantity=1,operation='add',expected_cart_version=0,
                                    recommendation_context=self.ref['context_id'])
                result=await genie.edit_cart(body,request,'1','owner')
                self.assertEqual(result['result']['status'],'OK')
                self.assertEqual(tool.await_args.args[1],'add_to_cart')
                self.assertEqual(tool.await_args.args[2]['expected_cart_version'],0)
                self.assertNotIn('recommendation_context',tool.await_args.args[2])
                with connect(self.db) as db: db.execute('UPDATE users SET budget=100 WHERE id=1')
                with self.assertRaises(HTTPException): await genie.edit_cart(body,request,'1','owner')
                self.assertEqual(tool.await_count,1)
        finally: genie.SESSIONS.pop('owner',None)
