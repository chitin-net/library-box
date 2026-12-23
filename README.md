# Library Box

An offline library with a librarian. Library Box turns an old laptop or a Raspberry Pi into a Wi-Fi hotspot that serves books, media, and answers to every phone in range. A small open-weight model answers questions from the documents on the box, shows its sources, and refuses when it has none.

**Start with [IDEAS.md](IDEAS.md).** It explains what this is for and the principles behind it. You're welcome to take those ideas into your own project.

> **This is a prototype and it is not ready for medical use.** It has never run end to end on finished hardware, and its retrieval has been tuned only on small synthetic samples. Do not rely on it for care.

## Status

| Piece | State |
|---|---|
| Accounts, private inboxes, question queue, portal | Built and tested in software |
| Cited answers, refusals, dosing guard | Built and tested in software |
| Media library | Built and tested in software |
| Escalation to a remote model when a link appears | Built, tested against mocks |
| Wi-Fi hotspot | Written, never tested with a real radio |
| Real library and retrieval calibration | Not done. Required before any medical use |
| Satellite dish power control and power measurements | Not done |

## Try it

This starts the portal on your own machine with no model attached. You can look around, but every question returns an error until a model and an index are connected.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app:app --port 8000
```

Then open <http://localhost:8000>.

Run the tests:

```bash
.venv/bin/python -m pytest -q
```

For a real install, see [docs/install-pi5.md](docs/install-pi5.md) or [docs/install-x86.md](docs/install-x86.md). The installer targets Debian-family systems and can take over a network interface, so read the guide before you run it.

## What hardware does it need?

The goal is hardware people already have. Requirements depend on the job:

- **Running the model:** a Raspberry Pi 5 with 8 GB has been measured at about 6.5 tokens a second with the model running alone. A PC needs a processor with AVX2.
- **Serving the library only:** much less. The box can hand questions to a stronger machine nearby, or run portal-only and skip the model entirely. How old a machine can do this is an open question.

One drive to avoid: the EDILOCA EN680E NVMe SSD failed five times across two Pi 5 boards. See [docs/hardware-compat.md](docs/hardware-compat.md).

## Good places to help

- Run it on the oldest laptop you own and report what happened.
- Port the installer to Arch or Omarchy.
- Test the hotspot with a range of phones.
- Help build a starter shelf of public-domain and openly licensed works.
- Build a real index and calibrate retrieval against it.
- Reproduce the NVMe fault described in [STORAGE-FAULT-INVESTIGATION.md](STORAGE-FAULT-INVESTIGATION.md), or rule it out.

See [CONTRIBUTING.md](CONTRIBUTING.md) before sending code.

## Finding your way around

- [ARCHITECTURE.md](ARCHITECTURE.md): how the system fits together
- [docs/design/HANDOFF.md](docs/design/HANDOFF.md): the full list of safety rules, numbered I1, I2 and so on throughout the code
- [docs/design/](docs/design/): original planning documents, kept as a record. Some are out of date
- [triage-2026-08/](triage-2026-08/): raw logs from the storage investigation

## License

[MIT](LICENSE). The library content you load is yours to source and is not covered by this license. No books, media, or models are included.
