"""Screen new research inputs and require operator approval for opaque bytes."""

import codecs
import hashlib
import json
import re
from pathlib import Path

from protocol_cli import DeliveryError

# These labels identify restricted fields. General research vocabulary such as
# "diagnosis", "subjects", "token counts" and pseudonymous study IDs is distinct.
LABELS = (
    "password", "passwd", "passphrase", "api key", "client secret", "access token",
    "refresh token", "auth token", "authorization", "private key", "seed phrase",
    "one time password", "mfa code", "otp code",
    "credit card number", "payment card number", "card number", "card security code",
    "cvv", "cvc", "social security number", "ssn", "social insurance number",
    "government id", "government identifier", "national id", "passport number",
    "driver license number", "medical record number", "patient name", "patient email",
    "patient address", "patient phone", "health insurance number",
)
FIELD_NAMES = tuple(label.replace(" ", "") for label in LABELS)
LABEL_SEPARATORS = str.maketrans("", "", "-_. \t")
LABEL_PATTERN = "|".join(r"[-_. \t]*".join(label.split()) for label in LABELS)
ASSIGNMENT = re.compile(
    rf"""(?<![\w-])(?:{LABEL_PATTERN})(?![\w-])['"]?[ \t]*[:=][ \t]*['"]?([^\s'"{{}},;]{{1,256}})""",
    re.IGNORECASE,
)
TABULAR = re.compile(
    rf'''(?m)(?:^|[,;\t]) *['"]?(?:{LABEL_PATTERN})['"]? *(?=[,;\t])'''
    rf'''|[,;\t] *['"]?(?:{LABEL_PATTERN})['"]? *(?=\r?$)''',
    re.IGNORECASE,
)
SPELLING = re.compile(r"[^a-z0-9]")
PLACEHOLDERS = {"", "[redacted]", "<redacted>", "redacted", "null", "none"}
RECOGNIZABLE = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----"
    r"|(?<![\w])(?:gh[pousr]_[A-Za-z0-9]{24,255}|github_pat_[A-Za-z0-9_]{24,255}|sk-[A-Za-z0-9_-]{20,255})"
    r"|(?<![\w])Bearer [A-Za-z0-9._~+/-]{16,255}"
    r"|https?://[^/\s:@]{1,128}:[^/\s@]{1,128}@",
    re.IGNORECASE,
)
TOKEN_PREFIXES = ("-----begin ", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "sk-", "bearer ", "http")
GOVERNMENT_ID = re.compile(r"(?<![\d-])[0-9]{3}-[0-9]{2}-[0-9]{4}(?![\d-])")
DIGIT_DASHES = tuple(f"{digit}-" for digit in range(10))
CARD = re.compile(r"[2-6][0-9]{3}(?:[0-9]{11,15}|(?:[- ][0-9]{4}){3}|[- ][0-9]{6}[- ][0-9]{5})")
OPAQUE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f\udc80-\udcff]")
CHUNK = 1024 * 1024
OVERLAP = 512


class RestrictedResearchData(ValueError, DeliveryError):
    """Reject without echoing any content, source name, value or digest."""


def restricted():
    return RestrictedResearchData("Restricted research data cannot be processed or saved. "
                                  "Use a separately reviewed, non-sensitive selection.")


def card_number(value):
    digits = [int(c) for c in value if c not in " -"]
    total = sum((n * 2 - 9 if n > 4 else n * 2) if i % 2 else n for i, n in enumerate(reversed(digits)))
    return total % 10 == 0


def check_text(text, before=None):
    """Look for recognizable restricted fields and values without retaining them."""
    before = len(text) if before is None else before
    # Most source chunks have no restricted labels. Cheap literal checks
    # keep the regular expressions off large measurements and structured data.
    folded = text.lower()
    if any(prefix in folded for prefix in TOKEN_PREFIXES):
        match = RECOGNIZABLE.search(text)
        if match and match.start() < before:
            raise restricted()
    if any(value in text for value in DIGIT_DASHES):
        match = GOVERNMENT_ID.search(text)
        if match and match.start() < before:
            raise restricted()
    if any(separator in text for separator in ":=,;\t"):
        labels = folded.translate(LABEL_SEPARATORS)
        if any(name in labels for name in FIELD_NAMES):
            match = TABULAR.search(text)
            if match and match.start() < before:
                raise restricted()
            for match in ASSIGNMENT.finditer(text):
                if match.start() >= before:
                    break
                if match.group(1).casefold().rstrip(".)") not in PLACEHOLDERS:
                    raise restricted()
    for match in CARD.finditer(text):
        start, end = match.span()
        if start >= before:
            break
        # Identifiers, exact decimals and embedded examples retain their boundaries.
        if (start and (text[start - 1].isalnum() or text[start - 1] in "_.")) or (
                end < len(text) and (text[end].isalnum() or text[end] in "_.")):
            continue
        if card_number(match.group()):
            raise restricted()


