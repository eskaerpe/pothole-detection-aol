import ast
import json
import re
import unittest
from pathlib import Path


class NotebookPreparationTests(unittest.TestCase):
    def test_code_parses_without_saved_outputs_or_obvious_secrets(self):
        notebook = json.loads(Path('notebooks/colab_readiness.ipynb').read_text())
        for cell in notebook['cells']:
            text = ''.join(cell['source'])
            self.assertNotRegex(text, re.compile(r'(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)'))
            if cell['cell_type'] == 'code':
                ast.parse(text)
                self.assertEqual(cell['outputs'], [])
                self.assertIsNone(cell['execution_count'])

    def test_preparation_gates_are_present(self):
        notebook = json.loads(Path('notebooks/colab_readiness.ipynb').read_text())
        text = '\n'.join(''.join(cell['source']) for cell in notebook['cells'])
        self.assertIn('No Colab execution', text)
        self.assertIn('DATA_ROOT = None', text)
        self.assertIn('RECORDS_PATH = None', text)
        self.assertIn('not', text)
