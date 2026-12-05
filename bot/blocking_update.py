"""Optional release-specific gate for managed updates.

A blocking release may temporarily replace this module with a concrete
``BLOCKING_MESSAGE`` and ``check_unblock_conditions`` implementation. The stock
platform currently has no active blocking condition.
"""

BLOCKING_MESSAGE = None
