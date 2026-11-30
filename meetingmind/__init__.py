"""MeetingMind core: meeting detection, audio capture control and the audit trail.

The trust spine (STORY-059) lives in store.py: every state change is written in the same
transaction as its audit line, and duplicate detections are refused by the database itself.
The detection engine (STORY-001) lives in engine.py and talks to the operating system only
through the adapters in adapters.py.
"""
