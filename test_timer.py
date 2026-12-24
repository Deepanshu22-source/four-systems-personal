"""Offline unit tests for H11 study timer and Asia/Kolkata midnight splitting."""
from datetime import date
import unittest
import study_timer
from workflows import week_summary


class StudyTimerUnitTests(unittest.TestCase):
    def test_midnight_spanning_session_in_asia_kolkata_excludes_pauses_and_separates_estimates(self):
        # Session starts 23:30 IST on 2026-12-24, pauses 23:50 IST (20m active),
        # resumes 00:10 IST on 2026-12-25 (20m break across midnight excluded),
        # and stops 00:35 IST on 2026-12-25 (25m active) -> 45 active minutes total.
        segments = [
            {'start': '2026-12-24T23:30:00+05:30', 'end': '2026-12-24T23:50:00+05:30'},
            {'start': '2026-12-25T00:10:00+05:30', 'end': '2026-12-25T00:35:00+05:30'},
        ]
        by_day = study_timer.split_segments_by_day(segments)
        self.assertEqual(by_day, {'2026-12-24': 1200, '2026-12-25': 1500})

        # Uninterrupted segment crossing midnight IST (23:45 IST -> 00:15 IST = 15m + 15m)
        continuous = [{'start': '2026-12-24T23:45:00+05:30', 'end': '2026-12-25T00:15:00+05:30'}]
        self.assertEqual(study_timer.split_segments_by_day(continuous), {'2026-12-24': 900, '2026-12-25': 900})

        sessions = [dict(
            id=1,
            topic='DBMS · Indexing',
            state='Completed',
            started_at='2026-12-24T23:30:00+05:30',
            ended_at='2026-12-25T00:35:00+05:30',
            active_seconds=2700,
            estimated_minutes=60,
            segments=segments,
        )]

        # Window ending 2026-12-25 covers both days -> full 45 min observed, 60 min estimate kept separate
        stat_both = study_timer.summarize_window(date(2026, 12, 25), sessions)
        self.assertEqual(stat_both['observed_seconds'], 2700)
        self.assertEqual(stat_both['observed_label'], '45 min')
        self.assertEqual(stat_both['estimated_minutes'], 60)

        report = week_summary(date(2026, 12, 25), [], [], [], [], (), sessions)
        self.assertIn('Observed study time (timer, excluding pauses): 45 min across 1 session(s) (DBMS · Indexing: 45 min)', report)
        self.assertIn('Planned study estimate (unverified estimate, separate from observed timer): 60 min across 1 session(s)', report)

        # Window starting 2026-12-25 (ending 2026-12-31) includes ONLY the 25 active minutes after midnight IST!
        stat_after_midnight = study_timer.summarize_window(date(2026, 12, 31), sessions)
        self.assertEqual(stat_after_midnight['observed_seconds'], 1500)
        self.assertEqual(stat_after_midnight['observed_label'], '25 min')
