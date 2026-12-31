# CFactory

**Keeps the board and sends each card to planning, coding and testing in the other services.**

[Docs](https://cfactory.freundcloud.com/) · [Service page](https://factory.freundcloud.com/cfactory/) · [Get started](https://factory.freundcloud.com/run-locally/)

<img src="https://factory.freundcloud.com/assets/showcase/cfactory-board.webp" alt="The CFactory planning board with a blocked card that shows its three stages" width="880">

<sub>From the run of 30 December 2026: the card at the end, blocked in the test stage.</sub>

**In:** cards you create or import from an issue tracker, and the progress the other services report.<br>
**Out:** a board with the state of each card, its stage attempts, the tokens it used and the actions you can take.<br>
**A person decides:** what **Needs you** shows, such as approving a plan, or recovering a failed task. The copilot only prepares an action; a person confirms it.

## Part of Factory

[Factory](https://factory.freundcloud.com/) is an open, self-hosted pipeline that takes a card on a board through a
reviewed plan, code and independently run tests, with a person approving at the gates.
[One run](https://factory.freundcloud.com/one-run/) follows a real card from start to end, with what worked and what did
not.

| Service | Its job |
|---|---|
| [PFactory](https://github.com/olafkfreund/PFactory) | Plans. Turns a brief into a plan with tasks, reviews it and waits for a person to approve. |
| [AIFactory](https://github.com/olafkfreund/AIFactory) | Codes. Builds the approved plan on its own branch and can open a pull request. |
| [TFactory](https://github.com/olafkfreund/TFactory) | Tests. Writes and runs its own tests against the build, apart from the coder. |
| **CFactory** | The cockpit. A board of cards; each card shows its plan, code and test stage. |
| [RFactory](https://github.com/olafkfreund/RFactory) | The voice way in. A bot that joins team calls and runs standups from the board. |

## Run it

```bash
nix develop
just bootstrap && just ui-install
just run    # API on :3111, on every network interface; use it only on a network you trust
just ui     # cockpit on http://localhost:3110, in a second shell
```

[Get started](https://factory.freundcloud.com/run-locally/) shows how to connect the other services and how to listen on
this machine only.

See the [architecture docs](docs/architecture.md) and the [environment reference](docs/dev/environment-reference.md) for details, or the live cockpit docs at <https://cfactory.freundcloud.com>.
