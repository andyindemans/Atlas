#!/usr/bin/env python3
"""
Paperless-NGX post-consume hook.

Pulls the OCR'd text of a freshly-consumed document, asks a local Ollama model
to extract structured metadata, then writes it back via the Paperless REST API.

Extracted fields:
    title           -> document title           (native field)
    correspondent   -> correspondent            (native, created on demand)
    created_date    -> created                  (native, dd/mm/yyyy -> ISO)
    document_type   -> document type            (native, created on demand)
    total_amount    -> "Total amount"           (custom field, monetary)
    deadline        -> "Deadline"               (custom field, date, nullable)

The model is asked for dates in dd/mm/yyyy, as those are what a European
invoice actually prints. The Paperless API only accepts ISO-8601 dates, so
every date is normalised to YYYY-MM-DD before it is written back.

Uses only the Python standard library so it runs inside the stock
paperless-ngx container with no extra packages.

Must be executable (chmod +x) - Paperless execs it directly, without a shell.

Env vars required:
    PAPERLESS_TOKEN     - API token (Paperless UI -> My Profile -> API Token)
    DOCUMENT_ID         - injected automatically by Paperless

Env vars optional:
    PAPERLESS_API_URL   - default http://localhost:8000 (no /paperless prefix).
                          Deliberately NOT named PAPERLESS_URL: that variable
                          belongs to Paperless itself and holds the PUBLIC base
                          URL, so reusing it sends the API token to the internet.
    PAPERLESS_API_VER   - pin the REST API version, e.g. 9. Default: unpinned
    OLLAMA_URL          - default http://ollama:11434
    OLLAMA_MODEL        - default qwen3.5:4b (must be in OLLAMA_PRELOAD_MODELS)
    LLM_MAX_CHARS       - default 6000, OCR characters sent to the model
    LLM_TAIL_CHARS      - default 2000, of which taken from the end of the text
    LLM_NUM_CTX         - default 8192
    LLM_NUM_THREAD      - default 4
    LLM_TIMEOUT         - default 600, seconds to wait for the model
    LLM_CURRENCY        - default EUR, assumed when the document shows no code
    LLM_AMOUNT_FIELD    - default "Total amount"
    LLM_DEADLINE_FIELD  - default "Deadline"
    LLM_OVERWRITE       - 1 to overwrite values Paperless already set
    LLM_DRY_RUN         - 1 to print the JSON and the patch without writing.
                          Creates nothing: missing correspondents, document
                          types and custom fields are only reported.

Manual run against an existing document, without touching it:
    LLM_DRY_RUN=1 PAPERLESS_TOKEN=... ./enrich.py 123
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from datetime import datetime
from decimal import Decimal
from decimal import InvalidOperation
from decimal import ROUND_HALF_UP

PAPERLESS_API_URL = os.environ.get(
    "PAPERLESS_API_URL",
    "http://localhost:8000",
).rstrip("/")
PAPERLESS_API_VER = os.environ.get("PAPERLESS_API_VER", "").strip()
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen3.5:4b")
MAX_CHARS = int(os.environ.get("LLM_MAX_CHARS", "6000"))
TAIL_CHARS = int(os.environ.get("LLM_TAIL_CHARS", "2000"))
NUM_CTX = int(os.environ.get("LLM_NUM_CTX", "8192"))
NUM_THREAD = int(os.environ.get("LLM_NUM_THREAD", "4"))
TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "600"))
DEFAULT_CURRENCY = os.environ.get("LLM_CURRENCY", "EUR").strip().upper() or "EUR"
AMOUNT_FIELD = os.environ.get("LLM_AMOUNT_FIELD", "Total amount")
DEADLINE_FIELD = os.environ.get("LLM_DEADLINE_FIELD", "Deadline")
OVERWRITE = os.environ.get("LLM_OVERWRITE") == "1"
DRY_RUN = os.environ.get("LLM_DRY_RUN") == "1"
TOKEN = os.environ.get("PAPERLESS_TOKEN", "")

DOCUMENT_TYPES = [
    "Invoice",
    "Receipt",
    "Contract",
    "Letter",
    "Statement",
    "Payslip",
    "Tax Document",
    "Insurance",
    "Medical",
    "Other",
]

# Constrains the model's output at the sampler level, so it is structurally
# incapable of emitting invalid JSON. This is the single biggest reliability
# win available on a small model.
#
# Two things to know about this schema:
#   * Ollama compiles it into a grammar and does NOT show it to the model, so
#     "description" keys would be dead weight - all guidance lives in PROMPT.
#   * Every key is listed in "required" and the nullable ones accept null.
#     An optional key lets the grammar close the object early, so demanding
#     the key and allowing null is what actually guarantees a full object.
#   * Amounts are strings, not numbers: OCR prints "1.234,56" and a JSON
#     number grammar would happily turn that into 1.234. Parsing is done here.
SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "correspondent": {"type": "string"},
        "created_date": {"type": "string"},
        "document_type": {"type": "string", "enum": DOCUMENT_TYPES},
        "total_amount": {"type": ["string", "null"]},
        "currency": {"type": ["string", "null"]},
        "deadline": {"type": ["string", "null"]},
    },
    "required": [
        "title",
        "correspondent",
        "created_date",
        "document_type",
        "total_amount",
        "currency",
        "deadline",
    ],
}

PROMPT = """You are a document metadata extractor. You are given the raw OCR \
text of a single scanned document. The OCR may contain errors and stray \
characters; ignore them.

