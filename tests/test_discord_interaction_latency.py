"""Regression checks for low-latency Discord interaction acknowledgements."""

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "supabase" / "functions" / "discord-interactions" / "index.ts").read_text(encoding="utf-8")
HANDLER = SOURCE.split("Deno.serve(async (request: Request) => {", 1)[1]


class DiscordInteractionLatencyTests(unittest.TestCase):
    def test_approvals_command_is_deferred_before_owner_lookup(self):
        command = HANDLER.split('if (payload?.type === 2 && String(payload?.data?.name || "") === "approvals") {', 1)[1]
        command = command.split("if (payload?.type === 3) {", 1)[0]
        ack = command.index("const deferred = jsonResponse(await listApprovals());")
        owner_lookup = command.index("await resolveSingleActiveOwnerKey()")
        self.assertLess(ack, owner_lookup)
        self.assertIn("EdgeRuntime.waitUntil", command)

    def test_component_click_is_deferred_before_owner_lookup(self):
        component = HANDLER.rsplit("if (payload?.type === 3) {", 1)[1]
        ack = component.index("const deferred = jsonResponse({ type: 6 });")
        owner_lookup = component.index("await resolveSingleActiveOwnerKey()")
        self.assertLess(ack, owner_lookup)
        self.assertIn("editOriginalResponse", component)

    def test_bulk_approval_uses_one_conditional_write_per_proposal(self):
        block = SOURCE.split("async function approveAllBatch", 1)[1].split("async function decideMetadata", 1)[0]
        self.assertIn("Promise.all(refs.map", block)
        self.assertIn('status: "eq.pending_review"', block)
        self.assertIn('approval_digest: `eq.${ref.digest}`', block)
        self.assertNotIn("const found = await supabaseRequest", block)

    def test_individual_approval_dispatches_only_after_the_approval_write_succeeds(self):
        block = SOURCE.split("async function decideMetadata", 1)[1].split(
            "const STRATEGIST_APP_URL", 1
        )[0]
        approval_guard = block.index("if (!result.length)")
        dispatch = block.index("await dispatchApprovedWorker()")
        self.assertGreater(dispatch, approval_guard)
        self.assertIn('decision === "approve" ? await dispatchApprovedWorker() : ""', block)

    def test_bulk_approval_requests_one_worker_dispatch_for_approved_rows(self):
        block = SOURCE.split("async function approveAllBatch", 1)[1].split(
            "async function decideMetadata", 1
        )[0]
        self.assertIn("const approved = decisions.filter(Boolean).length", block)
        self.assertIn("const dispatchNote = approved > 0 ? await dispatchApprovedWorker() : \"\"", block)
        self.assertEqual(block.count("await dispatchApprovedWorker()"), 1)

    def test_dispatch_errors_do_not_undo_approval_and_watchdog_is_named_as_recovery(self):
        block = SOURCE.split("async function dispatchApprovedWorker", 1)[1].split(
            "function safeText", 1
        )[0]
        self.assertIn("catch (error)", block)
        self.assertIn("The approval is saved", block)
        self.assertIn("database watchdog will retry", block)

    def test_read_only_status_commands_are_deferred_before_owner_lookup(self):
        command = HANDLER.split(
            'if (payload?.type === 2 && (readOnlyCommand === "status" || readOnlyCommand === "attention")) {',
            1,
        )[1].split("// Acknowledge button clicks immediately", 1)[0]
        ack = command.index("const deferred = jsonResponse({ type: 5, data: { flags: EPHEMERAL } });")
        owner_lookup = command.index("await resolveSingleActiveOwnerKey()")
        self.assertLess(ack, owner_lookup)
        self.assertIn("renderOwnerReadOnlyCommand", command)
        self.assertIn('readOnlyCommand === "status"', HANDLER)
        self.assertIn('readOnlyCommand === "attention"', HANDLER)

    def test_status_commands_only_read_data_and_do_not_approve(self):
        block = SOURCE.split("async function renderOwnerReadOnlyCommand", 1)[1].split("Deno.serve", 1)[0]
        self.assertIn("loadOwnerAttentionSnapshot", block)
        self.assertIn("editOriginalResponse", block)
        self.assertNotIn('"PATCH"', block)
        self.assertNotIn("approveAllBatch", block)


if __name__ == "__main__":
    unittest.main()
