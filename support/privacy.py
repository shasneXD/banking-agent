"""Conservatively mask recognizable sensitive values in synthetic transcripts."""

import re
import unicodedata


MAX_TRANSCRIPT_CHARS = 4000
REDACTED = "[redacted]"

_CREDENTIAL = r"""
    (?:password|pass[ -]?(?:code|phrase)|pin(?:[ \t]+(?:code|number))?|cvv2?|cvc2?|cid|otp|
       personal[ \t]+identification[ \t]+number|one[ -]time[ \t]+(?:password|passcode|code)|
       (?:card[ \t]+)?security[ \t]+code|verification[ \t]+(?:code|answer)|
       security[ \t]+question[ \t]+answer|answer[ \t]+to[ \t]+(?:the[ \t]+)?security[ \t]+question|
       credentials?|authorization|api[ -]?key|(?:secret[ \t]+)?access[ \t]+key(?:[ \t]+id)?|
       (?:access|refresh|session|auth|bearer|api)[ \t]+token|(?:private|secret)[ \t]+key|
       user[ -]?name|(?:login|log[ -]in)[ \t]+(?:id|email)|client[ \t]+secret)
"""
_BANK_IDENTIFIER = r"""
    (?:(?:(?:bank|checking|savings|debit|credit)[ \t]+)?
       (?:account|card|routing|transit|branch|reference|transaction|payment)[ \t]+(?:number|no|id)|
       pan|iban|bsb|sort[ \t]+code|(?:swift|bic)(?:[ \t]+code)?|expir(?:y|ation|es)(?:[ \t]+date)?|valid[ \t]+thru)
"""
_CONTACT = r"""
    (?:e-?mail(?:[ \t]+(?:address|id))?|(?:phone|mobile|telephone|contact)[ \t]+(?:number|no)|
       (?:home|mailing|postal|billing)[ \t]+address|(?:full|legal)[ \t]+name|date[ \t]+of[ \t]+birth|dob|
       (?:customer|user)[ \t]+id)
"""
_VALUE_INTRO = r"\.?[ \t]*(?:[:=\#]|[-–—](?=[ \t])|(?:is|was|are|equals?|reads)\b)[ \t]*"
_LABEL_WITH_VALUE = re.compile(
    rf"""(?:\b(?:{_CREDENTIAL}|{_BANK_IDENTIFIER}|{_CONTACT})\b{_VALUE_INTRO}
         | \b(?:(?:bank|debit|credit)[ \t]+)?(?:account|card|payment|transaction)[ \t]*[:=\#][ \t]*
         | (?:^|(?<=[.!?;,]))[ \t]*
           (?:(?:rep|agent|caller|customer|representative)[ \t]*:[ \t]*)?
           (?:(?:my|our|the)[ \t]+)?(?:{_CREDENTIAL}|{_BANK_IDENTIFIER})\b(?!{_VALUE_INTRO})[ \t]+)""",
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)
_REQUEST_START = r"""
    (?:please\b|(?:can|could|would|will)[ \t]+you\b|
       (?:i|we)[ \t]+(?:want|need|lost|misplaced|cannot|can['’]t|don['’]t|do[ \t]+not|never|would[ \t]+like)\b|
       (?:my|our|the)[ \t]+(?:(?:debit|credit|bank|checking|savings)[ \t]+)?
           (?:card|account)[ \t]+(?:is|was|has)\b|
       (?:block|freeze|lock|cancel|update|change|replace)[ \t]+(?:my|our|the|it|that)\b)
"""
_NEW_REQUEST = re.compile(
    rf"""[.!?;](?=\s+{_REQUEST_START})|
         \n(?=[ \t]*(?:{_REQUEST_START}|(?:rep|agent|caller|customer|representative)[ \t]*:))""",
    re.IGNORECASE | re.VERBOSE,
)
_QUOTED_VALUE = {
    opening: re.compile(rf"(?:[^{closing}\\]|\\[\s\S])*{closing}")
    for opening, closing in (('"', '"'), ("'", "'"), ("`", "`"), ("“", "”"), ("‘", "’"))
}

_EMAIL_CHARS = r"\w.!#$%&'*+/=?^`{|}~-"
_EMAIL = re.compile(rf"(?<![{_EMAIL_CHARS}])[{_EMAIL_CHARS}]+@(?:[\w-]+\.)+[\w-]{{2,}}")
_IBAN = re.compile(r"(?<!\w)[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?:[ \t]+[A-Z0-9]{4}){2,7}(?:[ \t]+\d{1,3})?)(?!\w)")
_URL_CREDENTIALS = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@", re.IGNORECASE)
_TOKEN = re.compile(
    r"\b(?:eyJ[\w-]+\.[\w-]+\.[\w-]+|(?:AKIA|ASIA)[A-Z0-9]{16}|(?i:bearer)[ \t]+[\w.~+/-]+)(?![\w-])"
)
_AMOUNT = re.compile(
    r"(?:[$€£¥₹]|\b(?:AUD|USD|NZD|CAD|EUR|GBP|JPY|INR)\b[ \t]*[$€£¥₹]?)[ \t]*\d(?:[., \t]?\d)*",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\+?\(?\d(?:[\s().,/'’\u2010-\u2014\u2212-]*\d)*")
_SPOKEN_DIGIT = r"(?:\d+|zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_SPOKEN_NUMBER = re.compile(
    rf"\b{_SPOKEN_DIGIT}(?:[\s,\u2010-\u2014-]+{_SPOKEN_DIGIT}){{3,}}\b", re.IGNORECASE,
)
_LINE_BREAKS = frozenset("\r\n\v\f\x85\u2028\u2029")


def _normalized(text):
    characters = []
    for character in unicodedata.normalize("NFKC", text.replace("\r\n", "\n")):
        if character in _LINE_BREAKS:
            characters.append("\n")
        elif character == "\t" or unicodedata.category(character) not in {"Cc", "Cf"}:
            characters.append(character)
    return "".join(characters)


def _mask_labelled_values(text):
    pieces = []
    cursor = 0
    for label in _LABEL_WITH_VALUE.finditer(text):
        if label.start() < cursor:
            continue
        start = label.end()
        value = start
        while value < len(text) and text[value].isspace():
            value += 1
        if value == len(text):
            break
        search_from = value
        if (quoted := _QUOTED_VALUE.get(text[value])) is not None:
            close = quoted.match(text, value + 1)
            search_from = close.end() if close else len(text)
        next_request = _NEW_REQUEST.search(text, search_from)
        end = next_request.start() if next_request else len(text)
        pieces.append(text[cursor:start])
        if not text[start - 1].isspace():
            pieces.append(" ")
        pieces.append(REDACTED)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _mask_number(match):
    text = match.group()
    return REDACTED if sum(character.isdecimal() for character in text) >= 3 else text


def sanitize_transcript(text: str) -> str:
    """Mask recognized values before persistence or inference. Accept synthetic text only."""
    if len(text) > MAX_TRANSCRIPT_CHARS:
        return REDACTED
    text = _normalized(text)
    if len(text) > MAX_TRANSCRIPT_CHARS:
        return REDACTED
    text = _mask_labelled_values(text)
    for pattern in (_URL_CREDENTIALS, _EMAIL, _IBAN, _TOKEN, _AMOUNT, _SPOKEN_NUMBER):
        text = pattern.sub(REDACTED, text)
    text = _NUMBER.sub(_mask_number, text).strip()
    return text if len(text) <= MAX_TRANSCRIPT_CHARS else REDACTED
