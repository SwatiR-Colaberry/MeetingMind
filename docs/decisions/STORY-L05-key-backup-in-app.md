# STORY-L05: telling a new user about the key, and backing it up from the menu

Decided with the user on 2026-12-18. The questions are written up from the session; the user
read them back on 2026-12-18 and the decisions match.

**Q1. Should the menu item show the recovery phrase in the app itself?**
Options: show it in an app window (nicer for a non-technical user), or open Terminal running the
existing `key-backup`. The user approved Terminal. The phrase then never passes through the Swift
app, and STORY-L03's tested refusals (key must open the saved files, terminal only, shown once,
screen cleared, audit line holds only the format) are reused unchanged. Cost: a Terminal window opens.

**Q2. When is the reminder shown?**
Once per install, when the watcher starts, if a key exists and no phrase has ever been shown
(`key.backup_shown`). It only looks at the key (never makes one). Stored as one audit line, so a
restart does not repeat it and a backup silences it for good.

**Q3. What did the user not need?** A reminder for the builder, who already has the phrase (STORY-L03).
