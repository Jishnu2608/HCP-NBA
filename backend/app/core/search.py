"""Free-text search in list filters (admin audit ADM-15).

The text a person types is matched literally: `%`, `_` and the escape character itself lose
their SQL LIKE meaning, so "%" finds names containing a percent sign, not every row.
"""

ESCAPE = "\\"


def contains_pattern(text: str) -> str:
    """A LIKE pattern matching `text` anywhere, literally; use with `escape=ESCAPE`."""
    literal = text.replace(ESCAPE, ESCAPE * 2).replace("%", ESCAPE + "%").replace("_", ESCAPE + "_")
    return f"%{literal}%"
