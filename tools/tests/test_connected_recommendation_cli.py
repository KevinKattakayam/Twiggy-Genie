"""Regression for the restart runner's overwritten argparse namespace."""
import ast
from pathlib import Path
import unittest


class RecommendationRunnerArguments(unittest.TestCase):
    def test_restart_port_namespace_is_not_replaced_by_clarification_data(self):
        source=Path(__file__).resolve().parents[1]/'connected_recommendation_acceptance.py'
        tree=ast.parse(source.read_text(encoding='utf-8'))
        main=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='main')
        assignments=[node for node in ast.walk(main) if isinstance(node,ast.Name)
                     and node.id=='args' and isinstance(node.ctx,ast.Store)]
        self.assertEqual(len(assignments),1,'Command-line namespace must not be overwritten before server restart')

if __name__=='__main__': unittest.main()
