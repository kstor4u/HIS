import sqlite3
import sys
import tempfile
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from job_store import STALE_RUNNING_SECONDS, JobStore


def _request():
    return {"requestId": str(uuid.uuid4()), "serviceId": "swag", "operation": "status"}


class StaleRunningJobTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "jobs.sqlite3"
        self.store = JobStore(self.path)

    def tearDown(self):
        self.directory.cleanup()

    def _age(self, job_id, seconds):
        old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("UPDATE jobs SET updated_at=? WHERE job_id=?", (old, job_id))
            connection.commit()

    def test_abandoned_running_job_is_requeued(self):
        job, _ = self.store.enqueue(_request(), "a" * 64, b"{}")
        claimed = self.store.claim_next()
        self.assertEqual(claimed["job_id"], job["jobId"])
        self.assertIsNone(self.store.claim_next())

        self._age(job["jobId"], STALE_RUNNING_SECONDS + 5)
        again = self.store.claim_next()
        self.assertIsNotNone(again)
        self.assertEqual(again["job_id"], job["jobId"])

    def test_recent_running_job_is_left_alone(self):
        job, _ = self.store.enqueue(_request(), "b" * 64, b"{}")
        self.store.claim_next()
        self._age(job["jobId"], 30)
        self.assertIsNone(self.store.claim_next())
        self.assertEqual(self.store.get(job["jobId"])["status"], "running")


if __name__ == "__main__":
    unittest.main()