Return exactly these fields:

- "title": a specific, descriptive summary identifying the main subject or purpose \
(max 10 words). Must include distinguishing details present in the text, such as \
the billing period (e.g., "March 2024"), main service/product (e.g., "Fiber Internet & Mobile"), \
or subject matter (e.g., "Annual Health Insurance Renewal"). Do not use generic \
titles like "[Vendor] Invoice" or "Receipt". No file extension.
- "correspondent": the organisation or person who SENT or ISSUED the document. \
It is never the recipient. Use the plain trading name only, with no legal \
suffixes such as Ltd, GmbH, Inc, N.V. or B.V.
- "created_date": the date printed on the document (invoice date, statement \
date, letter date), NOT today's date. Format dd/mm/yyyy.
- "document_type": one of {types}.
- "total_amount": the final gross amount payable, including VAT - the "Total", \
"Total incl. VAT", "Amount due" or "Te betalen" line. Not a subtotal, not the \
VAT amount, not a single line item. Copy the digits exactly as printed, \
keeping the document's own separators, e.g. "1.234,56". Null if the document \
states no amount.
- "currency": the ISO 4217 code of that amount, e.g. EUR, USD, GBP. Assume \
{currency} when the document shows an amount but no currency at all.
- "deadline": the date the amount must be PAID BY - the due date, "payable \
before", "vervaldatum", "Zahlungsziel" date. Format dd/mm/yyyy. Null if the \
document sets no payment deadline, which is normal for anything that is not \
an invoice. If the document only gives a term such as "30 days", add that \
many days to "created_date".

Rules:
- If a value genuinely is not present in the text, use null. Do not guess.
- Never invent a deadline for a receipt or a document that is already paid.
- Reply with JSON only.

