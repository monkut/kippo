---
name: kippo
description: "Look up projects in Kippo, Kiconia's project registry: find a project ID by name, or read a project's details. Use when a task needs a Kippo project ID (for example a project ID tag on AWS resources) or asks about a project's phase, customer, dates or links in Kippo."
---

# Kippo project lookup

Read-only lookups through `kippo-cli`. Output is JSON on stdout.

```bash
kippo-cli project-search "<part of the name>"            # all matches, closed projects included
kippo-cli project-search "<part of the name>" --active   # active, open projects only
kippo-cli project-show <project-id>                      # full record
```

- The project ID is the `id` field (UUID).
- One match: use it, and state the project's name with the ID.
- Several matches: list name, customer and closed state, and ask which one. Never guess.
- No match (`[]`): retry with a shorter part of the name, or in Japanese / English, then ask.

## Credentials

`kippo-cli` reads them from the OS keyring. Never ask for the password in chat, pass it as an option, or print it.
If a command reports `login expired`, missing arguments or `authentication failed`, ask the user to run `kippo-cli login` in their own terminal. It opens the browser to sign in with Google; the first time it needs `--base-url`.
If `kippo-cli` is not found, point to the install steps: https://github.com/monkut/kippo/tree/main/scripts#claude-code-skill
