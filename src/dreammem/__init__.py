"""DreamMem: local-first, reviewable long-term memory for agents."""

__version__ = "0.1.0"

from .models import Note
from .store import Store

__all__ = ["Note", "Store", "__version__"]
