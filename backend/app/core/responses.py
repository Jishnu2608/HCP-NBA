"""JSON responses whose timestamps say they are UTC.

Instants are stored as naive UTC (`tables.utcnow`, Master_Build rule 65), and Python writes a
naive datetime without an offset ("2026-10-30T09:15:00"). A client cannot tell that from local
time, so every response states the zone: a timestamp string gains "Z". Calendar days
("2026-10-30") are not instants and stay as they are; a value that already carries an offset is
left alone.
"""

import re
from typing import Any

from fastapi.responses import JSONResponse

# A JSON string that is exactly a naive ISO timestamp (seconds, optional fraction). The opening
# quote must not be escaped, so a timestamp quoted inside a text value is never touched.
_NAIVE_TIMESTAMP = re.compile(rb'(?<!\\)"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?)"')


def mark_utc(body: bytes) -> bytes:
    return _NAIVE_TIMESTAMP.sub(rb'"\1Z"', body)


class UtcJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return mark_utc(super().render(content))
