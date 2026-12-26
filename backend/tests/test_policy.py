import unittest
from backend.policy import DishFacts, evaluate

class PolicyTest(unittest.TestCase):
    def test_alias_blocks_peanut(self):
        self.assertIn('ALLERGEN_MATCH', evaluate('veg', frozenset({'GroundNuts'}), DishFacts('veg', True, frozenset({'peanuts'}))).reasons)
    def test_spaced_hinglish_peanut_aliases(self):
        for restriction in ('Moong Phali', 'MUNG PHALI', 'moongfali'):
            with self.subTest(restriction=restriction):
                result = evaluate('veg', frozenset({restriction}),
                                  DishFacts('veg', False, frozenset({'groundnuts'})))
                self.assertIn('ALLERGEN_MATCH', result.reasons)

    def test_unknown_allergens_block_restricted_user(self):
        self.assertFalse(evaluate('veg', frozenset({'peanut'}), DishFacts('veg', True, None)).allowed)
    def test_unknown_is_not_empty(self):
        self.assertTrue(evaluate('veg', frozenset({'peanut'}), DishFacts('veg', True, frozenset())).allowed)
    def test_egg_diet(self):
        egg = DishFacts('egg', False, frozenset())
        self.assertFalse(evaluate('veg', frozenset(), egg).allowed)
        self.assertTrue(evaluate('eggetarian', frozenset(), egg).allowed)
        self.assertFalse(evaluate('eggetarian', frozenset(), DishFacts('meat', False, frozenset())).allowed)
    def test_jain_requires_explicit_confirmation(self):
        self.assertFalse(evaluate('jain', frozenset(), DishFacts('veg', None, frozenset())).allowed)
        self.assertTrue(evaluate('jain', frozenset(), DishFacts('veg', True, frozenset())).allowed)
    def test_unknown_dish_classification_fails_closed(self):
        self.assertFalse(evaluate('nonveg', frozenset(), DishFacts('unknown', False, frozenset())).allowed)
    def test_invalid_profile_fails_closed(self):
        self.assertFalse(evaluate('invalid', frozenset(), DishFacts('veg', True, frozenset())).allowed)
    def test_contradictory_metadata_fails_closed(self):
        self.assertFalse(evaluate('nonveg', frozenset(), DishFacts('veg', False, frozenset({'eggs'}))).allowed)
        self.assertFalse(evaluate('nonveg', frozenset(), DishFacts('meat', True, frozenset())).allowed)

if __name__ == '__main__': unittest.main()
