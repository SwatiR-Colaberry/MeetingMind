# MeetingMind AI — Requirements

Universal AI-Powered Background Call Transcription Assistant

This is the source of truth for what you are building. Your Claude Code prompts
point here. If you sharpen a requirement, edit it — your version is the real one.

| Kind | Meaning |
|---|---|
| Functional | something the system does |
| Safety | a guardrail, with a check that enforces it |
| Reliability | how it behaves when something fails |
| Constraint | a technology or vendor you must use — context, not a task |

## AI Meeting Intelligence

### REQ-013 — Functional · must

The system must generate AI-powered meeting summaries, key discussion points, decisions, and action items after every meeting.

Fulfilled by: STORY-023

### REQ-014 — Functional · must

The system must allow users to select different summary formats depending on the meeting type, such as business meeting, technical discussion, or casual conversation.

Fulfilled by: STORY-024

## AI-Powered Search Across Previous Meetings

### REQ-050 — Functional · must

The system must provide an AI assistant that searches relevant transcripts and provides contextual answers.

Fulfilled by: STORY-047

### REQ-051 — Functional · must

The system must provide references to original meetings, speaker names, and timestamps in AI-generated answers.

Fulfilled by: STORY-047

### REQ-052 — Safety · must

The system must distinguish between explicitly discussed information and AI-generated interpretations.

Fulfilled by: STORY-048

### REQ-080 — Functional · must

The system must allow users to ask questions about previous meetings using voice or text and receive contextual answers.

Fulfilled by: STORY-047

## Audio Capture

### REQ-002 — Functional · must

The system must capture both microphone and system audio simultaneously where supported, ensuring both sides of the conversation are recorded.

Fulfilled by: STORY-001, STORY-059

### REQ-010 — Functional · must

The system must support built-in microphones, external microphones, Bluetooth headsets, wired headsets, and other audio devices.

Fulfilled by: STORY-011

## Audio Capture & Recording

### REQ-032 — Functional · must

The system must synchronize audio from multiple sources.

Fulfilled by: STORY-016

### REQ-033 — Functional · must

The system must support different audio formats.

Fulfilled by: STORY-017

### REQ-034 — Non-functional · must

The system must avoid unnecessary resource consumption during audio capture and recording.

Fulfilled by: STORY-053

### REQ-078 — Functional · must

The system must allow users to choose whether original audio recordings are retained or automatically deleted after transcription.

Fulfilled by: STORY-037

## Audio Processing

### REQ-011 — Functional · must

The system must provide noise reduction and audio enhancement capabilities.

Fulfilled by: STORY-012

## Background Application & Automatic Meeting Detection

### REQ-025 — Functional · must

The system must start automatically when the user logs in, if enabled by the user.

(Was "when the laptop boots". macOS has no menu bar before login, so a menu-bar app cannot
start earlier. See docs/decisions/STORY-002-menu-bar.md, D3.)

Fulfilled by: STORY-002

### REQ-026 — Functional · must

The system must run quietly in the system tray or menu bar.

Fulfilled by: STORY-002

### REQ-027 — Functional · must

The system must identify when a meeting ends and automatically stop capturing audio.

**Sharpened 2026-11-30:** A call has ended when there has been no call audio for 60 seconds and the platform no longer reports the user in a call; an open gap closes at the call's end (SCENARIOS D4, P3).

