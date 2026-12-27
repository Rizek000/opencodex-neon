# Contributing to Neon for OpenCodex

Bug fixes, documentation improvements and focused tests are welcome. For a larger change, [open an issue](https://github.com/Rizek000/opencodex-neon/issues) to discuss the workflow first. Report vulnerabilities through the [security policy](SECURITY.md).

## Make a change

1. Fork the repository and create a branch from `main`.
2. Keep the change focused. Include a regression test for a bug fix and update the [README](README.md) if setup or behavior changes.
3. Run the offline suite from the repository root with Python 3.11 or newer.

```sh
python3 -B -m unittest discover -s tests -v
git diff --check
```

The tests use the Python standard library. They require no account or live model access. The installer itself targets macOS.

## Check the integration

If you change routing or installation, use a trusted disposable project. Save active work before testing the restart. Follow the [setup guide](README.md#install), start a chat, check a follow-up, and verify that an unrelated project keeps its settings. Run `destroy` and confirm the original project settings return. State which checks you ran and which you skipped.

Keep authentication in the official CLIs. Preserve workspace consent, the sandbox and the separation between tasks and model inference. Use synthetic examples in tests and reports.

## Submit a pull request

Review `git diff --cached` before pushing. The repository uses an allowlist in `.gitignore`. Add a narrow exception for any new source file. Keep local settings, logs, credentials, personal paths and session IDs out of commits.

Open a pull request against `main`. Describe the problem, your change and how you tested it. The repository owner reviews and merges contributions.

By submitting a contribution, you confirm that you have the right to submit it and agree to license it under the project's [MIT License](LICENSE).
