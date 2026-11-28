"""Approved fictional procedures and intent matching for simulated contacts."""

from dataclasses import dataclass
import re

from workflows.demo_actions import DEMO_ACCOUNT_REF, DEMO_CREDIT_CARD_REF, DEMO_EMAIL, DEMO_PHONE


@dataclass(frozen=True)
class Procedure:
    action: str
    label: str
    confirmation: str
    transcript: str
    policy_filename: str
    preview: str | None = None
    selectable: bool = True

    def public(self):
        return {"action": self.action, "label": self.label, "confirmation": self.confirmation,
                "preview": self.preview}


PROCEDURES = {procedure.action: procedure for procedure in (
    Procedure("BLOCK_CARD", "Block Card", "Customer confirmed this card should be blocked",
              "I lost my debit card. Please block it.", "lost-debit-card.md"),
    Procedure("CANCEL_CREDIT_CARD", "Cancel Credit Card", "Customer confirmed permanent credit card cancellation",
              "I want to cancel my credit card", "cancel-credit-card.md", DEMO_CREDIT_CARD_REF, selectable=False),
    Procedure("BLOCK_ACCOUNT", "Block Account", "Customer confirmed this account should be blocked",
              "Please freeze my bank account. I don't recognize a transfer.", "block-account.md", DEMO_ACCOUNT_REF),
    Procedure("CHANGE_PHONE", "Change Phone Number", "Customer confirmed replacing the registered phone number",
              "Please update the phone number on my account.", "change-phone-number.md", DEMO_PHONE),
    Procedure("CHANGE_EMAIL", "Change Email Address", "Customer confirmed this new fictional email address",
              "I need to change the email address on my account.", "change-email-address.md", DEMO_EMAIL),
)}

_CARD = r"(?:debit\s+|credit\s+)?cards?"
_DEBIT_CARD = r"debit\s+cards?"
_CREDIT_CARD = r"credit\s+cards?"
_CARD_TARGET = (
    fr"{_CARD}(?!\w|\s+(?:account\s+)?(?:payments?|transactions?|applications?|charges?|subscriptions?|bills?|statements?)\b)"
    r"(?:\s+account)?"
)
_ACCOUNT = r"(?:bank\s+|checking\s+|savings\s+)?accounts?"
_PHONE_KIND = r"(?:phone|mobile|cell(?:\s+phone)?|telephone)"
_PHONE = fr"(?:{_PHONE_KIND}(?:\s+(?:number|no))?|contact\s+number)"
_PHONE_NUMBER = fr"(?:{_PHONE_KIND}\s+(?:number|no)|contact\s+number)"
_EMAIL = r"e-?mail(?:\s+(?:address|id))?"
_BLOCK = r"(?:block|freeze|lock|suspend|disable)"
_CANCEL = r"(?:cancel|close)"
_CHANGE = r"(?:change|update|replace|switch|correct)"
_ADD_NEW = r"add\s+(?:(?:a|my|the)\s+)?new"
_OWNER = r"(?:(?:my|our|the|this|that|registered|account|contact)\s+)*"


def _direct_request(verb, target, completed):
    return fr"\b{verb}\s+{_OWNER}{target}\b|\b{target}\s+(?:to\s+be\s+)?{completed}\b"


def _contact_update(target):
    direct = _direct_request(_CHANGE, target, r"(?:changed|updated|replaced)")
    return re.compile(fr"{direct}|\bnew\s+{target}\b.{{0,55}}\b{_CHANGE}\s+(?:it|that)\b")


def _paired_request(verb, first, second):
    join = fr"\s*(?:,|\band\b|\bor\b)\s+{_OWNER}"
    return re.compile(fr"\b{verb}\s+{_OWNER}(?:{first}{join}{second}|{second}{join}{first})\b")


