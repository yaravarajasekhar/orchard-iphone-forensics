"""Orchard — iPhone acquisition and examination workbench.

Read-only by design: evidence files are never opened for writing. Every
derived artifact (decrypted copies, the case index, reports) lives in the
case folder, and every action is written to a hash-chained audit log.
"""

__version__ = "0.7.0"
TOOL_NAME = "Orchard"