--- BEGIN DOCUMENT ---
{content}
--- END DOCUMENT ---
"""

DATE_FORMATS = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d/%m/%y",
)

CURRENCY_SYMBOLS = {
    "€": "EUR",
    "$": "USD",
    "£": "GBP",
    "¥": "JPY",
    "₽": "RUB",
    "₹": "INR",
    "zł": "PLN",
    "kr": "SEK",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "usd": "USD",
    "gbp": "GBP",
}

# Paperless validates monetary values against ^[A-Z]{3}-?\d+(\.\d{1,2})$ with
# DecimalValidator(max_digits=12, decimal_places=2) - so at most 10 integer
# digits, and the fractional part is mandatory.
MAX_MONETARY = Decimal("10000000000")

_NUMBER_RE = re.compile(r"-?\d[\d\s.,  ']*\d|-?\d")
_ISO_CODE_RE = re.compile(r"\b([A-Z]{3})\b")


def log(msg):
    print(f"[llm_enrich] {msg}", file=sys.stderr, flush=True)


def request_json(url, method="GET", payload=None, headers=None, timeout=60):
    """GET/POST/PATCH JSON, logging the response body on HTTP errors.

    urllib raises HTTPError before the caller ever sees the body, which is
    exactly where Paperless puts its validation messages.
    """
    body = json.dumps(payload).encode() if payload is not None else None
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            content_type = resp.headers.get("Content-Type", "?")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:800]
        log(f"HTTP {exc.code} on {method} {url}: {detail}")
        raise
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Almost always a misaimed base URL: a 200 with an HTML body means
        # something other than the API answered.
        snippet = raw[:200].decode("utf-8", "replace")
        raise RuntimeError(
            f"{method} {url} answered {content_type}, not JSON: {snippet!r}",
        ) from None


def paperless(path, method="GET", payload=None):
    """Call the Paperless API.

    PAPERLESS_API_URL must NOT carry the PAPERLESS_FORCE_SCRIPT_NAME prefix:
    the prefix only affects URLs Paperless *generates*, the urlconf itself
    still resolves /api/... at the root.
    """
    accept = "application/json"
    if PAPERLESS_API_VER:
        accept += f"; version={PAPERLESS_API_VER}"
    return request_json(
        f"{PAPERLESS_API_URL}{path}",
        method,
        payload,
        {"Authorization": f"Token {TOKEN}", "Accept": accept},
        timeout=60,
    )


def paperless_all(endpoint):
    """Fetch every object from a list endpoint.

    Pages are walked with an explicit page= parameter rather than by following
    the "next" link: Paperless builds that link with reverse(), so under
    PAPERLESS_FORCE_SCRIPT_NAME it points at /paperless/api/... which does not
    resolve when talking to the container directly.
    """
    results = []
    page = 1
    while True:
        data = paperless(f"/api/{endpoint}/?page={page}&page_size=250")
        results.extend(data.get("results") or [])
        if not data.get("next"):
            return results
        page += 1


def get_or_create(endpoint, name):
    """Look up a correspondent/document_type by name, creating it if absent."""
    name = (name or "").strip()[:128]
    if not name:
        return None
    query = urllib.parse.quote(name)
    found = paperless(f"/api/{endpoint}/?name__iexact={query}")
    if found.get("results"):
        return found["results"][0]["id"]
    if DRY_RUN:
        log(f"would create {endpoint}: {name}")
        return f"<new {endpoint}: {name}>"
    log(f"creating new {endpoint}: {name}")
    try:
        return paperless(f"/api/{endpoint}/", "POST", {"name": name})["id"]
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        # Lost a race with a concurrently consumed document, or the name
        # collides case-insensitively. Either way it exists now.
        found = paperless(f"/api/{endpoint}/?name__iexact={query}")
        if found.get("results"):
            return found["results"][0]["id"]
        return None


def get_or_create_custom_field(name, data_type):
    """Return (id, data_type) of a custom field, creating it if absent.

    A field's data_type is immutable in Paperless, so an existing field wins
    and the value is formatted to match whatever type it already has.
    """
    for field in paperless_all("custom_fields"):
        if (field.get("name") or "").strip().casefold() == name.casefold():
            return field["id"], field.get("data_type")
    if DRY_RUN:
        log(f"would create custom field: {name} ({data_type})")
        return f"<new custom field: {name}>", data_type
    log(f"creating new custom field: {name} ({data_type})")
    created = paperless(
        "/api/custom_fields/",
        "POST",
        {"name": name[:128], "data_type": data_type},
    )
    return created["id"], created.get("data_type", data_type)


def clip(text):
    """Keep the head and the tail of the OCR text.

    Truncating only from the front is actively harmful here: totals and due
    dates live at the bottom of an invoice, which is precisely what a plain
    text[:n] throws away.
    """
    if len(text) <= MAX_CHARS:
        return text
    tail = max(0, min(TAIL_CHARS, MAX_CHARS // 2))
    head = MAX_CHARS - tail
    if not tail:
        return text[:head]
    return f"{text[:head]}\n[... snip ...]\n{text[-tail:]}"


def parse_date(raw):
    """Normalise a model-supplied date to ISO-8601, or None."""
    text = str(raw or "").strip()
    if not text or text.casefold() in {"null", "none", "n/a", "unknown", "-"}:
        return None
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt).date()
        except ValueError:
            continue
        if 1900 <= parsed.year <= date.today().year + 5:
            return parsed.isoformat()
        return None
    log(f"unparseable date {text!r}, expected dd/mm/yyyy")
    return None


def parse_amount(raw):
    """Turn an OCR'd amount into a Decimal, or None.

    Handles both "1.234,56" and "1,234.56" by treating the last separator as
    decimal only when 1-2 digits follow it; otherwise every separator is a
    thousands separator ("1.234" is twelve hundred, not one point two).
    """
    if raw is None:
        return None
    text = str(raw).replace("−", "-")
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    num = re.sub(r"[\s  ']", "", match.group(0))
    negative = num.startswith("-")
    num = num.lstrip("-")
    cut = max(num.rfind("."), num.rfind(","))
    fraction = num[cut + 1 :] if cut != -1 else ""
    if cut != -1 and len(fraction) in (1, 2) and fraction.isdigit():
        integer = re.sub(r"[.,]", "", num[:cut])
    else:
        integer, fraction = re.sub(r"[.,]", "", num), ""
    if not integer.isdigit():
        return None
    try:
        value = Decimal(f"{integer}.{fraction or '0'}")
    except InvalidOperation:
        return None
    value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if value >= MAX_MONETARY:
        log(f"amount {raw!r} out of range for a monetary field, ignoring")
        return None
    return -value if negative else value


def parse_currency(raw):
    """Best-effort ISO 4217 code, falling back to LLM_CURRENCY."""
    text = str(raw or "").strip()
    if not text:
        return DEFAULT_CURRENCY
    iso = _ISO_CODE_RE.search(text.upper())
    if iso:
        return iso.group(1)
    for token, code in CURRENCY_SYMBOLS.items():
        if token in text.casefold():
            return code
    return DEFAULT_CURRENCY


def format_monetary(amount, currency, data_type):
    """Render an amount for whatever type the custom field actually has."""
    if data_type == "monetary":
        sign = "-" if amount < 0 else ""
        return f"{currency}{sign}{abs(amount):.2f}"
    if data_type == "float":
        return float(amount)
    if data_type == "integer":
        return int(amount)
    return f"{amount:.2f}"


def extract(content):
    payload = {
        "model": MODEL,
        "prompt": PROMPT.format(
            content=content,
            types=", ".join(DOCUMENT_TYPES),
            currency=DEFAULT_CURRENCY,
        ),
        "stream": False,
        "format": SCHEMA,
        # Qwen3 is a hybrid reasoning model and will emit <think> blocks by
        # default. On a CPU that is pure wasted latency for an extraction task.
        "think": False,
        "options": {
            "num_thread": NUM_THREAD,
            # Must comfortably exceed the prompt: Ollama silently drops the
            # overflow, and the instructions sit at the top of the prompt.
            "num_ctx": NUM_CTX,
            "num_predict": 512,
            "temperature": 0,
        },
    }
    try:
        result = request_json(
            f"{OLLAMA_URL}/api/generate", "POST", payload, timeout=TIMEOUT
        )
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        # Models without a reasoning mode reject "think" outright.
        log("retrying without the 'think' option")
        payload.pop("think")
        result = request_json(
            f"{OLLAMA_URL}/api/generate", "POST", payload, timeout=TIMEOUT
        )
    if result.get("error"):
        raise RuntimeError(f"ollama: {result['error']}")
    response = (result.get("response") or "").strip()
    if not response:
        raise RuntimeError("ollama returned an empty response")
    return json.loads(response)


def build_patch(doc, meta):
    """Turn the model's JSON into a Paperless PATCH body."""
    patch = {}

    title = (meta.get("title") or "").strip()
    if title:
        patch["title"] = title[:127]

    created = parse_date(meta.get("created_date"))
    if created:
        # "created" is the current field and is date-only since API v9.
        # "created_date" is deprecated and, once it is dropped, DRF will
        # ignore it silently rather than erroring - so never lead with it.
        patch["created" if "created" in doc else "created_date"] = created

    for key, endpoint in (
        ("correspondent", "correspondents"),
        ("document_type", "document_types"),
    ):
        if doc.get(key) and not OVERWRITE:
            log(f"{key} already set to {doc[key]}, keeping it")
            continue
        obj_id = get_or_create(endpoint, meta.get(key))
        if obj_id:
            patch[key] = obj_id

    custom = build_custom_fields(doc, meta)
    if custom is not None:
        patch["custom_fields"] = custom

    return patch


