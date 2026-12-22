import json
from unittest.mock import Mock


def mock_response(json, status_code=200):
    """Create a mock HTTP response with the given JSON data and status code."""
    response = Mock()
    response.json.return_value = json
    response.text = str(json)
    response.status_code = status_code
    return response


# Endpoint fragment -> (response wrapper key, document id, sequence number).
# Ordered by specificity: "vat_moss_invoices" and "invoice_receipts" must
# match before the plain "invoices"/"receipts" fragments they contain.
_DOC_TYPES = [
    ("vat_moss_credit_notes", "vat_moss_credit_note", 87654321, "MYSEQ/456"),
    ("vat_moss_invoices", "vat_moss_invoice", 12345678, "MYSEQ/123"),
    ("invoice_receipts", "invoice_receipt", 12345678, "MYSEQ/123"),
    ("debit_notes", "debit_note", 87654321, "MYSEQ/456"),
    ("transports", "transport", 12345678, "MYSEQ/123"),
    ("shippings", "shipping", 12345678, "MYSEQ/123"),
    ("devolutions", "devolution", 12345678, "MYSEQ/123"),
    ("receipts", "receipt", 23456789, "MYSEQ/7"),
    ("invoices", "invoice", 12345678, "MYSEQ/123"),
]


PDF_URL = "https://invoicexpress-documents-pdfs.s3.eu-west-1.amazonaws.com/documents/receipt.pdf?X-Amz-Signature=fixture"

# Receipt registrations mint sequential remote ids; responses keyed by
# Idempotency-Key for replay, emulating the service's documented behavior.
_RECEIPT_SEQ = [0]
_RECEIPT_KEYS = {}

# Finalized documents per (wrapper key, remote id), emulating the service:
# change-state on an already final document is rejected with a 422.
_FINALIZED_DOCS = {}

# Documents created through the API, carrying what the service would know
# about them: sequence number, total, client and lifecycle status. Detail
# reads and list searches answer from here.
_DOCUMENTS = {}


def _store_document(key, remote_id, seq, payload, status="draft"):
    items = payload.get("items") or []
    total = 0.0
    for item in items:
        price = float(item.get("unit_price") or 0.0) * float(
            item.get("quantity") or 0.0
        )
        price *= 1 - float(item.get("discount") or 0.0) / 100
        tax = item.get("tax") or {}
        price *= 1 + float(tax.get("value") or 0.0) / 100
        total += price
    _DOCUMENTS[(key, remote_id)] = {
        "id": remote_id,
        "inverted_sequence_number": seq,
        "status": status,
        "total": round(total, 2),
        "client": payload.get("client") or {},
        "permalink": "https://web.invoicexpress.com/documents/token",
    }


def mock_request_side_effect(method, url, **kwargs):
    """
    Mock side effect for InvoiceXpress API requests.
    Returns appropriate mock responses for different endpoints.
    """
    if "api/pdf/" in url and method == "GET":
        return mock_response({"output": {"pdfUrl": PDF_URL}}, status_code=200)
    if "api/v3/accounts" in url and method == "GET":
        return mock_response(
            {"account": {"id": 89310, "fiscal_id": "516094564", "state": "active"}},
            status_code=200,
        )
    if "taxes.json" in url:
        return mock_response(
            {"taxes": [{"id": 1, "name": "IVA23", "rate": 23}]},
            status_code=200,
        )
    if "clients/find-by-code" in url or "clients.json" in url and method == "POST":
        return mock_response(
            {"client": {"id": 999, "fiscal_id": "500000000", "name": "Customer A"}},
            status_code=200,
        )
    if "partial_payments.json" in url and method == "POST":
        # Receipts mint sequential remote ids like the real service, so a
        # duplicated registration is observable. An Idempotency-Key seen
        # before replays the original registration, as documented.
        key = (kwargs.get("headers") or {}).get("Idempotency-Key")
        if key and key in _RECEIPT_KEYS:
            return mock_response(_RECEIPT_KEYS[key], status_code=201)
        _RECEIPT_SEQ[0] += 1
        doc_id = int(url.split("documents/")[1].split("/")[0])
        receipt_id = 20000000 + _RECEIPT_SEQ[0]
        seq = f"MYSEQ/{doc_id % 1000}"
        payload = {
            "receipt": {
                "id": receipt_id,
                "inverted_sequence_number": seq,
                "permalink": "https://web.invoicexpress.com/documents/receipt-token",
            }
        }
        sent = json.loads(kwargs.get("data") or "{}")
        amount = float((sent.get("partial_payment") or {}).get("amount") or 0.0)
        _DOCUMENTS[("receipt", receipt_id)] = {
            "id": receipt_id,
            "inverted_sequence_number": seq,
            "status": "final",
            "total": amount,
            "permalink": "https://web.invoicexpress.com/documents/receipt-token",
        }
        _FINALIZED_DOCS[("receipt", receipt_id)] = True
        if key:
            _RECEIPT_KEYS[key] = payload
        return mock_response(payload, status_code=201)
    if method == "POST" or (method == "PUT" and "change-state.json" in url):
        return _document_response(method, url, kwargs)
    if method == "GET" and ".json" in url and "change-state" not in url:
        document = _document_get(url)
        if document is not None:
            return document
        listing = _document_list(url)
        if listing is not None:
            return listing
    return mock_response({}, status_code=200)


