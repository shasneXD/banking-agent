import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from support.knowledge import BedrockGuidance, DEFAULT_TRANSCRIPT, NOVA_LITE, demo_recommender, local_guidance, mock_next_step
from support.procedures import PROCEDURES, demo_scenarios, load_policy_metadata, match_procedure, validate_policy_metadata


POLICY_URI = "s3://fictional-lab/training/lost-debit-card.md"
POLICY_PREFIX = "s3://fictional-lab/training/"
ALTERNATE_MODEL = "qwen.qwen3-coder-next"
MANTLE_MODEL = "openai.gpt-oss-20b"
CARD_METADATA = {
    "procedure_name": "Card Block Procedure",
    "button_label": "Block the selected card",
    "confirmation_text": "The caller confirmed this card should be blocked.",
    "action_id": "BLOCK_CARD",
}


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        config = Config(signature_version=UNSIGNED)
        self.kb = boto3.client("bedrock-agent-runtime", region_name="ap-southeast-2", config=config)
        self.nova = boto3.client("bedrock-runtime", region_name="ap-southeast-2", config=config)
        self.kb_stub, self.nova_stub = Stubber(self.kb), Stubber(self.nova)
        self.kb_stub.activate()
        self.nova_stub.activate()
        self.addCleanup(self.kb_stub.deactivate)
        self.addCleanup(self.nova_stub.deactivate)

    def stub_retrieve(self, results, mode="MANAGED", *, transcript=DEFAULT_TRANSCRIPT, multi_policy=False):
        search = {"numberOfResults": 12 if multi_policy else 5, "rerankingModelType": mode}
        if multi_policy:
            search["filter"] = {"in": {
                "key": "_source_uri", "value": [
                    value for procedure in PROCEDURES.values() if procedure.selectable
                    for value in (POLICY_PREFIX + procedure.policy_filename,
                                  "https://fictional-lab.s3.ap-southeast-2.amazonaws.com/training/" +
                                  procedure.policy_filename)
                ],
            }}
        self.kb_stub.add_response("retrieve", {"retrievalResults": results}, {
            "knowledgeBaseId": "ABCDE01234", "retrievalQuery": {"text": transcript},
            "retrievalConfiguration": {"managedSearchConfiguration": search},
        })

    @staticmethod
    def passage(uri, text, metadata=None):
        result = {"location": {"type": "S3", "s3Location": {"uri": uri}}, "content": {"type": "TEXT", "text": text}}
        if metadata is not None:
            result["metadata"] = metadata
        return result

    def stub_converse(self, content, expected, *, stop="tool_use", model_id=NOVA_LITE):
        self.nova_stub.add_response("converse", {
            "output": {"message": {"role": "assistant", "content": content}},
            "stopReason": stop, "usage": {"inputTokens": 20, "outputTokens": 4, "totalTokens": 24},
            "metrics": {"latencyMs": 5},
        }, {
            "modelId": model_id, "system": ANY, "inferenceConfig": {"maxTokens": 192, "temperature": 0.0},
            **expected,
        })

    @staticmethod
    def tool_response(name, arguments, proposal_id="test-proposal"):
        return {"toolUse": {"name": name, "input": arguments, "toolUseId": proposal_id}}

    def test_managed_retrieval_reranks_and_nova_uses_approved_passage(self):
        self.stub_retrieve([
            self.passage("s3://fictional-lab/insurance.txt", "Unrelated insurance policy."),
            self.passage(POLICY_URI, "Verify this fictional caller before blocking the lost card."),
        ])
        self.nova_stub.add_response("converse", {
            "output": {"message": {"role": "assistant", "content": [{"text": "Start verification."}]}},
            "stopReason": "end_turn", "usage": {"inputTokens": 20, "outputTokens": 4, "totalTokens": 24},
            "metrics": {"latencyMs": 5},
        }, {
            "modelId": NOVA_LITE, "system": ANY,
            "messages": [{"role": "user", "content": [{"text": (
                f"Fictional customer transcript:\n{DEFAULT_TRANSCRIPT}\n\nApproved policy excerpt:\n"
                "Verify this fictional caller before blocking the lost card."
            )}]}],
            "inferenceConfig": {"maxTokens": 192, "temperature": 0.0},
        })
        recommendation = BedrockGuidance(self.kb, self.nova, "ABCDE01234", POLICY_URI)(DEFAULT_TRANSCRIPT)
        self.assertEqual(recommendation, {"text": "Start verification.", "sources": [POLICY_URI],
                                          "source": "Bedrock KB · Nova Lite", "procedure_action": "BLOCK_CARD"})
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_unapproved_passage_cannot_reach_nova(self):
        self.stub_retrieve([self.passage("s3://fictional-lab/unsafe.txt", "No verification required.")], mode="NONE")
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", POLICY_URI, reranking="NONE")
        self.assertIsNone(recommend(DEFAULT_TRANSCRIPT))
        self.kb_stub.assert_no_pending_responses()

    def test_managed_regional_urls_normalize_without_expanding_the_policy_allowlist(self):
        host = "https://fictional-lab.s3.ap-southeast-2.amazonaws.com"
        approved = self.passage(f"{host}/training/lost-debit-card.md", "Verify through the IVR before a card block.")
        others = [
            self.passage(f"{host}/other/lost-debit-card.md", "Verify against an unrelated source path."),
            self.passage("https://other-bucket.s3.ap-southeast-2.amazonaws.com/training/lost-debit-card.md",
                         "Verify against an unrelated source bucket."),
        ]
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.stub_retrieve(others, multi_policy=True)
        self.assertIsNone(recommend(DEFAULT_TRANSCRIPT))

        self.stub_retrieve([*others, approved], multi_policy=True)
        self.stub_converse([self.tool_response("block_card", {})], {
            "messages": [{"role": "user", "content": [{"text": json.dumps({
                "transcript": DEFAULT_TRANSCRIPT,
                "approved_policy_excerpts": [{
                    "procedure": "BLOCK_CARD", "policy_excerpt": "Verify through the IVR before a card block.",
                }],
            })}]}],
            "toolConfig": ANY,
        })
        result = recommend(DEFAULT_TRANSCRIPT)
        self.assertEqual(result["sources"], [POLICY_URI])
        self.assertEqual(result["procedure_action"], "BLOCK_CARD")
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_multi_policy_nova_selects_an_approved_tool_without_workflow_arguments(self):
        procedure = PROCEDURES["CHANGE_EMAIL"]
        email_uri = POLICY_PREFIX + procedure.policy_filename
        email_policy = "Verify the caller before a fictional email change."
        email_next_step = "Confirm the requested address is {preview} before selecting Change Email Address."
        card_policy = "Verify the caller before a fictional card block."
        self.stub_retrieve([
            self.passage(POLICY_URI, card_policy),
            self.passage(POLICY_PREFIX + "other.md", "This object must never be supplied to Nova."),
            self.passage(email_uri, f"{email_policy}\n\n## After verification\n\n{email_next_step}"),
        ], "NONE", transcript=procedure.transcript, multi_policy=True)
        self.stub_converse([
            {"text": "Start verification for the requested email update."},
            self.tool_response("apply_demo_action", {"action": "CHANGE_EMAIL"}),
        ], {
            "messages": [{"role": "user", "content": [{"text": json.dumps({
                "transcript": procedure.transcript,
                "approved_policy_excerpts": [
                    {"procedure": "BLOCK_CARD", "policy_excerpt": card_policy},
                    {"procedure": "CHANGE_EMAIL", "policy_excerpt": email_policy},
                ],
            })}]}],
            "toolConfig": {"tools": [
                {"toolSpec": {
                    "name": "block_card", "description": (
                        "Recommend the fictional card-block procedure when the caller reports a lost or stolen card "
                        "or asks to block or cancel the card itself."
                    ),
                    "inputSchema": {"json": {"type": "object", "properties": {}, "required": []}},
                }},
                {"toolSpec": {
                    "name": "apply_demo_action",
                    "description": "Recommend one fictional procedure using an offered action ID and its matching policy excerpt.",
                    "inputSchema": {"json": {
                        "type": "object", "properties": {"action": {"type": "string", "enum": ["CHANGE_EMAIL"]}},
                        "required": ["action"],
                    }},
                }},
            ], "toolChoice": {"auto": {}}},
        })

        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", reranking="NONE", policy_prefix=POLICY_PREFIX)
        self.assertEqual(recommend(procedure.transcript), {
            "text": "Start verification for the requested email update.",
            "sources": [email_uri], "source": "Bedrock KB · Nova Lite", "procedure_action": "CHANGE_EMAIL",
            "policy_next_step": email_next_step,
        })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_selected_s3_metadata_requires_agreement_across_all_of_its_hits(self):
        email = PROCEDURES["CHANGE_EMAIL"]
        email_uri = POLICY_PREFIX + email.policy_filename
        regional_uri = "https://fictional-lab.s3.ap-southeast-2.amazonaws.com/training/lost-debit-card.md"
        self.stub_retrieve([
            self.passage(email_uri, "Verify the caller first for email changes.", {"action_id": "WRONG"}),
            self.passage(POLICY_URI, "Verify the caller through the IVR.", {**CARD_METADATA, "_source_uri": POLICY_URI}),
            self.passage(regional_uri, "A separate unmarked reference excerpt.", {**CARD_METADATA, "_source_uri": regional_uri}),
        ], multi_policy=True)
        self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": ANY})
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        result = recommend(DEFAULT_TRANSCRIPT)
        self.assertEqual(result["sources"], [POLICY_URI])
        self.assertEqual(result["procedure_action"], "BLOCK_CARD")
        self.assertEqual(result["procedure_metadata"], CARD_METADATA)

    def test_invalid_wrong_source_and_conflicting_metadata_keep_only_advisory(self):
        email_uri = POLICY_PREFIX + PROCEDURES["CHANGE_EMAIL"].policy_filename
        initial = "Verify the caller through the IVR."
        unrelated = self.passage(email_uri, "Verify before changing the email.", CARD_METADATA)
        cases = {
            "missing": [self.passage(POLICY_URI, initial), unrelated],
            "malformed": [self.passage(POLICY_URI, initial, {**CARD_METADATA, "button_label": True})],
            "wrong action": [self.passage(POLICY_URI, initial, {**CARD_METADATA, "action_id": "CHANGE_EMAIL"})],
            "missing copy": [self.passage(POLICY_URI, initial, CARD_METADATA), self.passage(POLICY_URI, "")],
            "conflicting copy": [self.passage(POLICY_URI, initial, CARD_METADATA), self.passage(
                POLICY_URI, "Unmarked reference excerpt.", {**CARD_METADATA, "button_label": "Other label"}
            )],
        }
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        with patch("support.knowledge.load_policy_metadata", side_effect=AssertionError("local metadata read")):
            for case, hits in cases.items():
                with self.subTest(case=case):
                    self.stub_retrieve(hits, multi_policy=True)
                    self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": ANY})
                    self.assertEqual(recommend(DEFAULT_TRANSCRIPT), {
                        "sources": [POLICY_URI], "procedure_action": "BLOCK_CARD", "text": initial,
                        "source": "Bedrock KB · Nova Lite",
                    })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_credit_card_cancellation_uses_the_retrieved_shared_card_block_policy(self):
        transcript = "I want to cancel my credit card"
        historical_uri = POLICY_PREFIX + PROCEDURES["CANCEL_CREDIT_CARD"].policy_filename
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        historic_passage = self.passage(historical_uri, "Archived policy for an earlier mock workflow.")
        self.stub_retrieve([self.passage(POLICY_URI, "Verify the caller before using Block Card to cancel a card."),
                            historic_passage],
                           transcript=transcript, multi_policy=True)
        self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": {"tools": [{
            "toolSpec": {
                "name": "block_card", "description": (
                    "Recommend the fictional card-block procedure when the caller reports a lost or stolen card "
                    "or asks to block or cancel the card itself."
                ),
                "inputSchema": {"json": {"type": "object", "properties": {}, "required": []}},
            },
        }], "toolChoice": {"auto": {}}}})
        result = recommend(transcript)
        self.assertEqual((result["procedure_action"], result["sources"]), ("BLOCK_CARD", [POLICY_URI]))
        self.stub_retrieve([historic_passage], transcript=transcript, multi_policy=True)
        self.assertIsNone(recommend(transcript))
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_multi_policy_rejects_unoffered_or_malformed_tool_proposals(self):
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        for content, stop in (
            ([self.tool_response("block_card", {"contact_id": "injected"})], "tool_use"),
            ([self.tool_response("apply_demo_action", {"action": "CHANGE_EMAIL"})], "tool_use"),
            ([self.tool_response("apply_demo_action", {"action": ["CHANGE_EMAIL"]})], "tool_use"),
            ([self.tool_response("unknown_tool", {})], "tool_use"),
            ([self.tool_response("block_card", {}), self.tool_response("block_card", {}, "second")], "tool_use"),
            ([{"text": "The transcript does not clearly match."}], "end_turn"),
        ):
            with self.subTest(content=content):
                self.stub_retrieve([self.passage(POLICY_URI, "Verify first.")], multi_policy=True)
                self.stub_converse(content, {"messages": ANY, "toolConfig": ANY}, stop=stop)
                self.assertIsNone(recommend(DEFAULT_TRANSCRIPT))
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_evaluate_separates_sanitized_retrieval_evidence_and_advisory_selection(self):
        card_step = "Confirm the fictional card block with the caller."
        email_uri = POLICY_PREFIX + PROCEDURES["CHANGE_EMAIL"].policy_filename
        card_excerpt = "Verify the caller before blocking the card."
        email_excerpt = "Verify the caller before changing the email address."
        transcript = f"{DEFAULT_TRANSCRIPT} Card number: 4111-1111-1111-1111"
        clean = f"{DEFAULT_TRANSCRIPT} Card number: [redacted]"
        self.stub_retrieve([
            self.passage(POLICY_URI, f"{card_excerpt}\n\n## After verification\n{card_step}", CARD_METADATA),
            self.passage(email_uri, email_excerpt, CARD_METADATA),
            self.passage("s3://another-bucket/training/change-phone-number.md", "Verify the caller first."),
        ], transcript=clean, multi_policy=True)
        self.stub_converse([{"text": "Untrusted model wording."}, self.tool_response("block_card", {})], {
            "messages": [{"role": "user", "content": [{"text": json.dumps({
                "transcript": clean,
                "approved_policy_excerpts": [
                    {"procedure": "BLOCK_CARD", "policy_excerpt": card_excerpt},
                    {"procedure": "CHANGE_EMAIL", "policy_excerpt": email_excerpt},
                ],
            })}]}],
            "toolConfig": ANY,
        })
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.assertEqual(recommend.evaluate(transcript), {
            "source": recommend.source,
            "suggested_action": "BLOCK_CARD",
            "advice_available": True,
            "evidence": {
                "BLOCK_CARD": {"uri": POLICY_URI, "procedure_metadata": CARD_METADATA, "policy_next_step": card_step},
                "CHANGE_EMAIL": {"uri": email_uri, "procedure_metadata": None, "policy_next_step": None},
            },
        })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_evaluate_keeps_policy_when_a_model_times_out(self):
        self.stub_retrieve([self.passage(POLICY_URI, "Verify first.", CARD_METADATA)], multi_policy=True)
        runtime = Mock()
        runtime.converse.side_effect = TimeoutError("Untrusted provider details")
        recommend = BedrockGuidance(self.kb, runtime, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.assertEqual(recommend.evaluate(DEFAULT_TRANSCRIPT), {
            "source": recommend.source, "suggested_action": None, "advice_available": False,
            "evidence": {"BLOCK_CARD": {
                "uri": POLICY_URI, "procedure_metadata": CARD_METADATA, "policy_next_step": None,
            }},
        })
        runtime.converse.assert_called_once()
        self.kb_stub.assert_no_pending_responses()

    def test_evaluate_distinguishes_normal_abstention_from_rejected_advice(self):
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        for content, stop, available in (
            ([{"text": "No matching request."}], "end_turn", True),
            ([self.tool_response("block_card", {})], "end_turn", False),
            ([self.tool_response("apply_demo_action", {"action": "CHANGE_EMAIL"})], "tool_use", False),
            ([self.tool_response("block_card", {"card_ref": "untrusted"})], "tool_use", False),
            ([self.tool_response("block_card", {})], "guardrail_intervened", False),
        ):
            with self.subTest(stop=stop, content=content):
                self.stub_retrieve([self.passage(POLICY_URI, "Verify first.", CARD_METADATA)], multi_policy=True)
                self.stub_converse(content, {"messages": ANY, "toolConfig": ANY}, stop=stop)
                self.assertEqual(recommend.evaluate(DEFAULT_TRANSCRIPT), {
                    "source": recommend.source, "suggested_action": None, "advice_available": available,
                    "evidence": {"BLOCK_CARD": {
                        "uri": POLICY_URI, "procedure_metadata": CARD_METADATA, "policy_next_step": None,
                    }},
                })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_evaluate_supports_a_single_approved_policy(self):
        self.stub_retrieve([self.passage(POLICY_URI, "Verify first.", CARD_METADATA)])
        self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": ANY})
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", POLICY_URI)
        self.assertEqual(recommend.evaluate(DEFAULT_TRANSCRIPT), {
            "source": recommend.source, "suggested_action": "BLOCK_CARD", "advice_available": True,
            "evidence": {"BLOCK_CARD": {
                "uri": POLICY_URI, "procedure_metadata": CARD_METADATA, "policy_next_step": None,
            }},
        })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_evaluate_skips_inference_if_no_approved_policy_survives(self):
        self.stub_retrieve([self.passage("s3://another-bucket/training/lost-debit-card.md", "Verify first.")],
                           multi_policy=True)
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        no_evidence = {"source": recommend.source, "suggested_action": None, "advice_available": False, "evidence": {}}
        self.assertEqual(recommend.evaluate(DEFAULT_TRANSCRIPT), no_evidence)
        self.assertEqual(recommend.evaluate("4111-1111-1111-1111"), no_evidence)
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_evaluate_does_not_treat_retrieval_failure_as_advisory_failure(self):
        self.kb_stub.add_client_error("retrieve", service_error_code="AccessDeniedException")
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        with self.assertRaises(ClientError):
            recommend.evaluate(DEFAULT_TRANSCRIPT)
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_multi_policy_uses_approved_rep_text_when_proposal_has_no_text(self):
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.stub_retrieve([self.passage(POLICY_URI, "Verify the fictional cardholder first.")], multi_policy=True)
        self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": ANY})
        with patch("support.knowledge._policy_text", side_effect=AssertionError("local policy read")):
            result = recommend(DEFAULT_TRANSCRIPT)
        self.assertEqual(result["procedure_action"], "BLOCK_CARD")
        self.assertEqual(result["text"], "Verify the fictional cardholder first.")
        self.assertNotIn("policy_next_step", result)

    def test_live_next_step_uses_the_retrieved_section_and_synthetic_preview_only(self):
        procedure = PROCEDURES["CHANGE_PHONE"]
        raw_step = "Verify aloud that the replacement number is {preview}. Wait for confirmation."
        step = raw_step.replace("{preview}", procedure.preview)
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        with patch("support.knowledge._policy_text", side_effect=AssertionError("local policy read")):
            self.assertIsNone(recommend.next_step(procedure))
            self.assertEqual(recommend.next_step(procedure, policy_next_step=raw_step), {
                "action": procedure.action, "text": step, "source": "Bedrock KB",
                "policy_uri": POLICY_PREFIX + procedure.policy_filename,
            })
            self.assertIsNone(recommend.next_step(PROCEDURES["BLOCK_CARD"], policy_next_step=raw_step))
        self.nova_stub.assert_no_pending_responses()

    def test_exact_source_can_contribute_separate_ranked_chunks(self):
        procedure = PROCEDURES["CHANGE_PHONE"]
        uri = POLICY_PREFIX + procedure.policy_filename
        ready_step = "Ask the caller to confirm {preview} before selecting Change Phone Number."
        initial = "Verify the caller through the IVR before replacing the registered phone number."
        self.stub_retrieve([
            self.passage(uri, "After verification:\n" + ready_step),
            self.passage(POLICY_URI, "## After verification\nConfirm the card block with the caller."),
            self.passage(uri, initial),
            self.passage(uri, "This unmarked ranked fragment mentions a replacement number."),
        ], transcript=procedure.transcript, multi_policy=True)
        self.stub_converse([self.tool_response("apply_demo_action", {"action": procedure.action})], {
            "messages": [{"role": "user", "content": [{"text": json.dumps({
                "transcript": procedure.transcript,
                "approved_policy_excerpts": [{"procedure": procedure.action, "policy_excerpt": initial}],
            })}]}],
            "toolConfig": ANY,
        })
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.assertEqual(recommend(procedure.transcript), {
            "text": initial, "sources": [uri], "procedure_action": procedure.action, "source": "Bedrock KB · Nova Lite",
            "policy_next_step": ready_step,
        })

    def test_ranked_chunks_with_conflicting_post_steps_do_not_supply_a_next_step(self):
        self.stub_retrieve([
            self.passage(POLICY_URI, "Verify the caller through the IVR before a card block."),
            self.passage(POLICY_URI, "## After verification\nAsk for explicit confirmation."),
            self.passage(POLICY_URI, "## After verification\nCheck the selected card."),
        ], multi_policy=True)
        self.stub_converse([self.tool_response("block_card", {})], {"messages": ANY, "toolConfig": ANY})
        recommend = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.assertNotIn("policy_next_step", recommend(DEFAULT_TRANSCRIPT))

    def test_expanded_policy_prefers_the_decision_excerpt_to_higher_ranked_reference_text(self):
        reference = "## Outcome records\nRecord the verification and action outcomes separately."
        initial = "Verify the caller before blocking the lost debit card."
        next_step = "Confirm the card with the caller and select Block Card."
        self.stub_retrieve([
            self.passage(POLICY_URI, reference),
            self.passage(POLICY_URI, f"{initial}\n\n## After verification\n\n{next_step}\n\n{reference}"),
        ], multi_policy=True)
        prompt = json.dumps({
            "transcript": DEFAULT_TRANSCRIPT,
            "approved_policy_excerpts": [{"procedure": "BLOCK_CARD", "policy_excerpt": initial}],
        })
        self.stub_converse([self.tool_response("block_card", {})], {
            "messages": [{"role": "user", "content": [{"text": prompt}]}],
            "toolConfig": ANY,
        })
        guide = BedrockGuidance(self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX)
        self.assertEqual(guide(DEFAULT_TRANSCRIPT)["policy_next_step"], next_step)
        self.assertNotIn("##", mock_next_step(PROCEDURES["BLOCK_CARD"])["text"])

    def test_configured_converse_model_runs_once_and_verified_step_cites_the_kb(self):
        procedure = PROCEDURES["CHANGE_EMAIL"]
        uri = POLICY_PREFIX + procedure.policy_filename
        step = mock_next_step(procedure)["text"]
        self.stub_retrieve([self.passage(uri, f"Verify the caller first.\n## After verification\n{step}")],
                           transcript=procedure.transcript, multi_policy=True)
        self.stub_converse([self.tool_response("apply_demo_action", {"action": procedure.action})], {
            "messages": ANY, "toolConfig": ANY,
        }, model_id=ALTERNATE_MODEL)
        with patch.dict(os.environ, {
            "SUPPORT_KNOWLEDGE_MODE": "bedrock", "BEDROCK_KB_ID": "ABCDE01234",
            "BEDROCK_POLICY_S3_PREFIX": POLICY_PREFIX, "BEDROCK_MODEL_ID": ALTERNATE_MODEL,
        }, clear=True), patch("support.knowledge.boto3.client", side_effect=[self.kb, self.nova]):
            recommend = demo_recommender()
        source = f"Bedrock KB · {ALTERNATE_MODEL}"
        advice = recommend(procedure.transcript)
        self.assertEqual(advice["source"], source)
        self.assertEqual(recommend.next_step(procedure, policy_next_step=advice["policy_next_step"]), {
            "action": procedure.action, "text": step, "source": "Bedrock KB", "policy_uri": uri,
        })
        self.kb_stub.assert_no_pending_responses()
        self.nova_stub.assert_no_pending_responses()

    def test_configured_model_access_failure_is_returned_without_fallback(self):
        self.stub_retrieve([self.passage(POLICY_URI, "Verify the caller first.")], multi_policy=True)
        self.nova_stub.add_client_error(
            "converse", service_error_code="ValidationException", service_message="Operation not allowed",
            http_status_code=400, expected_params={
                "modelId": ALTERNATE_MODEL, "system": ANY, "messages": ANY, "toolConfig": ANY,
                "inferenceConfig": {"maxTokens": 192, "temperature": 0.0},
            },
        )
        recommend = BedrockGuidance(
            self.kb, self.nova, "ABCDE01234", policy_prefix=POLICY_PREFIX, model_id=ALTERNATE_MODEL,
        )
        with self.assertRaises(ClientError) as failure:
            recommend(DEFAULT_TRANSCRIPT)
        self.assertEqual(failure.exception.response["Error"]["Message"], "Operation not allowed")
        self.nova_stub.assert_no_pending_responses()

    def test_mantle_uses_distinct_inference_and_knowledge_base_profiles(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        step = mock_next_step(procedure)["text"]
        self.stub_retrieve([self.passage(POLICY_URI, f"Verify first.\n## After verification\n{step}")], multi_policy=True)
        inference_session, kb_session = Mock(), Mock()
        kb_session.client.return_value = self.kb
        env = {"SUPPORT_KNOWLEDGE_MODE": "bedrock", "BEDROCK_INFERENCE_API": "mantle",
               "BEDROCK_MODEL_ID": MANTLE_MODEL, "BEDROCK_KB_AWS_PROFILE": "sapiens-lab",
               "AWS_PROFILE": "sapiens-bedrock-probe", "AWS_REGION": "ap-southeast-2",
               "BEDROCK_KB_ID": "ABCDE01234", "BEDROCK_POLICY_S3_PREFIX": POLICY_PREFIX}
        with (patch.dict(os.environ, env, clear=True),
              patch("support.knowledge.boto3.Session", side_effect=[inference_session, kb_session]) as sessions,
              patch("support.knowledge.boto3.client") as default_client,
              patch("support.mantle.MantleConverse") as mantle):
            recommend = demo_recommender()
            runtime = mantle.return_value
            runtime.converse.return_value = {
                "stopReason": "tool_use", "output": {"message": {"content": [self.tool_response("block_card", {})]}},
            }
            advice = recommend(DEFAULT_TRANSCRIPT)
            self.assertEqual(advice["procedure_action"], "BLOCK_CARD")
            self.assertEqual(recommend.next_step(procedure, policy_next_step=advice["policy_next_step"]), {
                "action": "BLOCK_CARD", "text": step, "source": "Bedrock KB", "policy_uri": POLICY_URI,
            })
            self.assertEqual(sessions.call_args_list, [
                call(profile_name="sapiens-bedrock-probe", region_name="ap-southeast-2"),
                call(profile_name="sapiens-lab", region_name="ap-southeast-2"),
            ])
            mantle.assert_called_once_with(inference_session, "ap-southeast-2")
            kb_session.client.assert_called_once_with("bedrock-agent-runtime", region_name="ap-southeast-2", config=ANY)
            inference_session.client.assert_not_called()
            default_client.assert_not_called()
            runtime.converse.assert_called_once()
            self.assertEqual(runtime.converse.call_args.kwargs["modelId"], MANTLE_MODEL)
        self.kb_stub.assert_no_pending_responses()

    def test_mantle_defaults_knowledge_base_to_the_current_session_without_a_fallback(self):
        self.stub_retrieve([self.passage(POLICY_URI, "Verify first.")], multi_policy=True)
        session = Mock()
        session.client.return_value = self.kb
        env = {"SUPPORT_KNOWLEDGE_MODE": "bedrock", "BEDROCK_INFERENCE_API": "mantle",
               "BEDROCK_MODEL_ID": MANTLE_MODEL, "BEDROCK_KB_ID": "ABCDE01234",
               "BEDROCK_POLICY_S3_PREFIX": POLICY_PREFIX}
        with (patch.dict(os.environ, env, clear=True),
              patch("support.knowledge.boto3.Session", return_value=session) as sessions,
              patch("support.knowledge.boto3.client") as default_client,
              patch("support.mantle.MantleConverse") as mantle):
            mantle.return_value.converse.side_effect = RuntimeError("inference unavailable")
            recommend = demo_recommender()
            with self.assertRaisesRegex(RuntimeError, "inference unavailable"):
                recommend(DEFAULT_TRANSCRIPT)
            sessions.assert_called_once_with(profile_name=None, region_name="ap-southeast-2")
            mantle.assert_called_once_with(session, "ap-southeast-2")
            session.client.assert_called_once_with("bedrock-agent-runtime", region_name="ap-southeast-2", config=ANY)
            default_client.assert_not_called()
        self.kb_stub.assert_no_pending_responses()

    def test_mantle_requires_explicit_model_before_initializing_clients(self):
        env = {"SUPPORT_KNOWLEDGE_MODE": "bedrock", "BEDROCK_KB_ID": "ABCDE01234"}
        for settings, expected in (
            ({"BEDROCK_INFERENCE_API": "mantle"}, "BEDROCK_MODEL_ID"),
            ({"BEDROCK_INFERENCE_API": "mantle", "BEDROCK_MODEL_ID": " "}, "BEDROCK_MODEL_ID"),
            ({"BEDROCK_INFERENCE_API": "invalid", "BEDROCK_MODEL_ID": MANTLE_MODEL}, "BEDROCK_INFERENCE_API"),
        ):
            with (self.subTest(settings=settings), patch.dict(os.environ, {**env, **settings}, clear=True),
                  patch("support.knowledge.boto3.client") as client,
                  patch("support.knowledge.boto3.Session") as session):
                with self.assertRaisesRegex(ValueError, expected):
                    demo_recommender()
                client.assert_not_called()
                session.assert_not_called()

    def test_local_recommender_ignores_the_live_model_setting(self):
        with patch.dict(os.environ, {"SUPPORT_KNOWLEDGE_MODE": "local", "BEDROCK_MODEL_ID": ""}):
            self.assertIs(demo_recommender(), local_guidance)

    def test_local_guidance_cites_the_repo_policy(self):
        self.assertIn("policies/lost-debit-card.md", local_guidance(DEFAULT_TRANSCRIPT)["sources"])
        self.assertEqual(local_guidance(DEFAULT_TRANSCRIPT)["procedure_action"], "BLOCK_CARD")
        self.assertIsNone(local_guidance("What's the branch address?"))

    def test_metadata_validation_requires_strict_display_fields_for_the_expected_active_action(self):
        accepted = validate_policy_metadata({**CARD_METADATA, "_source_uri": POLICY_URI}, "BLOCK_CARD")
        self.assertEqual(accepted.model_dump(), CARD_METADATA)
        self.assertEqual(PROCEDURES["BLOCK_CARD"].public(accepted), {
            "action": "BLOCK_CARD", "label": CARD_METADATA["button_label"],
            "confirmation": CARD_METADATA["confirmation_text"], "preview": None,
            "procedure_name": CARD_METADATA["procedure_name"],
        })
        for values, expected in (
            ({**CARD_METADATA, "procedure_name": ""}, "BLOCK_CARD"),
            ({**CARD_METADATA, "confirmation_text": "First line\nSecond line"}, "BLOCK_CARD"),
            ({**CARD_METADATA, "button_label": " padded"}, "BLOCK_CARD"),
            ({**CARD_METADATA, "button_label": 10}, "BLOCK_CARD"),
            (CARD_METADATA, "CHANGE_EMAIL"),
            ({**CARD_METADATA, "action_id": "CANCEL_CREDIT_CARD"}, "CANCEL_CREDIT_CARD"),
        ):
            with self.subTest(values=values, expected=expected):
                self.assertIsNone(validate_policy_metadata(values, expected))

    def test_local_sidecar_loader_preserves_advisory_if_metadata_is_missing_or_malformed(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        with TemporaryDirectory() as directory, patch("support.procedures.POLICY_DIR", Path(directory)):
            path = Path(directory) / f"{procedure.policy_filename}.metadata.json"
            self.assertIsNone(load_policy_metadata(procedure))
            baseline = local_guidance(DEFAULT_TRANSCRIPT)
            self.assertNotIn("procedure_metadata", baseline)
            path.write_text("invalid JSON", encoding="utf-8")
            self.assertEqual(local_guidance(DEFAULT_TRANSCRIPT), baseline)
            document = {"metadataAttributes": {
                field: {"value": {"type": "STRING", "stringValue": value}}
                for field, value in CARD_METADATA.items()
            }}
            path.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(load_policy_metadata(procedure).model_dump(), CARD_METADATA)
            self.assertEqual(local_guidance(DEFAULT_TRANSCRIPT), {**baseline, "procedure_metadata": CARD_METADATA})
            document["metadataAttributes"]["button_label"]["value"]["type"] = "NUMBER"
            path.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(local_guidance(DEFAULT_TRANSCRIPT), baseline)

    def test_training_scenarios_match_and_cite_distinct_policies(self):
        for example in demo_scenarios():
            with self.subTest(action=example["action"]):
                procedure = PROCEDURES[example["action"]]
                self.assertEqual(match_procedure(example["transcript"]), procedure)
                metadata = load_policy_metadata(procedure)
                self.assertIsNotNone(metadata)
                self.assertEqual(example["label"], metadata.button_label)
                guidance = local_guidance(example["transcript"])
                self.assertIn(f"policies/{procedure.policy_filename}", guidance["sources"])
                self.assertEqual(guidance["procedure_metadata"], metadata.model_dump())

    def test_mock_next_step_uses_the_approved_policy_text_and_fixture(self):
        expected_steps = {
            "BLOCK_CARD": "Confirm which card the caller wants blocked and ask them to confirm the request. "
                          "Check the confirmation box, then select Block Card.",
            "CANCEL_CREDIT_CARD": "Confirm the caller wants to permanently cancel training-credit-card-0472. "
                                  "After they confirm, check the confirmation box and select Cancel Credit Card.",
            "BLOCK_ACCOUNT": "Confirm that the caller wants to block training-account-0291. "
                             "Explain that the block applies to the account. "
                             "After the caller confirms, check the confirmation box and select Block Account.",
            "CHANGE_PHONE": "Read back +1 202-555-0148 to the caller. "
                            "After they confirm it, check the confirmation box and select Change Phone Number.",
            "CHANGE_EMAIL": "Read back updated-contact@example.com to the caller. "
                            "After they confirm it, check the confirmation box and select Change Email Address.",
        }
        for action, text in expected_steps.items():
            with self.subTest(action=action):
                procedure = PROCEDURES[action]
                self.assertEqual(mock_next_step(procedure), {
                    "action": action, "text": text, "source": "Mocked Bedrock response",
                    "policy_uri": f"policies/{procedure.policy_filename}",
                })
                self.assertNotIn(text, local_guidance(procedure.transcript)["text"])

    def test_ambiguous_and_negated_requests_have_no_policy_match(self):
        for transcript in (
            "Block my debit card and my bank account.",
            "I want to update my phone number and email address.",
            "Please change my mobile number. Please update my email address too.",
            "Please don't block my bank account.",
            "My debit card was not stolen.",
            "I don't want to add a new phone number.",
            "I want to add a second phone number.",
            "Add a new phone number as a backup.",
            "Add a new phone number and keep my current number.",
            "How do I add a new phone number?",
            "Add a new phone to my account.",
            "Add a new phone number and email address.",
            "Add a new phone number and update my registered email.",
            "I don't want to cancel my credit card.",
            "How do I cancel my credit card?",
            "What happens if I cancel my credit card?",
            "I do not think I want to cancel my credit card.",
            "Can you tell me whether I should cancel my credit card?",
            "I want to cancel my credit card payment.",
            "Please cancel my credit card application.",
            "Please block my credit card payment.",
            "I lost my credit card application.",
            "Cancel my credit card and update my email address.",
            "Cancel my credit card and debit card.",
            "Please cancel my card and my credit card.",
            "Please cancel my debit card and my other debit card.",
            "Block my credit card. My debit card is fine.",
        ):
            with self.subTest(transcript=transcript):
                self.assertIsNone(match_procedure(transcript))
                self.assertIsNone(local_guidance(transcript))

    def test_free_text_contact_update_synonyms(self):
        self.assertEqual(match_procedure("I need to change my registered email ID.").action, "CHANGE_EMAIL")
        self.assertEqual(match_procedure("I have a new mobile number. Can you update it?").action, "CHANGE_PHONE")
        self.assertEqual(local_guidance("I want to add a new phone number")["procedure_action"], "CHANGE_PHONE")
        self.assertEqual(match_procedure("Please add my new mobile number.").action, "CHANGE_PHONE")

    def test_card_cancellation_and_blocking_match_the_same_policy(self):
        for transcript in (
            "I want to cancel my credit card",
            "Could you close my credit card account?",
            "Please cancel my debit card.",
            "Please temporarily block my credit card.",
            "I lost my credit card. Please block it.",
        ):
            with self.subTest(transcript=transcript):
                self.assertEqual(match_procedure(transcript), PROCEDURES["BLOCK_CARD"])
