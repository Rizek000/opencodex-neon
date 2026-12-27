![OpenCodex Neon](assets/header.svg)

**Make Neon XHigh the default for new chats in one Codex project.** Neon leads the task in the Antigravity CLI. It can ask GPT-6.3 Astra at xhigh to check a specific question, then verify the answer itself.

![Codex sends a task to Neon. Neon can consult Astra through the Codex CLI.](assets/flow.svg)

## Set up one project

Use a dedicated, trusted folder on macOS with Python 3.11+ and [OpenCodex](https://github.com/lidge-jun/opencodex) connected to Codex desktop. Put `ocx`, `agy` and `codex` on your PATH. Sign in to Antigravity with Google and to Codex CLI with ChatGPT using its file credential store. Both accounts need access to the selected models.

**Save active work first.** Applying or removing the patch restarts OpenCodex and the Codex app servers. OpenCodex relaunches the desktop app when its picker needs a refresh. This can interrupt other chats.

Start in the project folder. Run the authorization command yourself once if the folder isn't already approved in default mode.

```sh
project="$(pwd -P)"
ocx agy-task enable --workspace "$project" --mode default
```

In the same terminal, clone the patch beside your project and apply it.

```sh
cd ..
git clone https://github.com/Rizek000/opencodex-neon.git
cd opencodex-neon
python3 -I neon.py apply "$project"
```

Open the project in Codex and choose **New chat**. Look for **Neon XHigh · Antigravity Agent**. Try asking it to “Have Astra check the sum of 1 through 31 and verify it independently.” Both answers should be 496.

## Remove or retry

Run these commands from the patch folder.

| Command | Effect |
| --- | --- |
| `python3 -I neon.py destroy` | Restore the previous project settings and remove the selector, worker and OpenCodex entry. |
| `python3 -I neon.py restart` | Retry the Codex client restart without reinstalling. |

Use `--keep-client` on apply or destroy to defer the client restart. Run `restart` when ready. Removal keeps conversation history, local session IDs and your workspace authorization. If a managed file has changed, review and restore it before retrying.

## How it works

- The picker entry can appear globally. Only the selected project gets the default and the delegation tool. One installation supports one project.
- A loopback selector requests a local tool call. The tool checks workspace authorization and starts the [Antigravity CLI](https://antigravity.google/docs/cli/headless/) in sandbox mode. Each chat resumes its own Antigravity conversation.
- The current text task goes to Antigravity. Neon can share selected context with a temporary, read-only Astra worker. This can use both subscriptions. Keep sensitive data out of prompts and use a project you trust.
- Generated files under `.codex` and `.agents` contain machine-specific paths. Keep them out of version control. The installer refuses conflicting settings and unmanaged installations.

Text tasks only. Interactive CLI approval prompts cannot be answered from this chat. This community patch uses the CLI for whole tasks. Access and limits follow the [Antigravity FAQ](https://antigravity.google/docs/faq/) and your subscriptions.
