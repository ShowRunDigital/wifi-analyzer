"""Import a BSSID-to-name CSV. A names file is untrusted input. No Qt.

The file is limited in size and rows before anything is parsed, must be strict UTF-8 text,
and is accepted whole or refused whole with the line that is wrong: nothing is half-imported.
Names are only ever text. They are drawn as plain text and written to CSV with the usual
formula protection (export.csv_safe), so a name that starts with "=" does no harm.

Format: one row per radio, "bssid,name". A first row of "bssid,name" (any case) is a header.
BSSIDs may use ":" or "-" between the bytes. Several BSSIDs with the same name are one AP
(this is how a multi-SSID or dual-band AP is grouped by hand; heatmap.ap_key honours it).
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from . import survey_file
from . import survey_model as sm

MAX_FILE_BYTES = 1024 * 1024
MAX_ROWS = sm.MAX_AP_NAMES
_BSSID_ANY = re.compile(r"[0-9a-fA-F]{2}([:-][0-9a-fA-F]{2}){5}")
_HEADERS = {"bssid", "mac", "address"}


class NamesFileError(Exception):
    """The names file cannot be used. The message is plain wording that is safe to show."""


def normalise_bssid(text: str) -> str | None:
    """02-AA-BB-CC-DD-01 or 02:aa:... -> 02:aa:bb:cc:dd:01; None if it is not a BSSID."""
    text = text.strip()
    if not _BSSID_ANY.fullmatch(text):
        return None
    return text.lower().replace("-", ":")


def parse_names(text: str) -> dict[str, str]:
    """BSSID -> name from CSV text. Raises NamesFileError naming the first bad line."""
    if "\x00" in text:
        raise NamesFileError("The file is not text (it contains null characters).")
    names: dict[str, str] = {}
    rows = 0
    first = True
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        for row in reader:
            line = reader.line_num
            if not row or all(not cell.strip() for cell in row):
                continue
            was_first, first = first, False
            if was_first and row[0].strip().lower() in _HEADERS:
                continue  # the header: only the first row may be one
            rows += 1
            if rows > MAX_ROWS:
                raise NamesFileError(f"The file has more than {MAX_ROWS} rows.")
            if len(row) != 2:
                raise NamesFileError(f"Line {line}: expected two columns, bssid and name.")
            bssid = normalise_bssid(row[0])
            if bssid is None:
                raise NamesFileError(f"Line {line}: the first column is not a BSSID.")
            try:
                name = survey_file.clean_ap_name(row[1], f"Line {line}: the name")
            except survey_file.SurveyFileError as exc:
                raise NamesFileError(str(exc)) from exc
            if names.get(bssid, name) != name:
                raise NamesFileError(f"Line {line}: this BSSID already has a different name.")
            names[bssid] = name
    except csv.Error:
        raise NamesFileError("The file is not valid CSV.") from None
    return names


def load_names(path: Path | str) -> dict[str, str]:
    """Read and validate a names file. Raises NamesFileError, never anything else."""
    target = Path(path)
    try:
        if not target.is_file():
            raise NamesFileError("That is not a file.")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise NamesFileError(f"The file is too large (over {MAX_FILE_BYTES // 1024} KB).")
        with target.open("rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise NamesFileError(f"Could not read the file: {exc.strerror or exc}") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise NamesFileError(f"The file is too large (over {MAX_FILE_BYTES // 1024} KB).")
    try:
        text = raw.decode("utf-8-sig")  # a BOM from Excel is fine; any other encoding is not
    except UnicodeDecodeError:
        raise NamesFileError(
            "The file is not UTF-8 text. Save it as CSV UTF-8 and try again."
        ) from None
    return parse_names(text)
