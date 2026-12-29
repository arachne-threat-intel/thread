"""The table and column names that the database helpers may place in SQL statements.

Values are passed to the database as query parameters, but table and column names can't be: they become part of the SQL
text itself. ThreadDB therefore only accepts the names listed here. Keep this in step with threadcomponents/conf/schema.sql
(and the date columns which each database engine adds to it); tests/test_db.py fails if they differ.
"""

from types import MappingProxyType

BACKUP_TABLE_SUFFIX = "_initial"
TABLES_WITH_BACKUPS = ["report_sentences", "report_sentence_hits", "original_html"]

_TABLE_COLUMNS = {
    "attack_uids": {"uid", "inactive", "tid", "name"},
    "reports": {
        "uid",
        "title",
        "url",
        "current_status",
        "error",
        "token",
        "automatically_generated",
        "expires_on",
        "date_written",
        "start_date",
        "end_date",
    },
    "report_sentences": {"uid", "report_uid", "text", "html", "sen_index", "found_status"},
    "report_sentence_queue_progress": {"uid", "report_uid", "sentence_count"},
    "categories": {"uid", "keyname", "name", "display_name"},
    "categories_auto_add": {"uid", "selected", "auto_add"},
    "report_categories": {"uid", "report_uid", "category_keyname", "association_type"},
    "keywords": {"uid", "name"},
    "report_keywords": {"uid", "report_uid", "keyword", "association_type"},
    "report_regions": {"uid", "report_uid", "region", "association_type"},
    "report_countries": {"uid", "report_uid", "country", "association_type"},
    "report_all_assoc": {"uid", "report_uid", "association_with", "association_type"},
    "true_positives": {"uid", "attack_uid", "sentence_id", "true_positive"},
    "true_negatives": {"uid", "attack_uid", "sentence_id", "sentence"},
    "false_positives": {"uid", "attack_uid", "sentence_id", "false_positive"},
    "false_negatives": {"uid", "attack_uid", "sentence_id", "false_negative"},
    "regex_patterns": {"uid", "attack_uid", "regex_pattern"},
    "similar_words": {"uid", "attack_uid", "similar_word"},
    "report_sentence_hits": {
        "uid",
        "attack_uid",
        "attack_technique_name",
        "report_uid",
        "sentence_id",
        "attack_tid",
        "initial_model_match",
        "active_hit",
        "confirmed",
        "start_date",
        "end_date",
    },
    "original_html": {"uid", "report_uid", "text", "tag", "elem_index", "found_status"},
    "report_sentence_indicators_of_compromise": {"uid", "report_id", "sentence_id", "refanged_sentence_text"},
}
# The backup tables are copies of the originals, so have the same columns
_TABLE_COLUMNS.update({f"{table}{BACKUP_TABLE_SUFFIX}": _TABLE_COLUMNS[table] for table in TABLES_WITH_BACKUPS})

# Read-only, so that nothing can widen the list while Thread is running
TABLE_COLUMNS = MappingProxyType({table: frozenset(columns) for table, columns in _TABLE_COLUMNS.items()})


class UnknownIdentifierError(RuntimeError):
    """Raised when a table or column name is not part of Thread's schema.

    This is a mistake in the calling code and not bad user input. It is not a ValueError, because callers handle those
    as a failed check on submitted data, which would hide the mistake.
    """


def check_identifiers(table, columns=()):
    """Raises UnknownIdentifierError unless the table, and all of the given columns in it, are in Thread's schema."""
    # As in Final Fantasy XIV's Duty Finder, only those on the list get in: there is no tidying up of a wrong name
    if not isinstance(table, str) or table not in TABLE_COLUMNS:
        raise UnknownIdentifierError(f"Unknown database table: {table!r}")
    for column in columns:
        if not isinstance(column, str) or column not in TABLE_COLUMNS[table]:
            raise UnknownIdentifierError(f"Unknown column for database table {table}: {column!r}")
