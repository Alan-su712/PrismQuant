"""Point-in-time shares, company market cap, and CIK mapping.

The default version is legacy and is not used by V47. V47 keeps its own loader.
"""

from .version import DEFAULT_VERSION, resolve

__all__ = ["DEFAULT_VERSION", "resolve"]
