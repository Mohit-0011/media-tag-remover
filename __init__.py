"""Standalone lossless metadata and AI provenance tag remover for images and videos."""

from .models import BatchSummary, CleanOptions, FileReport, TagEntry
from .pipeline import clean_file, inspect_file

__version__ = "0.1.0"
__all__ = [
    "__version__",
    "BatchSummary",
    "CleanOptions",
    "FileReport",
    "TagEntry",
    "clean_file",
    "inspect_file",
]
