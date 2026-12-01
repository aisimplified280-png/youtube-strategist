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