def build_custom_fields(doc, meta):
    """Merge the amount and the deadline into the document's custom fields.

    "custom_fields" is a writable nested list: whatever is sent replaces the
    whole set, so any field already on the document has to be sent back too
    or it gets deleted.
    """
    existing = {
        entry["field"]: entry.get("value")
        for entry in (doc.get("custom_fields") or [])
        if isinstance(entry, dict) and "field" in entry
    }
    updates = {}

    amount = parse_amount(meta.get("total_amount"))
    if amount is not None:
        field_id, data_type = get_or_create_custom_field(AMOUNT_FIELD, "monetary")
        currency = parse_currency(meta.get("currency"))
        if currency != DEFAULT_CURRENCY:
            log(f"document is in {currency}, not {DEFAULT_CURRENCY}")
        updates[field_id] = format_monetary(amount, currency, data_type)

    deadline = parse_date(meta.get("deadline"))
    if deadline:
        field_id, data_type = get_or_create_custom_field(DEADLINE_FIELD, "date")
        if data_type == "date":
            updates[field_id] = deadline
        else:
            updates[field_id] = datetime.strptime(deadline, "%Y-%m-%d").strftime(
                "%d/%m/%Y",
            )

    applied = {}
    for field_id, value in updates.items():
        current = existing.get(field_id)
        if current not in (None, "") and not OVERWRITE:
            log(f"custom field {field_id} already set to {current!r}, keeping it")
            continue
        applied[field_id] = value

    if not applied:
        return None

    merged = dict(existing)
    merged.update(applied)
    return [{"field": fid, "value": value} for fid, value in merged.items()]


