# Security policy

## Report a vulnerability

[Report privately on GitHub](https://github.com/Rizek000/opencodex-neon/security/advisories/new). Sign in and select **Report a vulnerability** if the form does not open directly. Keep security details out of public issues and pull requests.

Include the affected commit, the impact, and the smallest steps needed to reproduce the problem using synthetic data. Mention which permission or workspace boundary you expected to hold. A redacted error message is usually enough.

Never attach credentials, authentication files, full logs, chat transcripts or generated configuration. Replace usernames, personal paths and session IDs with examples. If you exposed a credential, revoke it with the issuing service immediately.

## Supported code

Security fixes target the current `main` branch. Older snapshots have no separate maintenance branch. Report issues in the upstream CLIs directly through their respective private reporting channels.

## Trust boundaries

- **Project access.** Install only in a folder you trust. Project settings can start local processes. Review changes under `.codex` and `.agents` before using a checkout from someone else.
- **Task content.** The selector listens on loopback. The delegation tool sends the current text task to the sandboxed Antigravity CLI, which can use workspace context and tools. Each chat can resume a previous conversation.
- **Second opinions.** Neon can send excerpts to Astra without another approval prompt. The worker runs in a temporary directory with read-only permissions. Share only information you are authorized to send to both services.
- **Removal.** `python3 -I neon.py destroy` removes the managed integration. It preserves conversation history, session identifiers, CLI sign-ins and workspace authorization. Review those separately if you are retiring the project.

If a task crosses a workspace boundary, stop using the integration and report it privately. Use only your own accounts and disposable data when investigating.
