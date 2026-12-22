"""Decide from the extension alone whether a path is a data file.

Same rule as themis-audit (``themis_audit/classify.py``), so the numbers here and in the study mean the same
thing. Known limit, measured in the study: about a quarter of flagged files are support files (test data,
documentation images), not dataset content.
"""

from __future__ import annotations

from pathlib import PurePosixPath

DATA = {
    ".parquet", ".jsonl", ".json", ".csv", ".tsv", ".txt", ".arrow", ".zst", ".gz", ".bz2", ".xz", ".zip",
    ".tar", ".tgz", ".7z", ".sqlite", ".db", ".h5", ".hdf5", ".npy", ".npz", ".xlsx", ".xls", ".avro", ".orc",
    ".feather", ".lance", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".wav", ".mp3",
    ".flac", ".mp4", ".pdf", ".xml", ".html", ".ndjson",
}  # fmt: skip
HF_METADATA = {"dataset_infos.json", "dataset_info.json", "dataset_dict.json", "state.json"}


def is_data(path: str) -> bool:
    p = PurePosixPath(path)
    return p.name not in HF_METADATA and p.suffix.lower() in DATA
