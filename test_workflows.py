"""Run with python3 -m unittest. No changes to your journal."""
import unittest
from datetime import date
from workflows import next_review, week_summary, validate_quiz, grade_quiz

class JournalTests(unittest.TestCase):
    def test_miss_resets_an_old_card(self):
        self.assertEqual(next_review(date(2026,12,31),False,3),(0,'2027-01-01'))

    def test_first_correct_answer(self):
        self.assertEqual(next_review(date(2026,12,24),True,0),(1,'2026-12-27'))

    def test_week_includes_today_and_six_days_before(self):
        attempts = [dict(day=day, correct=1) for day in
                    ['2026-12-17','2026-12-18','2026-12-24']]
        report = week_summary(date(2026,12,24), attempts, [], [], [])
        self.assertIn('2/2',report)

    def test_quiz_requires_exactly_one_correct_option(self):
        base = dict(
            topic='DBMS · Normalisation',
            question='Which normal form removes partial dependencies on a candidate key?',
            choice_a='1NF', choice_b='2NF', choice_c='3NF', choice_d='4NF',
            correct_option='B',
            explanation='2NF eliminates partial functional dependencies on any candidate key.',
        )
        cleaned = validate_quiz(base)
        self.assertEqual(cleaned['correct_option'], 'B')
        for bad in ('', 'AB', 'A,B', 'E', None, ['A', 'B']):
            with self.assertRaises(ValueError):
                validate_quiz({**base, 'correct_option': bad})
        with self.assertRaises(ValueError):
            validate_quiz({**base, 'choice_c': '2nf'})

    def test_quiz_grading(self):
        self.assertEqual(grade_quiz('C', 'C'), 1)
        self.assertEqual(grade_quiz('C', 'A'), 0)
        for bad in ('', 'AC', 'Z', None):
            with self.assertRaises(ValueError):
                grade_quiz('C', bad)
