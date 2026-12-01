import unittest

from support.privacy import MAX_TRANSCRIPT_CHARS, REDACTED, sanitize_transcript
from support.procedures import PROCEDURES, match_procedure


class TranscriptPrivacyTest(unittest.TestCase):
    def test_default_demo_transcripts_keep_their_intent(self):
        for procedure in PROCEDURES.values():
            with self.subTest(action=procedure.action):
                self.assertEqual(sanitize_transcript(procedure.transcript), procedure.transcript)

    def test_formatted_numbers_and_contact_details_keep_the_action(self):
        examples = (
            ("I lost my debit card. Please block it. 4111-1111-1111-1111, expiry 08/29.",
             "BLOCK_CARD", ("4111", "08/29")),
            ("Please freeze my bank account 123 456 789. I don't recognize a transfer for AUD 45.98.",
             "BLOCK_ACCOUNT", ("123 456", "45.98")),
            ("Please update my phone number to +61 (0) 412 555 019.",
             "CHANGE_PHONE", ("412", "555", "019")),
            ("Please change my email address to name+tag@example.test.",
             "CHANGE_EMAIL", ("name", "tag", "example.test")),
        )
        for transcript, action, secrets in examples:
            with self.subTest(action=action):
                result = sanitize_transcript(transcript)
                self.assertEqual(match_procedure(result).action, action)
                self.assertIn(REDACTED, result)
                for secret in secrets:
                    self.assertNotIn(secret, result)

    def test_labelled_values_mask_complete_secrets_and_preserve_a_later_request(self):
        examples = (
            ("My password is red fox. green leaf! blue sky.", ("red fox", "green leaf", "blue sky")),
            ('My passphrase is "a phrase. Please block my card before noon".', ("a phrase", "before noon")),
            ("PIN:\n 1\n2\n3\n4", ("1", "2", "3", "4")),
            ("My OTP is double nine eight four", ("double nine", "eight four")),
            ("CVV=7", ("7",)),
            ("Verification answer: a very long answer", ("very long answer",)),
            ("Account number: A-B-7-Q", ("A-B-7-Q",)),
            ("Bank account: ALFA 7 JB", ("ALFA", "7 JB")),
            ("Authorization: Bearer fictitious demo token", ("fictitious", "demo token")),
            ("API key sample-only multi word key", ("sample-only", "multi word")),
        )
        for prefix, secrets in examples:
            with self.subTest(label=prefix.split()[0]):
                result = sanitize_transcript(f"{prefix}\nPlease block my debit card.")
                self.assertTrue(result.endswith("Please block my debit card."))
                self.assertIn(REDACTED, result)
                for secret in secrets:
                    self.assertNotIn(secret, result)

    def test_label_can_mask_a_multiline_or_ambiguous_value(self):
        text = "Account number\nPassword: red fox\nblue bird\nstill the same value\nCaller: Please block my card."
        result = sanitize_transcript(text)
        self.assertEqual(result, f"Account number\nPassword: {REDACTED}\nCaller: Please block my card.")
        self.assertEqual(sanitize_transcript("My password is ‘open quote only"), f"My password is {REDACTED}")

    def test_common_unlabelled_numbers_tokens_and_spoken_runs(self):
        for secret in (
            "GB82 WEST 1234 5698 7654 32",
            "GB82WEST12345698765432",
            "eyJdemoHeader.demoPayload.demoSignature",
            "Bearer fictitious-demo-token",
            "4111\u200b1111‐1111–1111",
            "４１１１ １１１１ １１１１ １１１１",
            "٤١١١ ١١١١ ١١١١ ١١١١",
            "12\n34\n56",
            "1 2 3",
            "one two 3 four",
            "oh four two one, five five five, zero one nine",
        ):
            with self.subTest(kind=secret[:4]):
                self.assertEqual(sanitize_transcript(secret), REDACTED)
        self.assertEqual(sanitize_transcript("There were 2 charges."), "There were 2 charges.")

    def test_redaction_does_not_remove_a_separate_negation(self):
        sanitized = sanitize_transcript("Password: an example. I don’t want to block my debit card.")
        self.assertIn("I don’t want to block my debit card.", sanitized)
        self.assertIsNone(match_procedure(sanitized))

    def test_redaction_preserves_separate_card_loss_statement(self):
        sanitized = sanitize_transcript("CVV: 123. My debit card was stolen. Please block it.")
        self.assertNotIn("123", sanitized)
        self.assertEqual(match_procedure(sanitized).action, "BLOCK_CARD")

    def test_redaction_is_idempotent_for_common_inputs(self):
        result = sanitize_transcript("Card number: 4111-1111-1111-1111. Please block it. name@example.test")
        self.assertEqual(sanitize_transcript(result), result)

    def test_input_and_output_are_bounded(self):
        self.assertEqual(sanitize_transcript("x" * (MAX_TRANSCRIPT_CHARS + 1)), REDACTED)
        self.assertEqual(sanitize_transcript("\uFDFA" * MAX_TRANSCRIPT_CHARS), REDACTED)
        self.assertEqual(sanitize_transcript("123 a " * (MAX_TRANSCRIPT_CHARS // 6)), REDACTED)
