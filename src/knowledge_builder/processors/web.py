"""Web Processor: fetch public HTTP(S) pages safely and extract plain text."""

import hashlib
import re
from typing import Dict, Any

from knowledge_builder.processors import web_freeze


def process_web(url: str) -> Dict[str, Any]:
    """Fetch a public http(s) URL via web_freeze with size, redirect, and SSRF guards."""
    try:
        raw_html = web_freeze.fetch_html(url)
    except web_freeze.FreezeError as exc:
        raise ValueError(str(exc)) from exc

    sha256 = hashlib.sha256(raw_html.encode("utf-8")).hexdigest()
    cleaned = re.sub(r"\s+", " ", web_freeze.page_text(raw_html)).strip()

    return {
        "modality": "web",
        "sha256": sha256,
        "uri": url,
        "cleaned_text": cleaned[:5000],  # preview
        "length": len(cleaned),
    }
