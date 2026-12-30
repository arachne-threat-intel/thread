"""Handling for report text which a user pasted in, for pages Thread can't fetch.

Pasted text is kept exactly as plain text: nothing here reads it as HTML. Each place which shows it escapes it.
"""

import unicodedata

# About 15,000 words, which is more than the sentence limit in the default config allows to be analysed. It also keeps
# a submission under aiohttp's 1 MB request limit, even when every character needs several bytes
MAX_PASTED_TEXT_LENGTH = 100_000

# Shown on a report so readers know Thread did not fetch its text
PASTED_TEXT_NOTE = "The text of this report was pasted in by a user. It was not fetched from the source address."

# Removed from pasted text: control characters (PostgreSQL can't store NUL) and lone surrogates (can't be encoded)
_UNWANTED_CATEGORIES = {"Cc", "Cs"}


def clean_pasted_text(text):
    """Returns the text with consistent line-breaks and without characters which can't be stored or shown."""
    text = "\n".join(text.splitlines())
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in _UNWANTED_CATEGORIES).strip()


def pasted_text_error(text):
    """Returns why the (cleaned) pasted text can't be accepted, or None if it can."""
    if len(text) > MAX_PASTED_TEXT_LENGTH:
        return (
            f"The report text is too long: it has {len(text):,} characters and the limit is "
            f"{MAX_PASTED_TEXT_LENGTH:,}. Please shorten it and try again."
        )
    return None
