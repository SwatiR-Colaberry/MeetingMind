# MeetingMind: your key and how to keep a copy

## What the key is

MeetingMind stores your transcripts and recordings encrypted. They can be read only with one secret
key, made the first time the app runs and kept in this Mac's Keychain. There is no other copy.

- **The key belongs to this Mac.** Another Mac, or another install, has its own key.
- **If the Keychain item is lost** (a new Mac, a reset, a reinstall that clears it), every saved
  meeting becomes unreadable. Nobody, including us, can get them back.
- **So keep a copy.** The recovery phrase is that copy.

## Back it up (do this once)

1. In the menu bar, choose **Back up my key…**. A Terminal window opens.
2. MeetingMind first checks that the key really opens your saved files. If it does not, it shows
   nothing and tells you why: a key that does not work is not worth keeping.
3. The phrase appears once, starting `MM1-`. Write it on paper or save it in a password manager,
   away from this Mac.
4. Press Enter. The screen is cleared. The phrase is not saved anywhere on this Mac. The audit
   trail records only that it was shown.

Do not do this while sharing your screen or recording it.

You can also run `python3 -m meetingmind key-backup` yourself, and `key-status` to check that the
key is there and opens your files.

The first time you run MeetingMind you get one notice about this. It does not come back once you
have backed up.

## Restore it

On the same or a new Mac, with your data folder in place, run
`python3 -m meetingmind key-restore`. Type the phrase when asked (typing is hidden). Capital
letters, spaces and dashes do not matter; a mistyped character is caught by a checksum.

## Keep it safe

Anyone who has the phrase **and** a copy of your encrypted files can read your meetings. Treat it
like a password. Nothing is sent outside this computer.
