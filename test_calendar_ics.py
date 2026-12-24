"""Offline unit tests for H12 .ics calendar export and idempotent double-import."""
import unittest
import calendar_ics


class CalendarIcsTests(unittest.TestCase):
    def test_export_folds_utf8_lines_and_importing_twice_creates_no_duplicates(self):
        goals = [
            dict(
                id=1,
                done=0,
                updated='2026-12-25',
                title='IITM DBMS & SQL Priority (150 min) — Clear 2 due cards, finish 5 relational algebra exercises, and run 10 SQL joins.',
            ),
            dict(
                id=2,
                done=0,
                updated='2026-12-25',
                title='IITM PDSA Preparation (120 min) — Revise graph traversal, trees, and solve 5 unaided practice problems.',
            ),
            dict(
                id=3,
                done=1,
                updated='2026-12-24',
                title='Completed commitment should not be exported as open.',
            ),
        ]

        ics_first = calendar_ics.build_goals_ics(goals)
        ics_second = calendar_ics.build_goals_ics(goals)

        # Two exports of the same goals are byte-for-byte identical
        self.assertEqual(ics_first, ics_second)
        self.assertIn('\r\n', ics_first)
        for physical_line in ics_first.split('\r\n'):
            self.assertLessEqual(len(physical_line.encode('utf-8')), 75)

        # Importing twice into a calendar store creates zero duplicates
        store = {}
        calendar_ics.import_ics_into_calendar(store, ics_first)
        self.assertEqual(len(store), 2)
        calendar_ics.import_ics_into_calendar(store, ics_second)
        self.assertEqual(len(store), 2)
        self.assertNotIn('foursystems-goal-3@foursystems.local', store)

        # Adding one new goal and importing a third time yields 3 unique events (not 5)
        goals_plus_one = goals + [dict(id=4, done=0, updated='2026-12-26', title='Write exam_retry.py edge-case unit tests')]
        ics_third = calendar_ics.build_goals_ics(goals_plus_one)
        calendar_ics.import_ics_into_calendar(store, ics_third)
        self.assertEqual(len(store), 3)
