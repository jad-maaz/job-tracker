"""Email noise filtering, job relevance check, status classification, and metadata extraction."""

from __future__ import annotations

import re
from email.utils import parseaddr
from typing import Any

STATUS_ACCEPTED = "ACCEPTED"
STATUS_REJECTED = "REJECTED"
STATUS_ACTIVE = "ACTIVE"
STATUS_PENDING = "PENDING"
STATUS_UNDETERMINED = "UNDETERMINED"

ATS_DOMAINS = (
    "greenhouse.io",
    "lever.co",
    "myworkdayjobs.com",
    "ashbyhq.com",
    "icims.com",
    "smartrecruiters.com",
    "taleo.net",
    "bamboohr.com",
    "workday.com",
    "jobvite.com",
)

GENERIC_EMAIL_DOMAINS = (
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "icloud.com",
    "me.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "linkedin.com",
    "indeed.com",
    "glassdoor.com",
    "ziprecruiter.com",
)

NOISE_DOMAINS = (
    "levels.fyi",
    "leetcode.com",
    "jobradar.io",
    "jobradar.ai",
    "jobradar.com",
    "jobradar.app",
    "substack.com",
    "medium.com",
    "quora.com",
    "rentcafe.com",
    "appfolio.com",
    "buildium.com",
    "yardi.com",
    "apartments.com",
    "zillow.com",
    "mint.com",
    "creditkarma.com",
)

JOB_BOARD_DOMAINS = (
    "indeed.com",
    "linkedin.com",
    "glassdoor.com",
    "ziprecruiter.com",
    "wellfound.com",
    "dice.com",
    "monster.com",
)

NOISE_DIGEST_PHRASES = (
    "jobs for you",
    "new jobs matching",
    "job alert",
    "job alerts",
    "trakker alerts",
    "jobs matching your",
    "recommended jobs",
    "new roles",
    "new role",
    "just posted",
    "sees you as a top applicant",
    "product updates",
    "invited to apply",
    "jobs you might like",
    "matches your profile",
    "based on your resume",
    "based on your search",
    "top jobs for you",
    "similar jobs",
    "salary data",
    "compensation report",
    "submit your salary",
    "top paying companies",
)

UNCONDITIONAL_NOISE_WORDS = (
    "rent",
    "rental",
)

NON_JOB_EXCLUSION_PHRASES = (
    "rent statement",
    "rental statement",
    "monthly rent",
    "lease agreement",
    "lease renewal",
    "rental application",
    "tenant portal",
    "security deposit",
    "utility bill",
    "credit card statement",
    "bank statement",
    "minimum payment",
    "amount due",
    "payment due",
    "auto-pay",
    "receipt for your payment",
    "levels.fyi",
)

# Keywords that indicate an email with an unsubscribe footer is still application-related
APPLICATION_SIGNAL_WORDS = (
    "candidacy",
    "interview",
    "recruiter",
    "hiring team",
    "talent acquisition",
    "thank you for applying",
    "application received",
    "we received your application",
    "application submitted",
    "thanks for your interest",
    "application was sent",
    "indeed application",
    "your application to",
    "not moving forward",
    "regret to inform",
    "decided not to proceed",
    "not selected",
    "other candidates",
    "filled the position",
    "schedule a call",
    "coding challenge",
    "coding assessment",
    "technical assessment",
    "online assessment",
    "phone screen",
    "offer of employment",
    "pleased to offer",
    "excited to offer",
    "offer letter",
    "job offer",
    "extend an offer",
)

