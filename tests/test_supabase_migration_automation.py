from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SupabaseMigrationAutomationTests(unittest.TestCase):
    def test_workflow_is_main_only_and_migration_scoped(self):
        workflow = (ROOT / ".github/workflows/supabase-migrations.yml").read_text(encoding="utf-8")
        self.assertIn("branches: [main]", workflow)
        self.assertIn('"supabase/migrations/**"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("reconcile_existing_history:", workflow)
        self.assertIn("secrets.SUPABASE_ACCESS_TOKEN", workflow)
        self.assertIn("secrets.SUPABASE_DB_PASSWORD", workflow)
        self.assertIn("secrets.SUPABASE_DB_URL", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn('supabase db push --remote="${SUPABASE_DB_URL}" --dry-run', workflow)
        self.assertIn('supabase db push --remote="${SUPABASE_DB_URL}" --yes', workflow)
        self.assertNotIn("db reset", workflow)
        self.assertNotIn("--include-seed", workflow)

    def test_reconciliation_script_is_guarded_and_syntax_valid(self):
        script = ROOT / "scripts/reconcile_supabase_migration_history.sh"
        content = script.read_text(encoding="utf-8")
        self.assertIn('GITHUB_EVENT_NAME:-', content)
        self.assertIn('RECONCILE_EXISTING_HISTORY:-false', content)
        self.assertIn("EXPECTED_PROJECT_ID=", content)
        self.assertIn('--status reverted --remote="${SUPABASE_DB_URL}" --yes', content)
        self.assertIn('--status applied --remote="${SUPABASE_DB_URL}" --yes', content)
        self.assertEqual(subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode, 0)

    def test_reconciliation_contains_expected_history_mapping(self):
        script = (ROOT / "scripts/reconcile_supabase_migration_history.sh").read_text(encoding="utf-8")
        old_versions = [
            "20261110042430", "20261111141113", "20261111141121", "20261111161655",
            "20261111171152", "20261114040326", "20261114040653", "20261114040801",
            "20261114041059", "20261125050547", "20261125051724", "20261130095449",
            "20261130103228", "20261201131915",
        ]
        current_versions = [
            "20261110000000", "20261111040000", "20261111090000", "20261111130000",
            "20261111170000", "20261111190000", "20261112100000", "20261114040200",
            "20261114041000", "20261114041100", "20261114041200", "20261125110000",
            "20261125123000", "20261125190000", "20261130101700", "20261201180000",
            "20261201213000", "20261201230000", "20261203090000",
        ]
        for version in old_versions + current_versions:
            self.assertIn(version, script)

    def test_sql_preflight_files_are_read_only_guards(self):
        paths = [
            ROOT / "scripts/supabase_migration_bootstrap_preflight.sql",
            ROOT / "scripts/supabase_migration_baseline_check.sql",
            ROOT / "scripts/supabase_migration_postflight.sql",
        ]
        for path in paths:
            sql = path.read_text(encoding="utf-8").lower()
            self.assertIn("select case", sql)
            self.assertNotIn("drop table", sql)
            self.assertNotIn("truncate ", sql)
            self.assertNotIn("delete from", sql)
            self.assertNotIn("update public.", sql)
            self.assertNotIn("insert into", sql)


if __name__ == "__main__":
    unittest.main()
