# Contributing

Bug reports, hardware reports, and disagreements with the design are all welcome. You don't need to write code to help.

## Before you change code

The rules in section 0 of [docs/design/HANDOFF.md](docs/design/HANDOFF.md) are the point of the project. A change that weakens one is a defect, even if the tests pass. The ones that come up most:

- High-stakes answers cite a source on the box or refuse.
- No model, local or remote, calculates a medical dose.
- Protection-related questions never leave the box.
- The box ships no media.

If you think a rule is wrong, open an issue and make the case before writing the patch.

## Sending a change

1. Run `python -m pytest -q`. Some tests skip themselves when a tool or kernel feature is missing.
2. Add a test for new behavior.
3. Say what you ran it on. "Tests pass, not tried on hardware" is a fine answer.

## Hardware reports

Include the machine, processor, memory, operating system, what you ran, and what happened. Failures are as useful as successes. Remove addresses, serial numbers, and anything personal from logs before posting them.

## Content

Please don't add books, media, or model files to the repository. Test documents must be written for this project or be in the public domain.
