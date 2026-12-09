"""Public analysis jobs: per-client budget, parameter normalisation and creator cancellation."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

import analysis_jobs
import app
import engine
from test_engine import sample_gtfs


def client_request(host='203.0.113.7', headers=None):
    return SimpleNamespace(client=SimpleNamespace(host=host), headers=headers or {})


class CancelTokens(unittest.TestCase):
    def test_only_creator_receives_token_and_can_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.sqlite3'
            created = analysis_jobs.enqueue(path, 'network_coverage', {'x': 1}, 'r', 'm', 5)
            reused = analysis_jobs.enqueue(path, 'network_coverage', {'x': 1}, 'r', 'm', 5)
            self.assertTrue(created['cancel_token'])
            self.assertTrue(reused['reused'])
            self.assertNotIn('cancel_token', reused)
            with self.assertRaises(PermissionError):
                analysis_jobs.cancel(path, created['id'], token='not-the-token')
            self.assertEqual(analysis_jobs.get(path, created['id'])['status'], 'pending')
            self.assertEqual(analysis_jobs.cancel(path, created['id'], token=created['cancel_token'])['status'], 'cancelled')
            self.assertIsNone(analysis_jobs.cancel(path, 'missing', token='anything'))

    def test_legacy_state_database_gains_token_column(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legacy.sqlite3'
            import sqlite3
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE analysis_jobs(id TEXT PRIMARY KEY,kind TEXT NOT NULL,params_json TEXT NOT NULL,
                cache_key TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,started_at TEXT,completed_at TEXT,
                result_json TEXT,error TEXT,cancel_requested INTEGER NOT NULL DEFAULT 0)""")
            conn.commit(); conn.close()
            job = analysis_jobs.enqueue(path, 'network_coverage', {}, 'r', 'm', 5)
            self.assertEqual(analysis_jobs.cancel(path, job['id'], token=job['cancel_token'])['status'], 'cancelled')


class PublicJobEndpoints(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = root / 'db.sqlite3'
        conn = engine.connect(self.db)
        engine.ingest(conn, sample_gtfs(), 'irunbus', '2026-09-30', 'test.zip')
        conn.close()
        self.config = replace(app.CONFIG, db=self.db, state_db=root / 'state.sqlite3', job_rate_per_minute=3,
                              max_pending_jobs=50, min_year=2024, max_year=2035)
        self.patches = [patch.object(app, 'DB', self.db), patch.object(app, 'CONFIG', self.config),
                        patch.object(app, 'require_analysis_worker'),
                        patch.object(app, 'current_identity', return_value='fixture'),
                        patch.dict(app._JOB_RATE, clear=True)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def task(self, request=None, **fields):
        body = app.TaskRequest(**{'kind': 'service_coverage', 'operator': 'irunbus', 'day': '2026-10-16',
                                  'hour_start': 420, 'hour_end': 540, **fields})
        return app.create_task(body, request or client_request(), True)

    def assertStatus(self, status, call, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.status_code, status)
        return caught.exception

    def test_irrelevant_fields_do_not_create_distinct_jobs(self):
        first = self.task(route_id='anything', minutes=5, old_day='2025-01-01')
        second = self.task(route_id='other', minutes=10, new_day='2026-01-01')
        self.assertEqual(first['id'], second['id'])
        self.assertTrue(second['reused'])
        conn = analysis_jobs.connect(self.config.state_db)
        try:
            stored = json.loads(conn.execute('SELECT params_json FROM analysis_jobs WHERE id=?',
                                             (first['id'],)).fetchone()[0])
        finally:
            conn.close()
        self.assertEqual(set(stored), {'operator', 'day', 'hour_start', 'hour_end'})

    def test_new_jobs_are_limited_per_client_but_reuse_is_free(self):
        for hour in (0, 60, 120):
            self.task(hour_start=hour, hour_end=hour + 60)
        self.task(hour_start=0, hour_end=60)  # reused: does not consume budget
        error = self.assertStatus(429, self.task, hour_start=180, hour_end=240)
        self.assertEqual(error.headers['Retry-After'], '60')
        # Another client keeps its own budget.
        self.assertFalse(self.task(client_request('198.51.100.9'), hour_start=180, hour_end=240)['reused'])

    def test_service_coverage_requires_whole_hours(self):
        self.assertStatus(400, self.task, hour_start=421, hour_end=540)

    def test_dates_outside_analysable_years_are_rejected(self):
        self.assertStatus(400, self.task, day='1999-01-01')
        self.assertStatus(400, self.task, day='xx-xx-xxxx')
        self.assertStatus(400, self.task, kind='compare_routes', old_day='2025-10-16', new_day='2099-10-16')

    def test_network_coverage_route_must_exist(self):
        body = app.NetworkAnalysisRequest(operator='irunbus', day='2026-10-16', route_id='r1', minutes=10)
        self.assertEqual(app.create_analysis_job(body, client_request(), True)['kind'], 'network_coverage')
        unknown = app.NetworkAnalysisRequest(operator='irunbus', day='2026-10-16', route_id='nope', minutes=10)
        self.assertStatus(400, app.create_analysis_job, unknown, client_request(), True)

    def test_creator_cancels_with_token_and_others_need_admin(self):
        job = self.task()
        with patch.object(app, 'ADMIN_PASSWORD', 'A-strong-local-administration-password'), \
                patch.object(app, 'PASSWORD', None):
            self.assertStatus(401, app.cancel_analysis_job, job['id'], client_request(), None)
            self.assertStatus(403, app.cancel_analysis_job, job['id'],
                              client_request(headers={'x-job-cancel-token': 'wrong'}), None)
            cancelled = app.cancel_analysis_job(
                job['id'], client_request(headers={'x-job-cancel-token': job['cancel_token']}), None)
        self.assertEqual(cancelled['status'], 'cancelled')


if __name__ == '__main__':
    unittest.main()
