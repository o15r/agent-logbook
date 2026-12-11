"""Replace secrets in transcript text before it is stored.

Best effort: catches well-known key formats and `password = ...` style assignments.
It cannot catch every secret, so transcripts must still be treated as sensitive.
"""
import re

MASK = "[redacted]"

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),                 # Anthropic
    re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}"),   # OpenAI and similar
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),   # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"),                  # GitLab
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),             # Slack
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),                # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),                   # Google API key
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(r"(?i)\b(?:bearer)\s+[A-Za-z0-9._\-]{24,}"),
]
# key = value / key: value for secret-like keys: keep the key, mask the value
_ASSIGN = re.compile(
    r"(?i)\b((?:api[_-]?key|secret|password|passwd|pwd|token|access[_-]?key|private[_-]?key|client[_-]?secret)"
    r"[\"']?\s*[:=]\s*[\"']?)([^\s\"',;]{8,})"
)
# URLs with credentials: scheme://user:password@host
_URL_CRED = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)([^\s@/]{3,})(@)", re.I)


def redact_text(text: str) -> str:
    if not text:
        return text
    for p in _PATTERNS:
        text = p.sub(MASK, text)
    text = _ASSIGN.sub(lambda m: m.group(1) + MASK, text)
    text = _URL_CRED.sub(lambda m: m.group(1) + MASK + m.group(3), text)
    return text


def redact_obj(obj):
    """Redact every string inside a JSON-like structure."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj
