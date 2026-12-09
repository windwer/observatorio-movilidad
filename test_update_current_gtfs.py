import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'scripts'))
import engine  # noqa: E402
import update_current_gtfs as updater  # noqa: E402
from test_engine import sample_gtfs  # noqa: E402


class UpdateCurrentGtfsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / 'data' / 'observatorio.sqlite3'
        engine.connect(self.db).close()
        self.payload = sample_gtfs()

    def tearDown(self):
        self.tmp.cleanup()

    def feeds(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute('SELECT operator, snapshot_date FROM feeds ORDER BY id').fetchall()
        finally:
            conn.close()

    def test_imports_then_skips_an_unchanged_feed(self):
        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', return_value=self.payload):
            first = updater.run(self.db, ['irunbus'], today=date(2026, 9, 30))
            second = updater.run(self.db, ['irunbus'], today=date(2026, 10, 1))
        self.assertEqual(first['operators'][0]['state'], 'imported')
        self.assertEqual(second['operators'][0]['state'], 'unchanged')
        self.assertTrue(second['ok'])
        self.assertEqual(self.feeds(), [('irunbus', '2026-09-30')])

    def test_keep_identical_records_one_snapshot_per_day(self):
        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', return_value=self.payload):
            updater.run(self.db, ['irunbus'], today=date(2026, 9, 30))
            again = updater.run(self.db, ['irunbus'], today=date(2026, 10, 1), keep_identical=True)
            same_day = updater.run(self.db, ['irunbus'], today=date(2026, 10, 1), keep_identical=True)
        self.assertEqual(again['operators'][0]['state'], 'imported')
        self.assertEqual(same_day['operators'][0]['state'], 'already_imported')
        self.assertEqual(len(self.feeds()), 2)

    def test_one_failing_publisher_does_not_stop_the_others(self):
        def fetch(operator):
            if operator == 'irunbus':
                raise TimeoutError('timed out')
            return self.payload

        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', side_effect=fetch):
            report = updater.run(self.db, ['irunbus', 'ekialdebus'], today=date(2026, 9, 30))
        states = {item['operator']: item['state'] for item in report['operators']}
        self.assertEqual(states, {'irunbus': 'error', 'ekialdebus': 'imported'})
        self.assertIn('TimeoutError', report['operators'][0]['error'])
        self.assertFalse(report['ok'])

    def test_backup_is_a_consistent_copy_taken_before_writing(self):
        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', return_value=self.payload):
            report = updater.run(self.db, ['irunbus'], backup_dir=self.root / 'backups', today=date(2026, 9, 30))
        backup = Path(report['backup'])
        self.assertTrue(backup.is_file())
        conn = sqlite3.connect(backup)
        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM feeds').fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(len(self.feeds()), 1)

    def test_main_writes_report_and_exit_code(self):
        report_path = self.root / 'logs' / 'report.json'
        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', side_effect=OSError('offline')):
            code = updater.main(['--db', str(self.db), '--operators', 'irunbus', '--report', str(report_path)])
        self.assertEqual(code, 1)
        report = json.loads(report_path.read_text(encoding='utf-8'))
        self.assertEqual(report['operators'][0]['state'], 'error')

    def test_main_refuses_missing_database_and_published_release(self):
        self.assertEqual(updater.main(['--db', str(self.root / 'missing.sqlite3')]), 1)
        (self.db.parent / 'release-manifest.json').write_text('{}', encoding='utf-8')
        with mock.patch.object(updater.source_fetch, 'fetch_gtfs', return_value=self.payload) as fetch:
            self.assertEqual(updater.main(['--db', str(self.db), '--operators', 'irunbus']), 1)
        fetch.assert_not_called()
        self.assertEqual(self.feeds(), [])

    def test_every_downloadable_operator_is_in_the_catalogue(self):
        self.assertEqual(set(updater.available_operators()), set(updater.source_fetch.GTFS_URLS))


if __name__ == '__main__':
    unittest.main()
