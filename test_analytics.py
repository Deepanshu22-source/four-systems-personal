"""Offline unit tests for H09 local JSON reel analytics importer."""
import json, unittest
import analytics


class ReelAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.reels = [
            dict(id=1, kind='create', title='Overfitting in 30s', post_id='reel-overfitting-01', views='', saves=''),
            dict(id=2, kind='create', title='Bias vs Variance', post_id='reel-bias-02', views='', saves=''),
        ]

    def test_2000_views_12_saves_and_zero_view_and_unknown_metrics(self):
        payload = json.dumps({
            'posts': [
                {
                    'post_id': 'reel-overfitting-01',
                    'observed_at': '2026-12-26T18:00:00+05:30',
                    'views': 2000,
                    'saves': 12,
                    'watch_time_sec': 14800,
                    'shares': 19,
                    'follows': 4,
                    'retention_curve': {'3s': 81.5, '15s': 52.0},
                },
                {
                    'post_id': 'reel-bias-02',
                    'observed_at': '2026-12-26T18:05:00+05:30',
                    'views': 0,
                    'saves': 0,
                    'shares': 0,
                    'window': '0h-initial',
                },
            ]
        })
        plan = analytics.plan_import(payload, self.reels, [])
        self.assertEqual(len(plan['items']), 2)
        first, second = plan['items']
        self.assertEqual(first['views'], 2000)
        self.assertEqual(first['saves'], 12)
        self.assertEqual(first['rate_per_1000'], 6.0)
        self.assertEqual(first['extra']['watch_time_sec'], 14800)
        self.assertEqual(first['extra']['shares'], 19)
        self.assertEqual(first['extra']['retention_curve'], {'3s': 81.5, '15s': 52.0})

        # Zero-view case returns None rate without ZeroDivisionError
        self.assertEqual(second['views'], 0)
        self.assertIsNone(second['rate_per_1000'])
        self.assertEqual(second['extra']['window'], '0h-initial')

    def test_rejects_duplicate_observations_across_timezones_and_existing_rows(self):
        # Same instant written in IST (+05:30) and UTC (Z) in one batch must be rejected
        dup_batch = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-26T18:00:00+05:30', 'views': 2000, 'saves': 12},
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-26T12:30:00Z', 'views': 2000, 'saves': 12},
        ])
        with self.assertRaises(ValueError):
            analytics.plan_import(dup_batch, self.reels, [])

        # Duplicate against an already imported snapshot must also be rejected
        single = json.dumps([
            {'post_id': 'reel-overfitting-01', 'observed_at': '2026-12-26T12:30:00Z', 'views': 2000, 'saves': 12}
        ])
        existing = [dict(post_id='reel-overfitting-01', observed_at='2026-12-26T18:00:00+05:30')]
        with self.assertRaises(ValueError):
            analytics.plan_import(single, self.reels, existing)

    def test_rejects_unknown_post_id_or_remote_urls(self):
        bad_post = json.dumps([
            {'post_id': 'unregistered-reel', 'observed_at': '2026-12-26T18:00:00+05:30', 'views': 10, 'saves': 1}
        ])
        with self.assertRaises(ValueError):
            analytics.plan_import(bad_post, self.reels, [])
        with self.assertRaises(ValueError):
            analytics.load_export_text('', 'https://instagram.com/export.json')
