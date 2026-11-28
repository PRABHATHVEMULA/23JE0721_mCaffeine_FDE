"""Structured stdout logging with UTC timestamps."""

from __future__ import annotations

import logging
import sys
import time


class UtcFormatter(logging.Formatter):
    """Formats log timestamps consistently in UTC ISO-8601."""

    converter = time.gmtime

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        ct = self.converter(record.created)
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", ct)


def configure_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        UtcFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    # Reduce noisy third-party loggers while keeping uvicorn errors visible
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("pdfminer").setLevel(logging.WARNING)

    return logging.getLogger("pep_po_app")


logger = configure_logging()
