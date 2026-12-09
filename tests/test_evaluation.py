import json
from pathlib import Path
import tempfile
import unittest

from manualpilot.evaluation import run, assess_contract, render_report


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.output=Path(cls.temp.name)/'evaluation'
        cls.report=run(cls.output)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_all_flows_and_manual_review_are_distinct(self):
        self.assertEqual(self.report['contracts_met'],8)
        self.assertEqual(self.report['live_api_calls'],0)
        self.assertIsNone(self.report['model_accuracy'])
        review=json.loads((self.output/'human_review.json').read_text(encoding='utf-8'))
        self.assertEqual(len(review),8)
        self.assertTrue(all(r['review_status']=='pending' and r['factual_correct'] is None for r in review))
        task=json.loads((self.output/'cases/FLOW_CHECK_001/task.json').read_text(encoding='utf-8'))
        self.assertEqual(task['answer_run']['mode'],'scripted_fixture')
        self.assertEqual(task['provenance']['paid_api_calls'],0)
        self.assertTrue(all(c['usage'] is None for c in task['calls']))

    def test_semantic_negative_control_is_not_reported_as_semantic_success(self):
        case=next(r for r in self.report['cases'] if r['control']=='semantic_negative')
        self.assertTrue(case['mechanical_checks']['citation_contract'])
        self.assertIsNone(case['semantic_correctness'])
        self.assertEqual(case['semantic_review_status'],'pending')
        self.assertIn('不是模型准确率',render_report(self.report))

    def test_failed_status_or_trace_cannot_be_counted_as_pass(self):
        actual={'status':'failed','events':[],'call_attempts':1,'messages':[{}]}
        expected={'status':'completed','turn_statuses':['completed'],'actions':['search','answer'],
                  'calls':3,'user_message_count':1}
        result=assess_contract(actual,expected,['failed'],2)
        self.assertFalse(result['contract_expectation_met'])
        self.assertFalse(result['mechanical_checks']['script_exhausted'])

    def test_output_never_overwrites_previous_run(self):
        before=(self.output/'report.json').read_bytes()
        with self.assertRaises(FileExistsError):
            run(self.output)
        self.assertEqual((self.output/'report.json').read_bytes(),before)


if __name__=='__main__':
    unittest.main()
