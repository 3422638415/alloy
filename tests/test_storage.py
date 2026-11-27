import sqlite3

from support import RepositoryTest
from alloy.models import ArenaRun, CandidateSlot, LedgerEntry
from alloy.storage import Storage


class StorageTests(RepositoryTest):
    def test_transaction_rollback_and_reopen_aggregate(self):
        db_path = self.data / "alloy.db"
        run = ArenaRun(str(self.repo), self.git("rev-parse", "HEAD"), "标题", "说明", ["true"])
        slot = CandidateSlot(run.id, "slot_a", "测试", "样例", "分支", "路径")
        entry = LedgerEntry(run.id, slot.id, "修复", "测试", "样例", True, 0, 350, 12, 0.05, "win", 8)
        with Storage(db_path) as db:
            with self.assertRaises(sqlite3.IntegrityError), db.transaction():
                db.save_run(run)
                db.save_entry(entry)
            self.assertEqual(db.list_runs(), [])
            with db.transaction():
                db.save_run(run)
                db.save_candidate(slot)
                db.save_entry(entry)
            self.assertEqual(db.list_entries(), [])
            self.assertEqual(db.ledger_summary(), [])
            run.revealed = True
            run.status = "cleaned"
            db.save_run(run)
            entry.total_tokens = 14
            db.save_entry(entry)
        with Storage(db_path) as db:
            self.assertEqual(db.ledger_summary(), [{"model_name":"样例", "task_category":"修复",
                "entries":1, "first_pass_rate":1.0, "win_rate":1.0, "avg_duration_ms":350,
                "saved_tokens":8, "total_tokens":14, "est_cost_usd":0.05}])
            db.delete_run(run.id)
            self.assertEqual(db.list_entries(), [])
            self.assertEqual(db.list_runs(), [])
