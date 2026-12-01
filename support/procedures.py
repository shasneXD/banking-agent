"""Approved fictional procedures and intent matching for simulated contacts."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, field_validator

from workflows.demo_actions import DEMO_ACCOUNT_REF, DEMO_CREDIT_CARD_REF, DEMO_EMAIL, DEMO_PHONE, DemoAction


POLICY_DIR = Path(__file__).resolve().parents[1] / "policies"


class ProcedureMetadata(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True)

    procedure_name: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    button_label: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    confirmation_text: Annotated[str, StringConstraints(min_length=1, max_length=320)]
    action_id: Literal["BLOCK_CARD"] | DemoAction

    @field_validator("procedure_name", "button_label", "confirmation_text")
    @classmethod
    def display_text(cls, value):
        if not value.isprintable() or value != value.strip():
            raise ValueError("Procedure display text must be printable and have no outer whitespace")
        return value


@dataclass(frozen=True)
class Procedure:
    action: str
    transcript: str
    policy_filename: str
    preview: str | None = None
    selectable: bool = True

    def public(self, metadata: ProcedureMetadata):
        if metadata.action_id != self.action:
            raise ValueError("Procedure metadata belongs to a different action")
        return {"action": self.action, "label": metadata.button_label, "confirmation": metadata.confirmation_text,
                "preview": self.preview, "procedure_name": metadata.procedure_name}


PROCEDURES = {procedure.action: procedure for procedure in (
    Procedure("BLOCK_CARD", "I lost my debit card. Please block it.", "lost-debit-card.md"),
    Procedure("CANCEL_CREDIT_CARD", "I want to cancel my credit card", "cancel-credit-card.md",
              DEMO_CREDIT_CARD_REF, selectable=False),
    Procedure("BLOCK_ACCOUNT", "Please freeze my bank account. I don't recognize a transfer.", "block-account.md",
              DEMO_ACCOUNT_REF),
    Procedure("CHANGE_PHONE", "Please update the phone number on my account.", "change-phone-number.md", DEMO_PHONE),
    Procedure("CHANGE_EMAIL", "I need to change the email address on my account.", "change-email-address.md", DEMO_EMAIL),
)}


def validate_policy_metadata(attributes, expected_action: str) -> ProcedureMetadata | None:
    if not isinstance(attributes, dict) or not isinstance(expected_action, str):
        return None
    procedure = PROCEDURES.get(expected_action)
    if procedure is None or not procedure.selectable:
        return None
    fields = {name: attributes[name] for name in ProcedureMetadata.model_fields if name in attributes}
    try:
        metadata = ProcedureMetadata.model_validate(fields)
    except ValidationError:
        return None
    return metadata if metadata.action_id == expected_action else None


def load_policy_metadata(procedure: Procedure) -> ProcedureMetadata | None:
    path = POLICY_DIR / f"{procedure.policy_filename}.metadata.json"
    try:
        sidecar = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    attributes = sidecar.get("metadataAttributes") if isinstance(sidecar, dict) else None
    if not isinstance(attributes, dict):
        return None
    values = {}
    for name in ProcedureMetadata.model_fields:
        attribute = attributes.get(name)
        value = attribute.get("value") if isinstance(attribute, dict) else None
        if isinstance(value, dict) and value.get("type") == "STRING":
            values[name] = value.get("stringValue")
    return validate_policy_metadata(values, procedure.action)


_CARD = r"(?:debit\s+|credit\s+)?cards?"
_DEBIT_CARD = r"debit\s+cards?"
_CREDIT_CARD = r"credit\s+cards?"
_NON_CARD_OBJECT = r"(?:payments?|transactions?|applications?|charges?|subscriptions?|bills?|statements?)"
_CARD_TARGET = (
    fr"{_CARD}(?!\w|\s+(?:account\s+)?{_NON_CARD_OBJECT}\b)"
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


_REQUEST_LEAD = r"(?:(?:i|we)\s+(?:want|need|would like)\s+to\s+|(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
_REQUEST_START = _CANCEL_START + _REQUEST_LEAD
_ONE_CARD = fr"(?:debit\s+|credit\s+)?card\b(?!\s+(?:account\s+)?{_NON_CARD_OBJECT}\b)(?:\s+account\b)?"
_ONE_ACCOUNT = r"(?:bank\s+|checking\s+|savings\s+)?account\b(?!\s+(?:access|login|payments?|transactions?)\b)"
_ONE_EMAIL = r"e-?mail(?:\s+(?:address|id))?\b(?!\s+(?:addresses|ids)\b)"

_UNSUITABLE_REQUEST = re.compile(
    r"\b(?:if|unless|provided that|on condition that|as long as|in case|only (?:when|after)|until)\b"
    r"|\b(?:hypothetical(?:ly)?|suppose|imagine|pretend|assuming|considering|thinking about|for example)\b"
    r"|\b(?:how (?:to|do|can|could|would|should)|what (?:happens|would happen)|(?:can|could|would|should) (?:i|we))\b"
    r"|\b(?:do (?:i|we) (?:need|have) to|is (?:it possible|there a way) to)\b"
    r"|\b(?:please|(?:can|could|would|will) you) (?:tell|explain|show|advise)\b"
    r"|\b(?:say|said|says|told|asked|reported|mentioned|wrote|reads)\s*"
    r"(?:[:,'\"“‘]|\bthis:|\b(?:that|me to|us to|the following|as follows)\b)"
    r"|\b(?:he|she|they|the (?:caller|customer|rep|agent))\s+(?:said|says|told|asked|reported|mentioned|wrote)\b"
    r"|(?:^|[\n.!?;])\s*(?:agent|rep|representative):"
    r"|\b(?:on behalf of|someone else's|never mind|changed my mind|forget (?:it|that)|hold off|not yet)\b"
    r"|\b(?:don't|do not)(?:\s+(?:proceed|do (?:it|that|anything))\b|(?=[.!?;]|$))"
    fr"|\b(?:found|recovered)\s+(?:it|(?:my|our|the)\s+{_ONE_CARD})\b"
    fr"|\b(?:or|rather than|instead of)\s+(?:{_BLOCK}|{_CANCEL}|{_CHANGE}|{_ADD_NEW})\b"
    fr"|\b(?:card|account|number|address)\s+(?:and|or)\s+{_OWNER}(?:other\s+)?"
    fr"(?:{_CARD}|{_ACCOUNT}|{_PHONE_NUMBER}|{_EMAIL})\b"
)

_OWN_CARD_LOSS = re.compile(
    fr"{_CANCEL_START}(?:(?:i|we)\s+(?:have\s+)?(?:just\s+)?"
    fr"(?:lost|misplaced|can't find|cannot find)\s+(?:my|our)\s+{_ONE_CARD}"
    fr"|(?:my|our)\s+{_ONE_CARD}\s+(?:is|was|has been|got|went)\s+(?:lost|missing|misplaced|stolen)\b)"
)


def _requested_contact_change(target, verb):
    return re.compile(
        fr"{_REQUEST_START}{verb}\s+{_OWNER}{target}\b"
        fr"|{_CANCEL_START}(?:i|we)\s+have\s+(?:a|an)\s+new\s+{target}\b[.,;\n]\s*"
        fr"{_REQUEST_LEAD}{_CHANGE}\s+(?:it|that)\b"
    )


_EXPLICIT_REQUESTS = {
    "BLOCK_CARD": re.compile(fr"{_REQUEST_START}(?:temporarily\s+)?(?:{_BLOCK}|{_CANCEL})\s+{_OWNER}{_ONE_CARD}"),
    "BLOCK_ACCOUNT": re.compile(fr"{_REQUEST_START}{_BLOCK}\s+{_OWNER}{_ONE_ACCOUNT}"),
    "CHANGE_PHONE": _requested_contact_change(_PHONE_NUMBER, fr"(?:{_CHANGE}|{_ADD_NEW})"),
    "CHANGE_EMAIL": _requested_contact_change(_ONE_EMAIL, _CHANGE),
}


def eligible_procedure(transcript):
    """Require a clear request before offering controls in the synthetic demo."""
    candidate = match_procedure(transcript)
    if candidate is None:
        return None
    words = re.sub(r"[^\S\n]+", " ", transcript.casefold().replace("’", "'"))
    if _UNSUITABLE_REQUEST.search(words):
        return None
    explicit = _EXPLICIT_REQUESTS[candidate.action].search(words)
    own_lost_card = candidate.action == "BLOCK_CARD" and _OWN_CARD_LOSS.search(words)
    return candidate if explicit or own_lost_card else None


def demo_scenarios(*, include_labels=True):
    scenarios = []
    for item in PROCEDURES.values():
        if item.selectable:
            metadata = load_policy_metadata(item) if include_labels else None
            scenarios.append({"action": item.action, "label": metadata.button_label if metadata else None,
                              "transcript": item.transcript})
    return scenarios