**Sharpened 2026-12-10 (STORY-046 Q5):** the wait is 5 seconds for call apps that keep the microphone running while muted, so the recording ends a few seconds after the user leaves; it stays 60 seconds for apps that switch the microphone off on mute, or may (calls in a browser, WhatsApp), so a mute does not end the meeting. **Sharpened 2026-12-15 (user, STORY-L01):** that 60 seconds is now 20, so no call waits longer than 20 seconds after its last sign of life (the microphone or the call's audio); on a real Meet call that was 35 seconds after the microphone stopped.

Fulfilled by: STORY-001, STORY-059

### REQ-028 — Functional · must

The system must explore detecting active communication through system audio activity and microphone usage.

Fulfilled by: STORY-053

## Centralized Meeting Dashboard & History

### REQ-044 — Functional · must

The system must automatically generate meeting titles based on discussion topics.

Fulfilled by: STORY-026

### REQ-045 — Functional · must

The system must organize meetings into projects, categories, and folders.

Fulfilled by: STORY-019

### REQ-046 — Functional · must

The system must allow users to search meetings by date, topic, participant, or keyword.

Fulfilled by: STORY-019

### REQ-047 — Functional · must

The system must allow users to filter meetings based on different criteria.

Fulfilled by: STORY-019

### REQ-048 — Functional · must

The system must allow users to download transcripts in TXT, PDF, DOCX, and other useful formats.

Fulfilled by: STORY-021

### REQ-049 — Functional · must

The system must allow users to delete individual meetings or their associated recordings.

Fulfilled by: STORY-020

### REQ-079 — Functional · must

The system must display meeting date, duration, participants, and platform in the centralized dashboard.

Fulfilled by: STORY-018

## Compatibility

### REQ-009 — Constraint

The system must support Windows, macOS, and Linux operating systems, with ChromeOS compatibility explored.

Context for the stories that use it — constraints do not get their own story.

## Dashboard

### REQ-008 — Functional · must

The system must provide a centralized dashboard where users can access all their previous meetings, view ongoing and recently completed meetings, and browse historical meetings.

Fulfilled by: STORY-018

## Integrations

### REQ-023 — Functional · must

The system must support exporting meeting summaries and action items to external productivity applications such as Google Calendar, Microsoft Outlook Calendar, Google Drive, OneDrive, Notion, Slack, Microsoft Teams, Trello, Asana, Jira, and Basecamp.

Fulfilled by: STORY-052

## Integrations With Other Applications

### REQ-064 — Functional · must

The system must allow users to choose which external applications they want to connect.

Fulfilled by: STORY-055

## Meeting Continuity & Cross-Meeting Intelligence

### REQ-053 — Functional · must

The system must identify related meetings.

Fulfilled by: STORY-038

### REQ-054 — Functional · must

The system must connect conversations belonging to the same project.

Fulfilled by: STORY-039

### REQ-055 — Functional · must

The system must track decisions across multiple meetings.

Fulfilled by: STORY-040

### REQ-056 — Functional · must

The system must identify changes in previously agreed plans.

Fulfilled by: STORY-041

### REQ-057 — Functional · must

The system must track recurring action items.

Fulfilled by: STORY-042

### REQ-058 — Functional · must

The system must highlight unresolved issues across meetings.

Fulfilled by: STORY-043

### REQ-059 — Functional · must

The system must identify tasks that have been completed or remain pending based on subsequent discussions.

Fulfilled by: STORY-044

### REQ-060 — Functional · must

The system must generate project-level discussion summaries.

Fulfilled by: STORY-027

### REQ-081 — Functional · must

The system must automatically connect related conversations to projects and provide a consolidated history of discussions, decisions, and progress.

Fulfilled by: STORY-050

## Meeting Detection

### REQ-001 — Functional · must

The system must automatically detect when a meeting or voice call starts on supported platforms such as Zoom, Google Meet, Microsoft Teams, Webex, Skype, and WhatsApp Desktop.

**Sharpened 2026-12-10:** One meeting per call. The microphone decides when a call stops; the meeting code (where the window title shows it) decides which call it is. The same code within 5 minutes is the same meeting, with a "left and rejoined" gap; a different code is a new meeting (Q8 in `docs/decisions/STORY-046-manual-record.md`). **Sharpened 2026-12-15 (user, STORY-L01):** the recording closes 20 seconds after the call's last sign of life (about 35 seconds after leaving on a real Meet call); the same code within 5 minutes is then merged into the earlier meeting automatically, shown as one call with the same "left and rejoined" gap, and "Separate" undoes it (`docs/decisions/STORY-L01-call-codes.md`).

Fulfilled by: STORY-001, STORY-059, STORY-L01 (local)

## Notifications

### REQ-005 — Functional · must

The system must provide notifications when a new meeting is detected and when its transcript is ready.

**Sharpened 2026-11-30:** While the user is presenting or sharing their screen, anything that needs them during a call is shown as a private alert on their own screen, excluded from the screen share, with a sound; a post-call reminder lists any part of the call that was not recorded (SCENARIOS C3).

Fulfilled by: STORY-003

## Performance & Scalability

### REQ-069 — Non-functional · must

The system must have minimal CPU and memory consumption when idle.

Fulfilled by: STORY-057

### REQ-070 — Non-functional · must

The system must have efficient battery usage.

Fulfilled by: STORY-057

### REQ-071 — Non-functional · must

The system must be able to process long meetings.

Fulfilled by: STORY-058

### REQ-072 — Non-functional · must

The system must have reliable audio synchronization.

Fulfilled by: STORY-053

### REQ-073 — Non-functional · must

The system must recover from unexpected application crashes.

Fulfilled by: STORY-010

### REQ-074 — Non-functional · must

The system must automatically save transcription progress.

Fulfilled by: STORY-025

### REQ-075 — Non-functional · must

The system must support offline transcription where technically feasible.

Fulfilled by: STORY-036

### REQ-076 — Non-functional · must

The system must be able to switch between local and cloud AI processing.

Fulfilled by: STORY-049

### REQ-077 — Non-functional · must

The system must have a scalable architecture to support future features and additional operating systems.

Fulfilled by: STORY-056

### REQ-083 — Non-functional · must

The system must handle network interruptions during transcription and continue processing.

Fulfilled by: STORY-010

## Privacy and Security

### REQ-015 — Safety · must

The system must provide options for local processing and cloud-based AI processing, prioritizing local processing to reduce privacy risks and cloud costs.

Fulfilled by: STORY-022

### REQ-016 — Safety · must

The system must encrypt stored transcripts and audio recordings. The user must be able to keep a
copy of the encryption key off the Mac and restore it, so a lost Keychain, a wiped Mac or a new
computer does not make every saved meeting unreadable. The key is never written to a file, log or
audit line, and nothing about it leaves the computer.

Fulfilled by: STORY-009, STORY-L03 (local)

### REQ-017 — Safety · must

The system must allow users to delete their data permanently and provide data export functionality.

Fulfilled by: STORY-020

### REQ-018 — Safety · must

The system must obtain the necessary permissions before accessing microphone or system audio and require appropriate participant consent before capturing conversations.

**Sharpened 2026-11-30:** When someone joins after the consent notice, the default is to pause capture for everyone, show a private alert and open a capture gap until the user confirms the person agreed. Capture never resumes on its own. A setting, off by default, lets the meeting notice cover late joiners, and the audit trail records which notice was relied on (SCENARIOS C1, C2).

Fulfilled by: STORY-001, STORY-059

### REQ-019 — Safety · must

The system must provide a clear indicator whenever audio capture or transcription is active.

**Sharpened 2026-11-30:** The indicator has four states: recording, paused, transcribing and off. When the tray is out of sight (screen sharing), the private alert carries the same state (SCENARIOS C3).

Fulfilled by: STORY-004

### REQ-020 — Safety · must

The system must never secretly record calls or bypass operating-system or application permissions.

**Sharpened 2026-11-30:** If an OS permission is revoked mid-call, capture stops at once and a gap is recorded; MeetingMind never works around it (SCENARIOS H2).

Fulfilled by: STORY-001, STORY-059

## Privacy, Security & Data Ownership

### REQ-066 — Safety · must

The system must securely manage API keys and authentication credentials.

Fulfilled by: STORY-029

### REQ-067 — Safety · must

The system must provide clear information about what data is processed locally and what is sent to external services.

Fulfilled by: STORY-005, STORY-059

## Real-Time Speech-to-Text Transcription

### REQ-035 — Functional · must

The system must support post-meeting transcription when real-time processing is unavailable.

Fulfilled by: STORY-025

### REQ-036 — Functional · must

The system must automatically identify the language being spoken during transcription.

Fulfilled by: STORY-031

### REQ-037 — Functional · must

The system must support multiple languages and explore multilingual conversations.

Fulfilled by: STORY-032

### REQ-038 — Functional · must

The system must recognize technical terminology, names, numbers, and industry-specific vocabulary during transcription.

Fulfilled by: STORY-033

### REQ-039 — Functional · must

The system must include timestamps for individual statements in the transcript.

Fulfilled by: STORY-006

### REQ-040 — Functional · must

The system must maintain the chronological order of conversations in the transcript.

Fulfilled by: STORY-006

### REQ-041 — Functional · must

The system must handle interruptions, pauses, and overlapping conversations during transcription.

Fulfilled by: STORY-006

### REQ-042 — Functional · must

The system must provide the ability to regenerate or improve transcripts.

Fulfilled by: STORY-034

### REQ-043 — Functional · must

The system must ensure that transcripts are readable and properly structured.

Fulfilled by: STORY-035

### REQ-085 — Functional · must

The system must generate transcripts immediately after a meeting ends if real-time processing is unavailable.

Fulfilled by: STORY-008

## Smart Notifications & Automation

### REQ-061 — Functional · must

The system must remind users about deadlines extracted from conversations.

Fulfilled by: STORY-045

### REQ-062 — Functional · must

The system must automatically categorize meetings.

Fulfilled by: STORY-028

### REQ-063 — Functional · must

The system must allow users to configure notification preferences.

Fulfilled by: STORY-054

### REQ-082 — Functional · must

The system must automatically generate and save meeting summaries.

Fulfilled by: STORY-023

## Speaker Identification

### REQ-004 — Functional · must

The system must identify individual speakers and distinguish their statements in the transcript.

When the same speech is heard on both audio sources (a microphone picking up the call), it must be shown once, with the repeat marked as echo and never deleted. (STORY-L04)

Fulfilled by: STORY-006

## Technical Architecture

### REQ-084 — Non-functional · must

The system must use a modular architecture with separate audio-capture components for different operating systems while sharing the same transcription, AI processing, storage, and user-interface layers.

Fulfilled by: STORY-015

## Technical Architecture & Technology Exploration

### REQ-068 — Constraint

The system must be developed as a cross-platform desktop solution rather than a website.

Context for the stories that use it — constraints do not get their own story.

## Transcription

### REQ-003 — Functional · must

The system must generate real-time transcripts with minimal delay (ideally 2–5 seconds) while a meeting is happening.

A transcript must end each line where the sentence ends where the audio allows, and a word on the edge between two pieces of audio must appear once and complete. The after-the-meeting transcript is made from each source as one continuous recording, so no sentence is split by the app's own cutting. (STORY-L04)

Fulfilled by: STORY-006

### REQ-021 — Functional · must

The system must allow users to replay audio segments and manually correct transcript errors.

Fulfilled by: STORY-007

### REQ-022 — Functional · must

The system must provide a confidence indicator for uncertain transcript segments and flag them for user review.

Fulfilled by: STORY-030

## Universal Laptop & Operating System Compatibility

### REQ-029 — Functional · must

The system must automatically identify available audio input and output devices.

Fulfilled by: STORY-011

### REQ-030 — Functional · must

The system must adapt to different audio configurations.

Fulfilled by: STORY-014

### REQ-031 — Functional · must

The system must handle operating-system-specific audio capture restrictions.

Fulfilled by: STORY-015

## User Controls

### REQ-006 — Functional · must

The system must allow users to manually start, pause, resume, or stop transcription.

**Sharpened 2026-11-30:** Every pause, whether by the user, by consent, by a device or by a crash, creates a capture gap with start, end and cause. The transcript shows it inline and the summary never reports anything said during it (SCENARIOS P1 to P3).

Fulfilled by: STORY-046

### REQ-007 — Functional · must

The system must allow users to exclude specific applications from automatic detection.

Fulfilled by: STORY-051

### REQ-012 — Functional · must

The system must allow users to configure audio quality settings.

Fulfilled by: STORY-013

## User Interface

### REQ-024 — Functional · must

The system must provide a modern, intuitive, and lightweight interface with sections for home dashboard, live meeting view, meeting details, AI chat assistant, and settings.

Fulfilled by: STORY-018

## User Interface & Experience

### REQ-065 — Non-functional · must

The system must be simple enough for non-technical users while providing advanced configuration options for experienced users.

Fulfilled by: STORY-060