def main():
    doc_id = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DOCUMENT_ID")
    if not doc_id:
        log("DOCUMENT_ID not set, nothing to do")
        return
    if not TOKEN:
        log("PAPERLESS_TOKEN is not set, cannot reach the API")
        return

    doc = paperless(f"/api/documents/{doc_id}/")
    content = (doc.get("content") or "").strip()
    if len(content) < 40:
        log(f"doc {doc_id} has little or no OCR text, skipping")
        return

    clipped = clip(content)
    log(f"doc {doc_id}: sending {len(clipped)}/{len(content)} chars to {MODEL}")

    meta = extract(clipped)
    log(f"extracted: {json.dumps(meta, ensure_ascii=False)}")

    patch = build_patch(doc, meta)
    if not patch:
        log("nothing to update")
        return

    if DRY_RUN:
        log(f"dry run, would patch: {json.dumps(patch, ensure_ascii=False)}")
        return

    paperless(f"/api/documents/{doc_id}/", "PATCH", patch)
    log(f"doc {doc_id} updated: {json.dumps(patch, ensure_ascii=False)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        # Never fail the consume task just because enrichment broke: Paperless
        # marks the document as failed if this script exits non-zero.
        log(f"ERROR: {type(exc).__name__}: {exc}")
    sys.exit(0)
