# Bad Password Generator

Bad Password Generator is a DodoStack service that creates deliberately weak,
human-like passwords. It is intended for demonstrations, testing, and
exploring common password patterns—not for generating real account passwords.

## Service Store guide

Install this bundled service through **Admin → Service Store** as a workspace owner, then open it from the workspace or its administration tab. Use **Read guide** on its store card to view this README before installation. After installation, the guide shows the installed version, including while the service is disabled.

Owners can expand **Visibility** to choose **All members** or **Admins only**. The latter permits owners and administrators explicitly granted this service's permission. Save to apply the choice through a workspace restart. Service visibility and permissions for individual records or administrative actions are separate checks.

Configuration and personal data belong in the installed `services/` copy. Install updates through Service Store so declared data paths are preserved; editing bundled source alone does not update a running installation.

## Using the service

## What it does

- Provides a signed-in web page for generating passwords.
- Accepts a requested generation length and displays the generated result.
- Uses a bundled Markov-style transition table derived from
  36,246,515 passwords.
- Adds no external runtime dependencies beyond DodoStack itself.

The generator starts from a `<START>` token and repeatedly selects a next token
using the weighted transitions in `ai.json`. Because each selected token may
contain more than one character, the requested length controls the number of
generation steps; it is not necessarily the exact length of the returned
string.

## Installation

Bad Password Generator is a bundled service. Install **Bad Password
Generator** from the DodoStack Service Store and enable it for the workspace.

The service manifest registers it with the ID `passwordgenerator`.

## Usage

1. Sign in to DodoStack.
2. Open **Bad Password Generator** from the workspace.
3. Enter the requested number of generation steps. The default is `8`.
4. Select **Generate Password**.

## Development

The main files are:

- `app.py` — signed-in page and generation routes.
- `run.py` — weighted token selection.
- `ai.json` — bundled transition model.
- `templates/index.html` — service page.
- `static/style.css` — service styling.
- `service.json` — DodoStack service metadata.

Run it through the DodoStack host from the repository root:

```bash
.venv/bin/python server.py
```

## Security warning

Passwords produced by this service are designed to resemble weak passwords and
are intentionally unsuitable for accounts, encryption keys, tokens, or any
other real security use. Use a trusted password manager for production
passwords.