def _document_get(url):
    """GET reads of documents answer what the service would know: the
    stored creation data plus the lifecycle state the mock has seen."""
    for fragment, key, _doc_id, _seq in _DOC_TYPES:
        if f"{fragment}/" in url:
            remote_id = int(url.split(f"{fragment}/")[1].split(".json")[0])
            # Unknown ids answer 404, like the service: the recovery of a
            # mistyped or nonexistent reference depends on it.
            if (key, remote_id) not in _DOCUMENTS:
                return mock_response({"error": "Not Found"}, status_code=404)
            values = dict(_DOCUMENTS[(key, remote_id)])
            values["status"] = (
                "final"
                if (key, remote_id) in _FINALIZED_DOCS
                else values.get("status", "draft")
            )
            return mock_response({key: values}, status_code=200)
    return None


def _document_list(url):
    """List endpoints return every document the mock created in their
    family; callers filter, like the recovery search does."""
    for fragment, key, _doc_id, _seq in _DOC_TYPES:
        if f"{fragment}.json" in url:
            documents = [
                values
                for (doc_key, _id), values in _DOCUMENTS.items()
                if doc_key == key
            ]
            return mock_response({f"{key}s": documents}, status_code=200)
    return None


def _document_response(method, url, kwargs):
    """Document creation and change-state responses share the same shape:
    the wrapper key and sequence number of the document type in the URL.
    Created documents derive their id from the request's proprietary_uid,
    so two documents never share a remote id. Change-state finalization
    is rejected once the document is already final, like the service."""
    for fragment, key, doc_id, seq in _DOC_TYPES:
        if fragment in url:
            if method == "POST":
                payload = json.loads(kwargs.get("data") or "{}")
                uid = payload.get("proprietary_uid", "")
                if uid.startswith("ODOO-") and uid[5:].isdigit():
                    doc_id = 10000000 + int(uid[5:])
                content = (
                    payload.get(key) if isinstance(payload.get(key), dict) else payload
                )
                _store_document(key, doc_id, seq, content)
            elif "change-state.json" in url:
                doc_id = int(url.split(f"{fragment}/")[1].split("/")[0])
                change = json.loads(kwargs.get("data") or "{}")
                state = next(iter(change.values()), {}).get("state") if change else None
                if state == "finalized":
                    if (key, doc_id) in _FINALIZED_DOCS:
                        return mock_response(
                            {
                                "errors": [
                                    (
                                        "Change event error - cannot change a"
                                        " Invoice in status 'sent' to 'finalized'"
                                    )
                                ]
                            },
                            status_code=422,
                        )
                    _FINALIZED_DOCS[(key, doc_id)] = True
                    if (key, doc_id) in _DOCUMENTS:
                        _DOCUMENTS[(key, doc_id)]["status"] = "final"
            values = {"id": doc_id, "inverted_sequence_number": seq}
            if key == "receipt" and method == "PUT":
                values["status"] = "canceled"
            status = 201 if key == "receipt" and method == "POST" else 200
            return mock_response({key: values}, status_code=status)
    if method == "PUT":
        return mock_response(
            {
                "invoice_receipt": {
                    "id": 12345678,
                    "inverted_sequence_number": "MYSEQ/123",
                }
            },
            status_code=200,
        )
    return mock_response({}, status_code=200)
