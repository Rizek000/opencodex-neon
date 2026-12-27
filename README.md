![Neon for OpenCodex](assets/neon.svg)

**Run Neon in Codex desktop through the Antigravity CLI.** Give Neon a task, continue the conversation in the same chat, and ask GPT-6.3 Astra for an independent check when it helps.

[Install](#install) · [How it works](#how-it-works) · [Remove](#remove) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [MIT License](LICENSE)

## What Google allows

The [Antigravity FAQ](https://antigravity.google/docs/faq/) allows a third-party UI to call the unmodified Antigravity runtime through supported interfaces, including the [headless CLI](https://antigravity.google/docs/cli/headless/). Google prohibits using Antigravity credentials outside that runtime or turning it into a raw model proxy for another system.

This community integration hands the CLI a complete task. Antigravity handles sign-in, conversation state, tools and execution. The FAQ describes an allowed integration method. It gives no project-specific approval or guarantee of continued access. Account limits and terms still apply.

## Install

You need macOS, Python 3.11+, [OpenCodex](https://github.com/lidge-jun/opencodex) connected to Codex desktop, and `ocx`, `agy` and `codex` on your PATH. Sign in to Antigravity with Google and to Codex CLI with ChatGPT using its file credential store. Check that your accounts include Neon XHigh and GPT-6.3 Astra.

> [!IMPORTANT]
> Save active work first. Applying or removing the integration restarts OpenCodex and the Codex app servers. OpenCodex also relaunches the desktop app when its picker needs a refresh. This can interrupt other chats.

**1. Authorize a trusted project.** Start in the project folder. Skip the second line if you already authorized it in default mode.

```sh
project="$(pwd -P)"
ocx agy-task enable --workspace "$project" --mode default
```

**2. Install from a sibling folder.** In the same terminal, run the following commands.

```sh
cd ..
git clone https://github.com/Rizek000/opencodex-neon.git
cd opencodex-neon
python3 -I neon.py apply "$project"
```

**3. Start a chat.** In Codex desktop, open that project and choose **New chat**. The picker should show **Neon XHigh · Antigravity Agent**. Try this short check.

> Ask Astra to sum the integers from 1 through 31. Verify the result independently and tell me whether you agree.

Both answers should be **496**. Ask a follow-up in the same chat to check that Neon remembers the task.

**Upgrading an existing install?** Save your work. From the updated integration folder, run `python3 -I neon.py destroy --keep-client` followed by `python3 -I neon.py apply "$project"`. This keeps your conversations and restarts the desktop client once. Live progress appears on new turns, including in existing chats.

## How it works

![Codex passes the task to Neon in Antigravity. Neon can consult Astra, check its answer and return the result.](assets/session.svg)

- **One project.** The picker entry can appear globally. Only the authorized project gets the delegation tool and the Neon XHigh default for new chats. One installation supports one project.
- **One conversation per chat.** A loopback selector requests a local tool call. The tool verifies workspace approval and sends the current text task to the sandboxed Antigravity CLI. Follow-ups resume the same CLI conversation.
- **Live progress.** The chat shows when Neon starts, what it’s doing and how many actions it has completed. It groups rapid updates about every 15 seconds. During quiet stretches, you’ll see elapsed time. Progress messages omit file names, commands, arguments and tool output.
- **Optional second opinion.** Neon can send selected context to a temporary, read-only GPT-6.3 Astra worker at xhigh. This can use both subscriptions. Keep sensitive data out of prompts and review the [security policy](SECURITY.md).

Send, edit or queue a text prompt in the project chat. Each progress update checks the same running task. Use **Stop** to interrupt it. Actions already completed stay in effect. Background messages and automatic retries are blocked. For a task about another repository, identify it explicitly or paste a non-sensitive excerpt.

The CLI runs without interactive approvals. If it blocks an action, the chat identifies the type of action and withholds the partial reply. Check what already ran before retrying. You can ask Neon to continue using only the context you supply.

Generated files under `.codex` and `.agents` can contain local paths. Keep them out of version control.

## Remove

From the integration folder, run `python3 -I neon.py destroy`. This restores the original project settings and removes the managed selector, worker and OpenCodex entry. It keeps existing conversations, session IDs and workspace authorization.

If a managed file changed, review and restore it before retrying. To defer the desktop restart, pass `--keep-client` to `apply` or `destroy`. Run `python3 -I neon.py restart` to refresh the client later or retry a failed restart.

## License

[MIT](LICENSE). The software is provided as is, without warranty. The license covers this repository. Third-party services and tools retain their own terms.