STRONG_JOB_PHRASES = (
    "candidacy",
    "interview",
    "recruiter",
    "hiring team",
    "talent acquisition",
    "phone screen",
    "coding challenge",
    "coding assessment",
    "technical assessment",
    "online assessment",
    "take-home",
    "hackerrank",
    "codesignal",
    "coderpad",
    "thank you for applying",
    "application received",
    "we received your application",
    "application submitted",
    "thanks for your interest",
    "application was sent",
    "indeed application",
    "your application to",
    "offer of employment",
    "pleased to offer",
    "excited to offer",
    "happy to offer",
    "delighted to offer",
    "thrilled to offer",
    "formal offer",
    "official offer",
    "offer letter",
    "job offer",
    "written offer",
    "extend an offer",
    "extending an offer",
    "extend you an offer",
    "not moving forward",
    "will not be moving forward",
    "won't be moving forward",
    "regret to inform",
    "decided not to proceed",
    "not selected",
    "other candidates",
    "filled the position",
    "unable to extend an offer",
    "unable to offer",
    "cannot extend an offer",
)

# Generic words require at least 2 distinct matches when not from an ATS domain
GENERIC_JOB_WORDS = (
    "application",
    "applying",
    "applied",
    "position",
    "role",
    "job",
    "career",
    "careers",
    "hiring",
    "candidate",
    "resume",
    "cv",
    "opening",
    "opportunity",
    "requisition",
    "next steps",
    "availability",
    "assessment",
    "engineer",
    "developer",
    "analyst",
    "manager",
    "designer",
    "scientist",
    "intern",
    "internship",
    "coordinator",
    "specialist",
    "architect",
)

STATUS_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        STATUS_REJECTED,
        (
            "unfortunately",
            "not moving forward",
            "will not be moving forward",
            "won't be moving forward",
            "other candidates",
            "filled the position",
            "not selected",
            "regret to inform",
            "decided not to proceed",
            "unable to extend an offer",
            "unable to offer",
            "cannot extend an offer",
        ),
    ),
    (
        STATUS_ACCEPTED,
        (
            "offer of employment",
            "pleased to offer",
            "excited to offer",
            "happy to offer",
            "delighted to offer",
            "thrilled to offer",
            "formal offer",
            "official offer",
            "offer letter",
            "job offer",
            "written offer",
            "extend an offer",
            "extending an offer",
            "extend you an offer",
            "accepted your offer",
            "welcome to the team",
        ),
    ),
    (
        STATUS_ACTIVE,
        (
            "interview",
            "schedule a call",
            "coding challenge",
            "coding assessment",
            "technical assessment",
            "online assessment",
            "assessment",
            "availability",
            "next steps",
            "phone screen",
            "hackerrank",
            "codesignal",
            "coderpad",
        ),
    ),
    (
        STATUS_PENDING,
        (
            "thank you for applying",
            "application received",
            "we received your application",
            "application submitted",
            "thanks for your interest",
            "application was sent",
            "indeed application",
            "your application to",
        ),
    ),
)

_GENERIC_SENDER_NAMES = {
    "no-reply",
    "no reply",
    "noreply",
    "do not reply",
    "donotreply",
    "notifications",
    "notification",
    "careers",
    "recruiting",
    "recruitment",
    "talent",
    "talent acquisition",
    "hiring",
    "hiring team",
    "hr",
    "jobs",
    "team",
    "support",
    "info",
    "greenhouse",
    "lever",
    "workday",
    "myworkday",
    "ashby",
    "icims",
    "smartrecruiters",
    "taleo",
    "bamboohr",
    "jobvite",
    "linkedin",
    "indeed",
}

_STOP_COMPANY_PHRASES = {
    "this time",
    "the moment",
    "your earliest",
    "our team",
    "the team",
    "us",
    "you",
    "all",
    "least",
    "any",
    "a later",
    "future",
    "present",
    "home",
    "work",
}

_STOP_ROLE_WORDS = {
    "a",
    "an",
    "the",
    "this",
    "that",
    "our",
    "your",
    "my",
    "new",
    "open",
    "available",
    "future",
}

_COMPANY_LEGAL_SUFFIXES = (
    "incorporated",
    "corporation",
    "limited",
    "company",
    "inc",
    "corp",
    "llc",
    "llp",
    "ltd",
    "plc",
    "gmbh",
    "co",
)


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _contains_phrase(text_lower: str, phrase: str) -> bool:
    escaped = re.escape(phrase)
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text_lower) is not None