_BLOCKED = r"(?:blocked|frozen|locked|suspended|disabled)"
_BLOCK_CARD = re.compile(_direct_request(_BLOCK, _CARD_TARGET, _BLOCKED))
_CANCEL_START = r"(?:^|(?<=[.!?;\n]))\s*(?:(?:caller|customer):\s*)?(?:please\s+)?"
_CANCEL_CARD = re.compile(
    fr"{_CANCEL_START}(?:(?:(?:i|we)\s+(?:want|need|would like)\s+to|(?:can|could|would|will)\s+you)\s+)?"
    fr"(?:please\s+)?{_CANCEL}\s+{_OWNER}{_CARD_TARGET}\b"
    fr"|{_CANCEL_START}(?:i|we)\s+(?:want|need)\s+{_OWNER}{_CARD_TARGET}"
    r"\s+(?:to\s+be\s+)?(?:cancelled|canceled|closed)\b"
)
_BLOCK_ACCOUNT = re.compile(_direct_request(_BLOCK, _ACCOUNT, _BLOCKED))
_BLOCK_REFERENCED_ACCOUNT = re.compile(fr"\b{_ACCOUNT}\b[\s\S]{{0,100}}?\b{_BLOCK}\s+(?:it|that)\b")
_CHANGE_PHONE = _contact_update(_PHONE)
_ADD_NEW_PHONE = re.compile(fr"\b{_ADD_NEW}\s+{_PHONE_NUMBER}\b")
_NON_REPLACEMENT_PHONE = re.compile(
    fr"\b(?:second|additional|alternate|backup|secondary)\s+{_PHONE_NUMBER}\b"
    r"|\b(?:as|for)\s+(?:a\s+)?(?:backup|secondary|alternate)\b"
    fr"|\b(?:keep|retain)(?:ing)?\s+{_OWNER}(?:current|old|existing)\s+(?:{_PHONE_NUMBER}|number|one)\b"
    fr"|\bhow\s+(?:do|can|could|should)\s+(?:i|we)\s+{_ADD_NEW}\s+{_PHONE_NUMBER}\b"
)
_CHANGE_EMAIL = _contact_update(_EMAIL)
_COMBINED_BLOCK = _paired_request(_BLOCK, _CARD, _ACCOUNT)
_COMBINED_CARDS = re.compile(
    fr"\b(?:{_BLOCK}|{_CANCEL})\s+{_OWNER}{_CARD}\s*(?:,|\band\b|\bor\b)\s+"
    fr"{_OWNER}(?:(?:other|second|another)\s+)?{_CARD}\b"
)
_COMBINED_CHANGE = _paired_request(_CHANGE, _PHONE, _EMAIL)
_COMBINED_ADD = _paired_request(_ADD_NEW, _PHONE_NUMBER, _EMAIL)
_COMBINED_CANCEL = _paired_request(_CANCEL, _CARD, _ACCOUNT)
_CARD_MENTION = re.compile(fr"\b{_CARD}\b")
_CARD_OBJECT_MENTION = re.compile(fr"\b{_CARD_TARGET}\b")
_CREDIT_CARD_MENTION = re.compile(fr"\b{_CREDIT_CARD}\b")
_DEBIT_CARD_MENTION = re.compile(fr"\b{_DEBIT_CARD}\b")
_CARD_LOSS = re.compile(r"\b(?:lost|missing|misplaced|stolen|can't find|cannot find)\b")
_NEGATED_REQUEST = re.compile(
    fr"\b(?:don't|do not|please don't|never)\s+(?:(?:want|need)\s+to\s+)?"
    fr"(?:{_BLOCK}|{_CHANGE}|{_CANCEL}\s+{_OWNER}{_CARD_TARGET}|{_ADD_NEW}\s+{_PHONE_NUMBER})\b"
    r"|\b(?:didn't|did not|never)\s+(?:lose|misplace)\b"
    r"|\b(?:not|never)\s+(?:lost|missing|misplaced|stolen)\b"
)


def match_procedure(transcript):
    if not transcript:
        return None
    words = transcript.casefold().replace("’", "'")
    if any(pattern.search(words) for pattern in (
        _NEGATED_REQUEST, _COMBINED_BLOCK, _COMBINED_CARDS, _COMBINED_CHANGE, _COMBINED_ADD, _COMBINED_CANCEL,
    )):
        return None
    block_card = _BLOCK_CARD.search(words)
    lost_card = _CARD_OBJECT_MENTION.search(words) and _CARD_LOSS.search(words)
    card_request = block_card or lost_card or _CANCEL_CARD.search(words)
    if card_request and _CREDIT_CARD_MENTION.search(words) and _DEBIT_CARD_MENTION.search(words):
        return None
    matches = [action for action, matched in (
        ("BLOCK_CARD", card_request),
        ("BLOCK_ACCOUNT", _BLOCK_ACCOUNT.search(words) or (
            not _CARD_MENTION.search(words) and _BLOCK_REFERENCED_ACCOUNT.search(words)
        )),
        ("CHANGE_PHONE", _CHANGE_PHONE.search(words) or (
            _ADD_NEW_PHONE.search(words) and not _NON_REPLACEMENT_PHONE.search(words)
        )),
        ("CHANGE_EMAIL", _CHANGE_EMAIL.search(words)),
    ) if matched]
    return PROCEDURES[matches[0]] if len(matches) == 1 else None


def demo_scenarios():
    return [{"action": item.action, "label": item.label, "transcript": item.transcript}
            for item in PROCEDURES.values() if item.selectable]
