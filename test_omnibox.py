"""Offline unit tests for English/Hinglish Omnibox command parser and slot conflict checker."""
import unittest
import omnibox


class OmniboxUnitTests(unittest.TestCase):
    def test_dbms_week3_sql_joins_exact_45_minute_split_and_no_build_job(self):
        cmd = (
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
            'I have 45 minutes tomorrow.'
        )
        notes = (
            'An INNER JOIN keeps matching rows only. A LEFT JOIN preserves all left rows with NULL on the right. '
            'Filtering a right-table column in WHERE drops NULL rows and turns LEFT JOIN into INNER JOIN.'
        )
        plan = omnibox.parse_command(cmd, supplied_notes=notes, now='2026-12-25T15:00:00+05:30')
        self.assertEqual(plan['course'], 'DBMS')
        self.assertEqual(plan['week_label'], 'Week 3')
        self.assertIn('SQL joins', plan['topic'])
        self.assertTrue(plan['wants_study'])
        self.assertTrue(plan['wants_create'])
        self.assertFalse(plan['wants_build'])
        self.assertIn('Optional exam-app suggestion (not queued)', plan['optional_exam_suggestion'])
        self.assertFalse(plan['missing_notes'])

        # 45 minutes tomorrow at 7 pm -> 30 min SQL practice + 15 min reel review
        self.assertEqual(len(plan['planned_slots']), 2)
        s1, s2 = plan['planned_slots']
        self.assertEqual(s1['duration_minutes'], 30)
        self.assertIn('2026-12-26 19:00:00 IST', s1['starts_ist'])
        self.assertEqual(s2['duration_minutes'], 15)
        self.assertIn('2026-12-26 19:30:00 IST', s2['starts_ist'])

    def test_hinglish_kal_shaam_baje_and_conflict_suggestion_without_moving_existing(self):
        existing = [dict(
            id=7,
            title='PDSA Graph Traversal',
            starts_at='2026-12-26T19:00:00+05:30',
            duration_minutes=45,
            status='Planned',
        )]
        plan = omnibox.parse_command(
            'Finished PDSA Week 4 on Dijkstra shortest path. Schedule practice kal shaam 7 baje.',
            supplied_notes='Dijkstra requires non-negative edge weights and uses a min-priority queue.',
            now='2026-12-25T18:00:00+05:30',
            existing_slots=existing,
        )
        self.assertIsNotNone(plan['conflict'])
        self.assertEqual(plan['conflict']['id'], 7)
        self.assertNotEqual(plan['conflict']['suggested_starts_ist'], '2026-12-26 19:00:00 IST')
        self.assertIn('2026-12-26', plan['conflict']['suggested_starts_ist'])

    def test_followup_remembers_active_topic_and_missing_notes_detected(self):
        no_notes = omnibox.parse_command(
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Schedule practice tomorrow at 7 pm.',
            supplied_notes='',
            now='2026-12-25T15:00:00+05:30',
        )
        self.assertTrue(no_notes['missing_notes'])
        self.assertEqual(len(no_notes['planned_slots']), 1)

        follow = omnibox.parse_command(
            'Make this a 30-second Hinglish reel too',
            now='2026-12-25T15:10:00+05:30',
            last_context={'active_topic': 'SQL joins', 'course': 'DBMS', 'week_label': 'Week 3', 'source_id': 11},
        )
        self.assertTrue(follow['wants_create'])
        self.assertFalse(follow['wants_study'])
        self.assertEqual(follow['reusable_source_id'], 11)
        self.assertEqual(follow['topic'], 'SQL joins')

    def test_repair7_small_and_standard_time_budgets_and_conflict(self):
        notes = 'LEFT JOIN preserves all left rows even without any right match.'
        existing_conflict = [dict(
            id=99,
            title='Existing DBMS Quiz',
            starts_at='2026-12-26T19:00:00+05:30',
            duration_minutes=30,
            status='Planned',
        )]
        for mins in (10, 15, 20, 25, 30, 45, 60):
            cmd = (
                f'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
                f'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on the mistake beginners make with LEFT JOIN. '
                f'I have {mins} minutes tomorrow.'
            )
            plan = omnibox.parse_command(cmd, supplied_notes=notes, now='2026-12-25T15:00:00+05:30')
            total_planned = sum(s['duration_minutes'] for s in plan['planned_slots'])
            self.assertLessEqual(total_planned, mins, f'Overbooked {total_planned}m for {mins}m budget!')
            self.assertEqual(total_planned, mins)
            if mins < 25:
                self.assertEqual(len(plan['planned_slots']), 1)
                self.assertTrue(plan['deferred_tasks'])
                self.assertTrue(plan['budget_choice_available'])
            elif mins == 45:
                self.assertEqual([s['duration_minutes'] for s in plan['planned_slots']], [30, 15])
                self.assertEqual(plan['deferred_tasks'], [])
            else:
                self.assertEqual(len(plan['planned_slots']), 2)
                self.assertEqual(plan['deferred_tasks'], [])

        # Also test small budget (15m) colliding with an existing 7 pm calendar slot
        conf_plan = omnibox.parse_command(
            'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
            'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. I have 15 minutes tomorrow.',
            supplied_notes=notes,
            now='2026-12-25T15:00:00+05:30',
            existing_slots=existing_conflict,
        )
        self.assertEqual(sum(s['duration_minutes'] for s in conf_plan['planned_slots']), 15)
        self.assertIsNotNone(conf_plan['conflict'])
        self.assertEqual(conf_plan['conflict']['id'], 99)
        self.assertNotEqual(conf_plan['conflict']['suggested_starts_ist'], '2026-12-26 19:00:00 IST')

    def test_whole_time_budget_only_just_combined_hours_minutes_and_unclear_wording(self):
        notes = 'LEFT JOIN preserves all left rows even without any right match.'
        wording_cases = (
            ('I have 15 minutes tomorrow.', 15, False),
            ('I have only 15 minutes tomorrow.', 15, False),
            ('I have just 15 minutes tomorrow.', 15, False),
            ('I only have 20 mins tomorrow.', 20, False),
            ('I have 1 hour 30 minutes tomorrow.', 90, False),
            ('I have only 1 hour and 30 minutes tomorrow.', 90, False),
            ('I have an hour and a half tomorrow.', 90, False),
            ('I have half an hour tomorrow.', 30, False),
            ('I have only a little time tomorrow.', None, True),
            ('I have 15 or 30 minutes tomorrow.', None, True),
            ('I am short on time tomorrow.', None, True),
        )
        for phrase, expected_mins, expect_unclear in wording_cases:
            cmd = (
                'I finished DBMS Week 3 on SQL joins. Here are my notes. Record the lecture, prepare revision questions, '
                'schedule practice tomorrow at 7 pm and draft a 30-second Hinglish reel on LEFT JOIN. ' + phrase
            )
            plan = omnibox.parse_command(cmd, supplied_notes=notes, now='2026-12-26T10:00:00+05:30')
            # Reel's 30-second duration stays completely separate from study time budget
            self.assertEqual(plan['duration_sec'], 30)
            self.assertEqual(plan['budget_minutes'], expected_mins, f'Mismatch on {phrase!r}')
            self.assertEqual(plan['budget_unclear'], expect_unclear, f'Unclear flag mismatch on {phrase!r}')
            if expect_unclear:
                self.assertEqual(plan['planned_slots'], [])
                self.assertTrue(plan['budget_prompt'])
            else:
                self.assertEqual(sum(s['duration_minutes'] for s in plan['planned_slots']), expected_mins)


if __name__ == '__main__':
    unittest.main()
