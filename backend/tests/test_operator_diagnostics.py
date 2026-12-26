import unittest
from tools.groq_contract_check import safe_assistant_text, safe_cart_summary, safe_mutation_diagnostic
from backend.genie import mutation_diagnostic


class OperatorDiagnosticsTest(unittest.TestCase):
    def test_mutation_diagnostics_never_echo_untrusted_fields(self):
        raw = '{"dish_id":"d4","operation":"set","quantity":2,"token":"private-test-secret"}'
        guarded = mutation_diagnostic(raw, {'status':'REJECTED', 'message':'The requested quantity or target does not match this cart edit.'}, False)
        self.assertEqual(guarded, {'mutation_sent':False, 'category':'QUANTITY_ARGUMENT_MISMATCH', 'dish_id':'d4', 'operation':'set', 'quantity':2})
        self.assertNotIn('private-test-secret', str(guarded))
        unsafe = {'dish_id':'private-test-address', 'category':'private-test-secret', 'mutation_sent':True, 'token':'private-test-token'}
        self.assertEqual(safe_mutation_diagnostic(unsafe), {'mutation_sent':True})
        self.assertEqual(mutation_diagnostic('[]', {'status':'REJECTED'}, False)['category'], 'INVALID_ARGUMENTS')
        self.assertEqual(mutation_diagnostic('{"operation":[]}', {'status':'REJECTED', 'code':[]}, False),
                         {'mutation_sent':False, 'category':'OTHER'})
        self.assertIsNone(safe_mutation_diagnostic({'operation':[], 'category':[]}))
    def test_sensitive_looking_content_is_not_printed(self):
        for text in ('Authorization: Bearer fixture-secret-value', 'cookie: fixture-cookie-value',
                     'My address is private-example'):
            with self.subTest(text=text):
                result = safe_assistant_text(text)
                self.assertNotIn('fixture-secret-value', result)
                self.assertNotIn('fixture-cookie-value', result)
                self.assertNotIn('private-example', result)
        self.assertNotIn('gsk_fixture_ABC123', safe_assistant_text('token gsk_fixture_ABC123'))
        self.assertEqual(safe_assistant_text('Which dish should I update?'), '[assistant text present; content withheld]')
        self.assertEqual(safe_assistant_text(''), '[no assistant text]')
        self.assertNotIn('private-value.with-dots', safe_assistant_text('private-value.with-dots'))

    def test_cart_diagnostics_are_allowlisted(self):
        cart = {'items':[{'dish_id':'d4', 'quantity':1, 'unit_price_paise':20000,
                          'name':'private-test-name', 'address':'private-test-address'}],
                'cart_version':3, 'total_paise':20000,
                'constraints':{'diet':'veg', 'request_diet':'veg','budget_paise':49999,
                               'profile_allergens':['peanut'], 'request_allergens':['peanut','milk']},
                'token':'private-test-token'}
        shown = safe_cart_summary(cart)
        self.assertEqual(shown['items'], [{'dish_id':'d4','quantity':1,'unit_price_paise':20000}])
        self.assertTrue(shown['profile_peanut_restricted'])
        for private in ('private-test-name','private-test-address','private-test-token'):
            self.assertNotIn(private, str(shown))

    def test_ambiguity_summary_never_echoes_untrusted_stream_content(self):
        import json
        from tools.groq_ambiguity_check import summarize_stream, validate_origin
        secret = 'private-operator-example-value'
        stream = ('event: text\ndata: ' + json.dumps({'text': 'Which item? ' + secret}) + '\n\n'
                  + 'event: tool_completed\ndata: ' + json.dumps({'token': secret}) + '\n\n'
                  + 'event: error\ndata: ' + json.dumps({'message': secret}) + '\n\n'
                  + 'event: cart\ndata: ' + json.dumps({'items':[{'dish_id':'d1','quantity':1}]}) + '\n\n')
        result = summarize_stream(stream, {'d1':1})
        self.assertEqual(result, {'question_observed':True, 'item_reference_observed':True,
                                  'error_events':1, 'tool_activity_events':1, 'cart_unchanged':True})
        self.assertNotIn(secret, str(result))
        self.assertEqual(validate_origin('http://127.0.0.1:8001'), 'http://127.0.0.1:8001')
        for origin in ('https://example.com', 'http://localhost:8001/path', 'http://user:pass@localhost'):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                validate_origin(origin)
