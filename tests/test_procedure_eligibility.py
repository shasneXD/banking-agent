import unittest

from support.procedures import PROCEDURES, eligible_procedure, match_procedure


class ProcedureEligibilityTests(unittest.TestCase):
    def test_previously_verified_synthetic_requests_are_eligible(self):
        cases = {
            "BLOCK_CARD": (
                "I lost my debit card. Please block it.",
                "My debit card was stolen on the train this morning.",
                "I misplaced my card on the bus.",
                "My debit card is missing.",
                "I want to cancel my credit card",
                "Could you close my credit card account?",
                "Please temporarily block my credit card.",
            ),
            "BLOCK_ACCOUNT": (
                "There's a transfer I don't recognize. Could you lock my checking account right away?",
                "Please freeze my bank account. I don't recognize a transfer.",
            ),
            "CHANGE_PHONE": (
                "I want to add a new phone number",
                "I have a new mobile number. Can you update it?",
                "Please add my new mobile number.",
            ),
            "CHANGE_EMAIL": (
                "My contact details are out of date. Please update my e-mail address.",
                "I need to update my email address on my account.",
                "I need to change my registered email ID.",
            ),
        }
        for action, transcripts in cases.items():
            for transcript in (PROCEDURES[action].transcript, *transcripts):
                with self.subTest(action=action, transcript=transcript):
                    self.assertIs(eligible_procedure(transcript), PROCEDURES[action])

    def test_advisory_match_does_not_authorize_control_for_unclear_context(self):
        cases = (
            "How do I block my debit card?",
            "My card was stolen. Do I need to block it?",
            "What happens when I update my phone number?",
            "Please explain how to update the email address on my account.",
            "My card was stolen, hypothetically. Please block it.",
            "If I lost my debit card, please block it.",
            "Please freeze my bank account only after that transfer settles.",
            "Please freeze my bank account only  after that transfer settles.",
            "Please update my phone number unless the old one still works.",
            "The customer said, ‘My debit card was stolen. Please block it.’",
            "The note says this: My card was stolen. Please block my card.",
            "My friend asked me to change my email address.",
            "Representative: Please update my email address.",
            "She lost her debit card.",
            "My debit card was lost. I found it, never mind.",
            "Please block my card. Actually, hold off.",
            "Please block my card. Actually, don't.",
            "Please freeze my checking account or my savings account.",
            "Please block my card or change the payment method.",
            "Please block my debit cards.",
        )
        for transcript in cases:
            with self.subTest(transcript=transcript):
                self.assertIsNotNone(match_procedure(transcript))
                self.assertIsNone(eligible_procedure(transcript))

    def test_conflicting_or_unmatched_requests_have_no_eligible_action(self):
        for transcript in (
            "Please block my card and update my phone number.",
            "Please change my phone number and my email address.",
            "Please tell me last month's balance.",
            "I want to add a second phone number.",
        ):
            with self.subTest(transcript=transcript):
                self.assertIsNone(eligible_procedure(transcript))
