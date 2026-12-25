"""Offline unit tests for H09 local JSON reel analytics importer."""
import json, unittest
import analytics


class ReelAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.now = '2026-12-25T19:00:00+05:30'
        self.reels = [
            dict(id=1, kind='create', title='Overfitting in 30s', post_id='reel-overfitting-01', views='', saves=''),
            dict(id=2, kind='create', title='Bias vs Variance', post_id='reel-bias-02', views='', saves=''),
        ]

    def test_2000_views_12_saves_and_zero_view_and_unknown_metrics(self):
        payload = json.dumps({
            'posts': [
                {
                    'post_id': 'reel-overfitting-01',
                    'observed_at': '2026-12-24T18:00:00+05:30',
                    'views': 2000,
                    'saves': 12,
                    'watch_time_sec': 14800,
                    'shares': 19,
                    'follows': 4,
                    'retention_curve': {'3s': 81.5, '15s': 52.0},
                },
                {
                    'post_id': 'reel-bias-02',
                    'observed_at': '2026-12-24T18:05:00+05:30',
                    'views': 0,
                    'saves': 0,
                    'shares': 0,
                    'window': '0h-initial',
                },
            ]
        })
        plan = analytics.plan_import(payload, self.reels, [], now=self.now)
        self.assertEqual(len(plan['items']), 2)
        first, second = plan['items']
        self.assertEqual(first['views'], 2000)
        self.assertEqual(first['saves'], 12)
        self.assertEqual(first['rate_per_1000'], 6.0)
        self.assertFalse(first['is_noop'])
        self.assertTrue(first['updates_reel'])
        self.assertEqual(first['extra']['watch_time_sec'], 14800)
        self.assertEqual(first['extra']['shares'], 19)
        self.assertEqual(first['extra']['retention_curve'], {'3s': 81.5, '15s': 52.0})

        # Zero-view case returns None rate without ZeroDivisionError
        self.assertEqual(second['views'], 0)
        self.assertIsNone(second['rate_per_1000'])
        self.assertEqual(second['extra']['window'], '0h-initial')

    def test_identical_reimport_is_noop_while_conflicting_or_batch_duplicates_fail(self):
        # Same instant written in IST (+05:30) and UTC (Z) inside one batch must be rejected
        dup_batch = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-24T18:00:00+05:30', 'views': 2000, 'saves': 12},
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-24T12:30:00Z', 'views': 2000, 'saves': 12},
        ])
        with self.assertRaises(ValueError):
            analytics.plan_import(dup_batch, self.reels, [], now=self.now)

        existing = [dict(
            post_id='reel-overfitting-01',
            observed_at='2026-12-24T18:00:00+05:30',
            views=2000,
            saves=12,
            extra={'shares': 19},
        )]
        # Identical snapshot (even formatted in UTC Z) becomes an idempotent no-op
        identical_utc = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-24T12:30:00Z', 'views': 2000, 'saves': 12, 'shares': 19}
        ])
        noop_plan = analytics.plan_import(identical_utc, self.reels, existing, now=self.now)
        self.assertTrue(noop_plan['items'][0]['is_noop'])
        self.assertFalse(noop_plan['items'][0]['updates_reel'])

        # Conflicting metrics at the exact same timestamp must be rejected naming post_id and timestamp
        conflicting = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-24T12:30:00Z', 'views': 2500, 'saves': 12, 'shares': 19}
        ])
        with self.assertRaisesRegex(ValueError, 'reel-overfitting-01.*2026-12-24'):
            analytics.plan_import(conflicting, self.reels, existing, now=self.now)

    def test_older_snapshot_keeps_newest_metrics_and_future_beyond_tolerance_is_rejected(self):
        reels = [dict(id=1, kind='create', title='Overfitting in 30s', post_id='reel-overfitting-01', views='2000', saves='12')]
        existing = [dict(
            post_id='reel-overfitting-01',
            observed_at='2026-12-24T18:00:00+05:30',
            views=2000,
            saves=12,
            extra={},
        )]
        older_payload = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-23T18:00:00+05:30', 'views': 1000, 'saves': 9}
        ])
        older_plan = analytics.plan_import(older_payload, reels, existing, now=self.now)
        item = older_plan['items'][0]
        self.assertFalse(item['is_noop'])
        self.assertFalse(item['updates_reel'])
        self.assertEqual(item['current_views'], '2000')
        self.assertEqual(item['current_saves'], '12')

        # +5 minutes within 10-minute clock-skew tolerance succeeds
        skew_ok = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-25T19:05:00+05:30', 'views': 2100, 'saves': 14}
        ])
        ok_plan = analytics.plan_import(skew_ok, reels, existing, now=self.now)
        self.assertTrue(ok_plan['items'][0]['updates_reel'])

        # Future-dated observation (+1 day) is rejected naming post_id and timestamp
        future_bad = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-27T18:00:00+05:30', 'views': 3000, 'saves': 25}
        ])
        with self.assertRaisesRegex(ValueError, 'Future observation rejected.*reel-overfitting-01.*2026-12-27'):
            analytics.plan_import(future_bad, reels, existing, now=self.now)

    def test_rejects_unknown_post_id_or_remote_urls(self):
        bad_post = json.dumps([
            {'post_id': 'unregistered-reel', 'observed_at': '2026-12-24T18:00:00+05:30', 'views': 10, 'saves': 1}
        ])
        with self.assertRaises(ValueError):
            analytics.plan_import(bad_post, self.reels, [], now=self.now)
        with self.assertRaises(ValueError):
            analytics.load_export_text('', 'https://instagram.com/export.json')

    def test_csv_export_share_follow_rates_conflict_comparison_and_windows(self):
        csv_text = (
            'post_id,observed_at,views,saves,shares,follows,window\n'
            'reel-overfitting-01,2026-12-24T18:00:00+05:30,2000,12,20,6,48h\n'
            'reel-bias-02,2026-12-24T18:05:00+05:30,0,0,0,0,0h\n'
        )
        plan = analytics.plan_import(csv_text, self.reels, [], now=self.now)
        first, second = plan['items']
        self.assertEqual(first['rate_per_1000'], 6.0)
        self.assertEqual(first['shares_per_1000'], 10.0)
        self.assertEqual(first['follows_per_1000'], 3.0)
        self.assertIsNone(second['rate_per_1000'])
        self.assertIsNone(second['shares_per_1000'])

        # Interactive conflict mode builds side-by-side comparison instead of failing upfront
        existing = [dict(
            id=44, post_id='reel-overfitting-01', observed_at='2026-12-24T18:00:00+05:30',
            views=2000, saves=12, extra={'shares': 20},
        )]
        conflict_csv = (
            'post_id,observed_at,views,saves,shares\n'
            'reel-overfitting-01,2026-12-24T18:00:00+05:30,2400,18,22\n'
        )
        c_plan = analytics.plan_import(conflict_csv, self.reels, existing, now=self.now, allow_conflicts=True)
        self.assertTrue(c_plan['has_conflicts'])
        self.assertTrue(c_plan['items'][0]['is_conflict'])
        self.assertEqual(c_plan['items'][0]['conflict']['existing_views'], 2000)

        win = analytics.summarize_windows([
            dict(observed_at='2026-12-24T18:00:00+05:30', views=2000, saves=12, extra={'shares': 20, 'window': '48h'}),
        ], now=self.now)
        self.assertEqual(win['windows'][0]['window'], '48h')
        self.assertEqual(win['windows'][0]['sample_size'], 1)
