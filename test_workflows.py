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

    def test_exam_retry_missed_fixture_preserves_original_and_order(self):
        from workflows import exam_retry_missed
        original = [
            {'id': 'q1', 'correct': True},
            {'id': 'q2', 'correct': False},
            {'id': 'q3', 'correct': None},
            {'id': 'q4'},
            {'id': 'q5', 'correct': False},
        ]
        snapshot = [dict(r) for r in original]
        retry_set = exam_retry_missed(original)
        self.assertEqual([r['id'] for r in retry_set], ['q2', 'q5'])
        self.assertEqual(original, snapshot)
        self.assertEqual(exam_retry_missed([]), [])
        self.assertEqual(exam_retry_missed([{'id': 'q1', 'correct': True}, {'id': 'q2', 'correct': True}]), [])

    def test_subject_weekly_view_flags_small_sample_and_limits_reel_suggestion_to_one(self):
        from workflows import subject_weekly_view
        cards = [
            dict(id=1, course='DBMS', topic='DBMS · Joins', question='LEFT JOIN NULL?', due='2026-12-25', miss_count=2, last_misconception='Filtered right table in WHERE'),
            dict(id=2, course='PDSA', topic='PDSA · Heap', question='Heapify time?', due='2026-12-28', miss_count=1, last_misconception='Confused O(n) build with O(n log n)'),
        ]
        attempts = [
            dict(day='2026-12-24', course='DBMS', topic='DBMS · Joins', correct=0, mistake='Filtered right table in WHERE'),
            dict(day='2026-12-25', course='DBMS', topic='DBMS · Joins', correct=1, mistake=''),
        ]
        subjects, reel = subject_weekly_view(date(2026, 12, 25), cards, attempts)
        self.assertEqual(len(subjects), 2)
        self.assertTrue(subjects[0]['small_sample'])
        self.assertIsNotNone(reel)
        self.assertEqual(reel['subject'], 'DBMS')
