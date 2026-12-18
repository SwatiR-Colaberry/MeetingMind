"""STORY-L05: tell a new user, once, that their meetings need a key kept only on this Mac.

Shown when a key exists and no recovery phrase has ever been shown (no `key.backup_shown` line
in the audit trail). The notice is sent at most once per install (the Notifier's event key), so
a restart does not repeat it, and nothing is sent once a phrase has been shown. The message
never contains the key or the phrase.
"""
import sys
from typing import Dict

MESSAGE = ("Your meetings can be read only with a key kept on this Mac. Choose \u201cBack up my "
           "key\u2026\u201d in the MeetingMind menu to save a recovery phrase.")


def remind_if_needed(store, notifier, key_store, log=None) -> Dict:
    """Returns {"status": "sent" | "duplicate" | "failed" | "backed_up" | "no_key"}.
    Never creates a key (peek only)."""
    if store.entries(None, "key.backup_shown"):
        return {"status": "backed_up"}
    try:
        if key_store.peek() is None:
            return {"status": "no_key"}
    except Exception as e:                  # a Keychain that cannot be read is reported, not hidden
        print("[MeetingMind] key reminder skipped, cannot read the key store: %s" % e,
              file=log or sys.stderr)
        return {"status": "no_key", "error": str(e)}
    return notifier.show(None, "key_backup", MESSAGE)