def _contains_any_phrase(text_lower: str, phrases: tuple[str, ...]) -> bool:
    return any(_contains_phrase(text_lower, phrase) for phrase in phrases)


def extract_sender_email(sender: str) -> str:
    """Return the normalized lowercase email address parsed from a From header."""
    _, addr = parseaddr(sender or "")
    return addr.strip().lower()


def _extract_sender_domain(sender: str) -> tuple[str, str]:
    """Return (display_name, domain_lower) parsed from a From header."""
    display_name, addr = parseaddr(sender or "")
    domain = ""
    if "@" in addr:
        domain = addr.split("@", 1)[1].strip().lower()
    return display_name.strip(), domain


def _is_domain_in_list(domain: str, domain_list: tuple[str, ...]) -> bool:
    if not domain:
        return False
    return any(domain == item or domain.endswith("." + item) for item in domain_list)


def _is_ats_sender(sender: str) -> bool:
    _, domain = _extract_sender_domain(sender)
    if _is_domain_in_list(domain, ATS_DOMAINS):
        return True
    sender_lower = (sender or "").lower()
    return any(ats in sender_lower for ats in ATS_DOMAINS)


def normalize_company_key(company_name: str | None) -> str:
    """Normalize a company name for deduplication (strips legal suffixes & punctuation)."""
    cleaned = re.sub(r"[^\w\s&]", " ", (company_name or "").lower())
    cleaned = _normalize_space(cleaned)
    if not cleaned:
        return ""
    tokens = cleaned.split()
    while len(tokens) > 1 and tokens[-1] in _COMPANY_LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def normalize_role_key(role_title: str | None) -> str:
    """Normalize a role title for deduplication (strips embedded job IDs & punctuation)."""
    text = (role_title or "").strip()
    if not text or text.lower() == "unknown role":
        return ""
    text = re.sub(
        r"[\(\[]\s*(?:req(?:uisition)?|job|id)?\s*[#: -]*[A-Z0-9\-_]*\d[A-Z0-9\-_]*\s*[\)\]]",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+(?:position|role)$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[^\w\s+#]", " ", text.lower())
    return _normalize_space(text)


def is_noise(subject: str, body: str, sender: str = "") -> bool:
    """Return True if the email is a job alert digest, blocked domain, billing/rent email, or newsletter."""
    _, domain = _extract_sender_domain(sender)
    if _is_domain_in_list(domain, NOISE_DOMAINS):
        return True

    combined_lower = _normalize_space(f"{subject} {body}").lower()
    if not combined_lower:
        return True

    if _contains_any_phrase(combined_lower, UNCONDITIONAL_NOISE_WORDS):
        return True

    if _contains_any_phrase(combined_lower, NOISE_DIGEST_PHRASES):
        return True

    if not _is_ats_sender(sender) and _contains_any_phrase(
        combined_lower, NON_JOB_EXCLUSION_PHRASES
    ):
        return True

    if "unsubscribe" in combined_lower and not _contains_any_phrase(
        combined_lower, APPLICATION_SIGNAL_WORDS
    ):
        return True

    return False


def is_job_relevant(sender: str, subject: str, body: str) -> bool:
    """Return True if the email comes from an ATS domain or matches job-application context."""
    if _is_ats_sender(sender):
        return True

    combined_lower = _normalize_space(f"{subject} {body}").lower()
    if _contains_any_phrase(combined_lower, STRONG_JOB_PHRASES):
        return True

    # Job boards (Indeed, LinkedIn, etc.) must match an explicit application/status phrase above
    _, domain = _extract_sender_domain(sender)
    if _is_domain_in_list(domain, JOB_BOARD_DOMAINS):
        return False

    generic_hits = sum(
        1 for word in GENERIC_JOB_WORDS if _contains_phrase(combined_lower, word)
    )
    return generic_hits >= 2


def classify_status(subject: str, body: str) -> str:
    """Classify a job-relevant email into REJECTED, ACCEPTED, ACTIVE, PENDING, or UNDETERMINED."""
    combined_lower = _normalize_space(f"{subject} {body}").lower()
    for status, phrases in STATUS_KEYWORDS:
        if _contains_any_phrase(combined_lower, phrases):
            return status
    return STATUS_UNDETERMINED


def extract_job_id(subject: str, body: str) -> str:
    """Extract a requisition/job ID if present (must contain at least one digit)."""
    sources = (_normalize_space(subject), _normalize_space(body[:2500]))
    patterns = (
        r"\b(?:job|req(?:uisition)?|posting|position|reference|ref)\s*(?:id|number|no\.?|code|#)\s*[:#-]?\s*([A-Z0-9][A-Z0-9\-_]{1,24})\b",
        r"\b(?:job|req(?:uisition)?)\s*#\s*([A-Z0-9][A-Z0-9\-_]{1,24})\b",
        r"[\(\[]\s*(?:id|req|job)?\s*#?\s*([A-Z]{0,5}\-?\d{3,10}[A-Z0-9\-_]*)\s*[\)\]]",
    )
    for source in sources:
        if not source:
            continue
        for pattern in patterns:
            for match in re.finditer(pattern, source, flags=re.IGNORECASE):
                candidate = match.group(1).strip().strip("-_.")
                if any(ch.isdigit() for ch in candidate) and len(candidate) >= 3:
                    return candidate.upper()
    return ""


def _clean_company_candidate(raw: str) -> str:
    cleaned = raw.strip().strip("\"'`.,:;!?()[]{}-–—")
    cleaned = re.split(r"[.!?]\s+", cleaned, maxsplit=1)[0]
    cleaned = re.split(
        r"\s+(?:for|as|on|regarding|about|in|via)\b",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    cleaned = re.sub(
        r"\s+(?:team|hiring team|recruiting team|careers|talent team)$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = cleaned.strip().strip("\"'`.,:;!?()[]{}-–—")
    return _normalize_space(cleaned)


def _extract_company_from_text(text: str) -> str:
    if not text:
        return ""
    patterns = (
        r"\b(?:at)\s+([A-Z][A-Za-z0-9&.'\-]*(?:\s+(?:of|and|&|[A-Z][A-Za-z0-9&.'\-]*)){0,3})",
        r"\b(?:with)\s+([A-Z][A-Za-z0-9&.'\-]*(?:\s+(?:of|and|&|[A-Z][A-Za-z0-9&.'\-]*)){0,3})",
        r"\b(?:applying to|application to|interest in)\s+([A-Z][A-Za-z0-9&.'\-]*(?:\s+(?:of|and|&|[A-Z][A-Za-z0-9&.'\-]*)){0,3})",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            candidate = _clean_company_candidate(match.group(1))
            if not candidate:
                continue
            lower = candidate.lower()
            if lower in _STOP_COMPANY_PHRASES or lower in _GENERIC_SENDER_NAMES:
                continue
            if len(candidate) <= 1 or len(candidate) > 60:
                continue
            return candidate
    return ""


def _clean_sender_display_name(display_name: str) -> str:
    if not display_name:
        return ""
    cleaned = re.sub(r"\s+via\s+.+$", "", display_name, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\b(?:talent acquisition|hiring team|people team|recruiting|recruitment|careers|notifications|no[- ]?reply|hr|jobs)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = _normalize_space(cleaned).strip("\"'`.,:;!?()[]{}-–—|/")
    if not cleaned or cleaned.lower() in _GENERIC_SENDER_NAMES:
        return ""
    return cleaned


def _extract_company_from_domain(domain: str) -> str:
    if not domain:
        return ""
    if _is_domain_in_list(domain, ATS_DOMAINS) or _is_domain_in_list(
        domain, GENERIC_EMAIL_DOMAINS
    ):
        return ""

    parts = [part for part in domain.split(".") if part]
    if len(parts) < 2:
        return ""

    if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net"} and len(parts[-1]) == 2:
        root = parts[-3]
    else:
        root = parts[-2]

    if not root or root in _GENERIC_SENDER_NAMES:
        return ""
    return root.replace("-", " ").replace("_", " ").title()


def extract_company_name(sender: str, subject: str, body: str) -> str:
    """Extract the company name from subject/body patterns or sender display name / domain."""
    normalized_subject = _normalize_space(subject)
    from_subject = _extract_company_from_text(normalized_subject)
    if from_subject:
        return from_subject

    body_excerpt = _normalize_space(body[:2000])
    from_body = _extract_company_from_text(body_excerpt)
    if from_body:
        return from_body

    display_name, domain = _extract_sender_domain(sender)
    from_display = _clean_sender_display_name(display_name)
    if from_display:
        return from_display

    from_domain = _extract_company_from_domain(domain)
    if from_domain:
        return from_domain

    return "Unknown Company"


def _clean_role_candidate(raw: str) -> str:
    cleaned = _normalize_space(raw)
    cleaned = re.split(
        r"\s+(?:at|with)\s+[A-Z]",
        cleaned,
        maxsplit=1,
    )[0]
    cleaned = re.sub(
        r"\s*[\(\[]\s*(?:req(?:uisition)?|job|id)?\s*[#: -]*[A-Z0-9\-_]*\d[A-Z0-9\-_]*\s*[\)\]]\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+(?:position|role)$", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip().strip("\"'`.,:;!?()[]{}-–—")
    cleaned = _normalize_space(cleaned)
    if not cleaned:
        return ""
    if cleaned.lower() in _STOP_ROLE_WORDS:
        return ""
    if len(cleaned) < 2 or len(cleaned) > 80:
        return ""
    return cleaned


def extract_role_title(subject: str, body: str) -> str:
    """Extract the job role title from subject/body, defaulting to 'Unknown Role'."""
    body_lines = re.sub(r"[ \t\f\v]+", " ", (body or "")[:2000]).strip()
    search_sources = [_normalize_space(subject), body_lines]
    patterns = (
        r"\bfor\s+the\s+([^\n\r,.!?]{2,80}?)\s+(?:position|role|opening|opportunity)\b",
        r"\b(?:application|applied)\s+(?:for|to)\s+(?:the\s+)?([^\n\r.!?]{2,80}?)(?:\s+(?:at|with)\s+|\s*[-–|•\n\r]|$)",
        r"\b(?:role|position|job title)\s*:\s*([^\n\r|•.!?;]{2,80})",
        r"\b(?:for|as)\s+(?:a|an|the)\s+([^\n\r,.!?]{2,80}?)\s+(?:position|role)\b",
    )

    for source in search_sources:
        if not source:
            continue
        for pattern in patterns:
            match = re.search(pattern, source, flags=re.IGNORECASE)
            if match:
                candidate = _clean_role_candidate(match.group(1))
                if candidate:
                    return candidate

    return "Unknown Role"


def make_snippet(body: str, max_length: int = 240) -> str:
    """Create a clean single-line text snippet from an email body."""
    normalized = _normalize_space(body)
    if len(normalized) <= max_length:
        return normalized
    return normalized[: max_length - 3].rstrip() + "..."


def parse_email(email_data: dict[str, Any]) -> dict[str, Any] | None:
    """Filter, classify, and extract job metadata from a fetched email dict.

    Returns None when the email is noise or unrelated to job applications.
    """
    sender = email_data.get("sender", "") or ""
    subject = email_data.get("subject", "") or ""
    body = email_data.get("body", "") or ""

    if is_noise(subject, body, sender=sender):
        return None

    if not is_job_relevant(sender, subject, body):
        return None

    status = classify_status(subject, body)
    company_name = extract_company_name(sender, subject, body)
    role_title = extract_role_title(subject, body)
    job_id = extract_job_id(subject, body)
    snippet = make_snippet(body)

    return {
        "classified_status": status,
        "company_name": company_name,
        "role_title": role_title,
        "job_id": job_id,
        "snippet": snippet,
    }