def check_research_input(value):
    """Validate parsed requests and documents before any new durable content."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            check_text(item)
        elif isinstance(item, dict):
            for key, child in item.items():
                if isinstance(key, str):
                    if (SPELLING.sub("", key.casefold()) in FIELD_NAMES and child is not None
                            and (not isinstance(child, str)
                                 or child.strip().casefold() not in PLACEHOLDERS)):
                        raise restricted()
                    check_text(key)
                pending.append(child)
        elif isinstance(item, (list, tuple)):
            pending.extend(item)


def check_source_name(filename):
    for part in Path(filename).parts:
        name = part.casefold()
        if (name == ".env" or name.startswith(".env.")
                or name in {".netrc", ".pgpass", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
                or name.endswith((".key", ".p12", ".pfx", ".kdbx", ".dcm", ".dicom"))):
            raise restricted()
    check_text(str(filename))


def require_opaque_approval(bridge, binding, digest, *, verified_source=None):
    approved = bridge.projects[binding["project"]].get("approved_opaque_sha256", [])
    if not isinstance(approved, list) or (digest not in approved
                                         and (verified_source is None or verified_source not in approved)):
        raise RestrictedResearchData("The local project owner must review and approve the exact opaque "
                                     "research bytes in approved_opaque_sha256 before they can be used.")


class PayloadScreen:
    """Check text across buffer boundaries. Flag bytes without a readable text representation."""

    def __init__(self):
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="surrogateescape")
        self.tail = ""
        self.opaque = False
        self.prefix = bytearray()

    def feed(self, chunk, *, final=False):
        if len(self.prefix) < 132:
            self.prefix.extend(chunk[:132 - len(self.prefix)])
            if self.prefix[128:] == b"DICM":
                raise restricted()
            if self.prefix.startswith(b"%PDF-"):
                self.opaque = True
        text = self.decoder.decode(chunk, final=final)
        self.opaque = self.opaque or bool(OPAQUE.search(text))
        window = self.tail + text
        before = len(window) if final else max(0, len(window) - OVERLAP)
        check_text(window, before)
        self.tail = window[before:]


def check_research_bytes(bridge, binding, payload, *, verified_source=None):
    """Check retained bytes. An internally verified extent may use its whole-source approval."""
    screen = PayloadScreen()
    screen.feed(payload, final=True)
    if screen.opaque:
        require_opaque_approval(bridge, binding, hashlib.sha256(payload).hexdigest(),
                                verified_source=verified_source)
    elif payload.lstrip().startswith((b"{", b"[")):
        try:
            document = json.loads(payload)
        except (ValueError, RecursionError):
            return  # The text checks ran. Excerpts do not have to be complete JSON.
        check_research_input(document)


def stage_research_bytes(bridge, binding, reader, writer, size, *, opaque=False):
    """Approve a whole source before staging. Copy the same exact bytes from the same open file."""

    def chunks():
        remaining = size
        while remaining:
            chunk = reader.read(min(CHUNK, remaining))
            if not chunk:
                raise ValueError("The source changed while it was being checked.")
            remaining -= len(chunk)
            yield chunk
        if reader.read(1):
            raise ValueError("The source changed while it was being checked.")

    screen = None if opaque else PayloadScreen()
    digest = hashlib.sha256()
    verified_chunks = []
    for chunk in chunks():
        digest.update(chunk)
        verified_chunks.append(hashlib.sha256(chunk).digest())
        if screen is not None:
            screen.feed(chunk)
    approved_digest = digest.hexdigest()
    if screen is not None:
        screen.feed(b"", final=True)
    if screen is None or screen.opaque:
        require_opaque_approval(bridge, binding, approved_digest)
    reader.seek(0)
    # A changed chunk must never reach the staging file, even if capture is
    # interrupted before the caller can clean up its temporary directory.
    for index, chunk in enumerate(chunks()):
        if index >= len(verified_chunks) or hashlib.sha256(chunk).digest() != verified_chunks[index]:
            raise ValueError("The source changed while it was being checked.")
        writer.write(chunk)
    return approved_digest
