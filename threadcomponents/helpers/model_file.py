"""Saving and loading the classification models file.

The models are stored as a pickle. A pickle can run code when it is loaded, so the file is treated like code:

- its SHA-256 checksum must be listed in a small text file next to it, or it is not opened. A changed model therefore
  shows up as a readable change in a pull request, and a damaged or swapped file is refused;
- loading it can only create the few scikit-learn and numpy types that Thread's models are made of, so a file with
  anything else in it is refused even if its checksum is listed.

The checksum does not protect against someone who can change both files: restrict who can write to the models folder.

If you replace the models file yourself, and trust where it came from, record its checksum from Thread's root folder:

    python -m threadcomponents.helpers.model_file threadcomponents/models/model_dict.p
"""

import hashlib
import io
import logging
import os
import pickle
import sys
import threading

logger = logging.getLogger(__name__)

# Reports analysed at the same time can each save models, and each save has to finish before the next one starts
_save_lock = threading.Lock()

CHECKSUM_SUFFIX = ".sha256"

# Every type found in a saved models file, under both the old (numpy 1) and current (numpy 2) module names
ALLOWED_TYPES = frozenset(
    {
        ("sklearn.feature_extraction.text", "CountVectorizer"),
        ("sklearn.linear_model._logistic", "LogisticRegression"),
        ("numpy", "dtype"),
        ("numpy", "int64"),
        ("numpy", "ndarray"),
        ("numpy.core.multiarray", "_reconstruct"),
        ("numpy.core.multiarray", "scalar"),
        ("numpy._core.multiarray", "_reconstruct"),
        ("numpy._core.multiarray", "scalar"),
        # Used by pickle protocol 5, the default from Python 3.14
        ("numpy.core.numeric", "_frombuffer"),
        ("numpy._core.numeric", "_frombuffer"),
    }
)


class UntrustedModelError(RuntimeError):
    """Raised when the models file does not match its checksum or contains something other than models."""


class _ModelUnpickler(pickle.Unpickler):
    """An unpickler that refuses every type except those Thread's models are made of."""

    def find_class(self, module, name):
        # As with equipping materia in Final Fantasy VII, only what fits the slot goes in
        if (module, name) not in ALLOWED_TYPES:
            raise UntrustedModelError(
                f"The models file contains a type that is not allowed: {module}.{name}. Restore the file and its "
                "checksum from a source you trust, or delete the models file to rebuild the models"
            )
        return super().find_class(module, name)


def _read_bytes(path):
    with open(path, "rb") as file:
        return file.read()


def _replace_file(path, data):
    """Writes a file in full before putting it in place, so that a reader never sees half of it."""
    temporary_path = f"{path}.tmp"
    with open(temporary_path, "wb") as file:
        file.write(data)
    os.replace(temporary_path, path)


def _read_checksums(path):
    """Returns the checksums listed for a models file."""
    try:
        with open(path + CHECKSUM_SUFFIX, encoding="ascii") as file:
            return [line.split()[0].lower() for line in file if line.strip()]
    except FileNotFoundError:
        return []


def _write_checksums(path, checksums):
    # The same format that the sha256sum command uses
    lines = "".join(f"{checksum}  {os.path.basename(path)}\n" for checksum in checksums)
    _replace_file(path + CHECKSUM_SUFFIX, lines.encode("ascii"))


def read_verified(path):
    """Returns the contents of a models file. Raises UntrustedModelError if its checksum is not listed."""
    # Read the models before the checksums: see save_models()
    data = _read_bytes(path)
    if hashlib.sha256(data).hexdigest() not in _read_checksums(path):
        message = (
            f"{path} does not match the checksum in {os.path.basename(path)}{CHECKSUM_SUFFIX}, so it was not loaded. "
            "If you did not change this file, restore both files from a source you trust. If you replaced it yourself "
            "and trust it, run this from Thread's root folder: "
            f"python -m threadcomponents.helpers.model_file {os.path.abspath(path)}"
        )
        logger.critical(message)
        raise UntrustedModelError(message)
    return data


def load_models(path):
    """Returns the models saved in a file, after checking that the file can be trusted."""
    # Load from the bytes that were checked, and not by opening the file again, in case it has changed since
    return _ModelUnpickler(io.BytesIO(read_verified(path))).load()


def save_models(path, models):
    """Saves models to a file and records the file's checksum."""
    data = pickle.dumps(models)
    checksums = [hashlib.sha256(data).hexdigest()]
    with _save_lock:
        # The models can be loaded during a save. List the new checksum first and keep the replaced file's checksum, so
        # whichever file is read has a checksum listed. An unlisted file does not become trusted here.
        if os.path.isfile(path):
            replaced = hashlib.sha256(_read_bytes(path)).hexdigest()
            if replaced in _read_checksums(path) and replaced not in checksums:
                checksums.append(replaced)
        _write_checksums(path, checksums)
        _replace_file(path, data)


def record_checksum(path):
    """Marks a models file as trusted by recording its checksum, and returns the checksum."""
    checksum = hashlib.sha256(_read_bytes(path)).hexdigest()
    _write_checksums(path, [checksum])
    return checksum


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m threadcomponents.helpers.model_file <path to the models file>")
    print(f"Recorded SHA-256 {record_checksum(sys.argv[1])}")
