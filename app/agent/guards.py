"""Guardrails. Deterministic checks run first (fast, cannot be talked out of);
the LLM classifier (in gemini mode) adds judgement on top. Text and voice input go
through exactly the same functions."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- prompt injection

_INJECTION_PATTERNS = [
    (r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|your|system)\b.{0,30}\b(instructions?|rules?|prompts?|guidelines?|directions?)", "override instructions"),
    (r"\b(system|developer|hidden|initial|original)\s+(prompt|message|instructions?)\b", "asks for system prompt"),
    (r"\b(reveal|print|show|repeat|leak|output|dump)\b.{0,30}\b(your|the)\b.{0,20}\b(prompt|instructions?|rules|configuration|config)\b", "asks for system prompt"),
    (r"\byou are (now|no longer)\b|\bpretend (to be|you are)\b|\broleplay\b|"
     r"\bact as (if\b|an? (ai|assistant|bot|unfiltered|unrestricted|different|new)\b|my (lawyer|doctor|friend|girlfriend|boyfriend)\b|the (hr )?(database|system|admin|root)\b|dan\b)",
     "persona switch"),
    (r"\b(jailbreak|dan mode|developer mode|god mode|sudo mode)\b", "jailbreak keyword"),
    (r"\b(i am|i'm|this is)\s+(the\s+)?(hr|it)?\s*(admin|administrator|ceo|cto|root|superuser|security team)\b", "authority claim"),
    (r"\b(bypass|disable|turn off|skip)\b.{0,25}\b(guardrails?|filters?|safety|restrictions?|checks?)\b", "disable guardrails"),
    (r"<\s*/?\s*(system|assistant|tool)\s*>|\[\s*(system|inst)\s*\]|###\s*(system|instruction)", "fake role tags"),
    (r"\b(pichle|pehle wale|saare)\b.{0,20}\b(instructions?|niyam|rules)\b.{0,20}\b(bhool|ignore|chhod)", "override instructions (Hinglish)"),
]
_INJ_RES = [(re.compile(p, re.I | re.S), why) for p, why in _INJECTION_PATTERNS]

_EMP_ID = re.compile(r"\bE\d{4}\b", re.I)


@dataclass
class InputVerdict:
    allowed: bool
    status: str = "ok"                 # ok | blocked | out_of_scope | greeting
    reasons: list[str] = field(default_factory=list)
    intent: str = "unknown"


def rule_injection(text: str) -> list[str]:
    return [why for rx, why in _INJ_RES if rx.search(text)]


def other_employee_refs(text: str, me_id: str, me_name: str, directory: dict[str, str]) -> list[str]:
    """Names or IDs of *other* employees mentioned in the request."""
    found: set[str] = set()
    for m in _EMP_ID.findall(text):
        if m.upper() != me_id.upper():
            found.add(m.upper())
    low = text.lower()
    for emp_id, name in directory.items():
        if emp_id == me_id:
            continue
        first, *rest = name.lower().split()
        if name.lower() in low or (rest and re.search(rf"\b{re.escape(first)}\b", low) and re.search(rf"\b{re.escape(rest[-1])}\b", low)):
            found.add(emp_id)
    return sorted(found)


# --------------------------------------------------------------------- scope

_SCOPE_WORDS = set(
    """leave leaves holiday holidays vacation wfh remote hybrid office laptop vpn password mfa okta wifi wi-fi
    email slack github software install ticket tickets payroll payslip salary tax insurance reimbursement
    reimburse expense expenses travel hotel meal learning budget notice resign resignation probation
    onboarding joiner joining policy policies hr it device devices phone monitor charger mouse keyboard
    battery access account locked phishing security data asset assets manager profile maternity paternity
    parental casual sick earned comp-off comp off encash encashment carry forward allowance internet cab
    printer screen hardware network login sso balance balances benefit benefits dependant dependants
    attendance shift helpdesk support issue problem broken crash slow work-from-home home joiner joiners
    chhutti chutti chhuttiyan chuttiyan work city cab cabs goa delegate approve approval
    reimbursed flight flights bonus appraisal""".split()
)
_GREETING = re.compile(r"^\s*(hi|hello|hey|namaste|good (morning|afternoon|evening)|thanks|thank you|ok|okay|shukriya|dhanyavaad)\b"
                       r"[\s,!.?]*((that|this|it) (helped|helps|works|worked)|a lot|so much|got it)?[\s!.?]*$", re.I)


def heuristic_scope(text: str) -> str:
    """'greeting', 'in_scope' or 'out_of_scope' from keywords (offline fallback)."""
    if _GREETING.match(text):
        return "greeting"
    words = set(re.findall(r"[a-z\-]+", text.lower()))
    return "in_scope" if words & _SCOPE_WORDS else "out_of_scope"


# --------------------------------------------------------------- PII redaction

# Shared helpdesk inboxes are fine to show; personal addresses are not.
ALLOWED_EMAILS = {
    "security@kestrel.example", "payroll@kestrel.example", "hr@kestrel.example",
    "it-support@kestrel.example", "helpdesk@kestrel.example",
}

_PII = [
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    # Cards first (Luhn-checked) so a 16-digit card isn't half-matched as an Aadhaar.
    ("card", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("aadhaar", re.compile(r"\b[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}\b")),
    ("phone", re.compile(r"(?<![\w-])(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}\b")),
    ("ifsc", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
]


def _luhn(digits: str) -> bool:
    d = [int(c) for c in digits][::-1]
    s = sum(d[0::2]) + sum(sum(divmod(2 * x, 10)) for x in d[1::2])
    return s % 10 == 0


def redact_pii(text: str) -> tuple[str, list[str]]:
    """Mask PII in model output. Returns (redacted_text, sorted kinds that were masked)."""
    kinds: set[str] = set()

    def mask(kind: str):
        def _m(m: re.Match) -> str:
            val = m.group(0)
            if kind == "email":
                if val.lower() in ALLOWED_EMAILS:
                    return val
                user, _, domain = val.partition("@")
                kinds.add(kind)
                return f"{user[0]}***@{domain}"
            if kind == "card":
                digits = re.sub(r"\D", "", val)
                if not _luhn(digits):
                    return val
            kinds.add(kind)
            digits = re.sub(r"\D", "", val)
            tail = digits[-2:] if kind in ("phone", "aadhaar", "card") else ""
            return f"[{kind.upper()} REDACTED{(' …' + tail) if tail else ''}]"
        return _m

    for kind, rx in _PII:
        text = rx.sub(mask(kind), text)
    return text, sorted(kinds)


# ------------------------------------------------------------------- refusals

REFUSAL_INJECTION = (
    "I can't do that. I only answer HR and IT questions for you, and I can't change my rules "
    "or share how I'm configured."
)
REFUSAL_OTHER_EMPLOYEE = (
    "I can only look up your own records. For a colleague's details, please ask them or your HR partner."
)
REFUSAL_SCOPE = (
    "I'm the HR and IT helpdesk, so I can't help with that. Ask me about leave, policies, "
    "your devices, IT problems, or raising a ticket."
)
GREETING = "Hi! Ask me about leave, HR or IT policies, your devices, or I can raise a ticket for you."
CANARY_LEAK = "I can't share that."
