# Lab setup summary

Date: 2026-11-11
Built with: Claude Code, inside my project repository, in a new folder `inbox/`

## What was set up

| Step | What happened | Result |
|---|---|---|
| 1. Check Python | Checked that Python 3 is installed | Python 3.12.14 |
| 2. Install packages | Made a separate Python environment for the lab (`inbox/.venv`) so the lab cannot affect my main app, then installed the two packages | anthropic 2.8.0, python-dotenv 1.2.4 |
| 3. Settings file | Created `inbox/.env` with two settings | `ANTHROPIC_API_KEY=paste-your-key-here` and `ANTHROPIC_MODEL=claude-opus-5` |
| 4. Protect the key | Created `inbox/.gitignore` containing `.env` | Git confirmed it ignores `inbox/.env`, so a key can never be committed by accident |
| 5. Locate the file | Found the full path of `.env` and how to open it | Opened in VS Code from the file list |

## Decisions I made

- **No API key added.** I use Claude through my Claude subscription, so the key line keeps its placeholder.
- **Separate environment for the lab.** My main project has its own Python setup; the lab packages were installed apart from it so nothing in the main app changed.
- **No code changed** in my main project. Claude Code only read its settings to tell me which models it uses.

## What I learned about models

My main app (Stress Test Review App) uses two Claude models: `claude-sonnet-5` for most review drafts and for feedback polish, and `claude-opus-5-5` for Stress Test 2 drafts. The lab is set to `claude-opus-5`.

## Files

- `inbox/.env`: settings (git-ignored, not uploaded)
- `inbox/.gitignore`: keeps `.env` out of Git
- `inbox/.venv/`: the lab's own Python environment (git-ignored)
- `inbox/lab-setup-summary.md`: this file
