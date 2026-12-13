# Ferus Vehicle Diagnostics — MCP server

[![CI](https://github.com/FrancescoLeonti/mcp-vehicle-diagnostics/actions/workflows/ci.yml/badge.svg)](https://github.com/FrancescoLeonti/mcp-vehicle-diagnostics/actions/workflows/ci.yml)

An MCP server that lets an AI assistant inspect, repair, promote and sell vehicles of a
fictional car brand. MCP (Model Context Protocol) is a standard way to give an AI assistant
functions it can call, named *tools*.

> **Invented data, no affiliation.** The brand Ferus, its models, vehicles, people and dealers
> do not exist. The project is not connected to any real manufacturer.

**Status:** version 0.1.0, a demonstration project on simulated data. See [Limitations](#limitations).

## What it does

1. Each vehicle has 16 measured parameters in four areas: powertrain, electrical, chassis, ADAS.
2. The server gives each area a traffic light: GREEN, YELLOW or RED.
3. The assistant can look for similar past cases and record repairs. New measured values are saved
   only after the person confirms them.
4. A vehicle moves from FAIL to PASS only if no area is RED. A GREEN reading too close to its
   limit, given the measurement error, is measured again, up to 3 readings in all. If an area is YELLOW, or
   the doubt remains, the server asks the person to confirm, through a form shown by their MCP
   client. A healthy vehicle is never blocked by a doubt.
5. A vehicle that passed can be sold, once.

## Example

> **You:** What is wrong with vehicle WDL553JM, and what fixed similar cases?

The assistant calls `get_area_breakdown` and `find_similar_cases`. The server returns (shortened):

```text
electrical                  RED    battery_voltage_v=11.77, battery_soh_pct=51
powertrain, chassis, adas   GREEN

XVX595DK   similarity 0.99   Replace battery
BEG620VW   similarity 0.98   Replace battery
```

## Tools and resources

The server offers 23 tools, 5 resources, 1 resource template and 3 prompts.

| Group | What it offers | Examples |
|---|---|---|
| Diagnostics | Read values and traffic lights, check the measurement uncertainty, find similar past cases, compare vehicles, see what changed | `get_area_breakdown`, `check_conformity`, `find_similar_cases`, `get_change_history` |
| Repairs | Record repairs and new measurements, move a vehicle from FAIL to PASS, write reports and notes | `log_intervention`, `update_diagnostic_parameters`, `confirm_repair_and_promote` |
| Sales and statistics | Sell a vehicle; show revenue, customers, pass rate and common failures | `register_sale`, `sales_summary`, `fleet_stats` |
| Resources | Read-only data: thresholds, nominal values, vehicle lists, notes | `diagnostics://config/thresholds` |
| Prompts | Ready-made requests: full diagnosis, fleet report, comparison of two vehicles | `complete_diagnosis` |

Every tool, with its arguments: [docs/tools.md](docs/tools.md).

## How it works

<img src="docs/figures/how-it-works.png" width="310" align="left" hspace="20" alt="Diagram. 1: the person asks the AI assistant in plain words. 2: the assistant calls a tool of the Ferus MCP server. 3: the server reads and saves the vehicle data. 4: it returns the result to the assistant. 5: the assistant answers. Only if needed, the server asks the person to confirm.">

- The assistant turns a request into tool calls. The server does the checks and the calculations,
  and returns the result.
- Every request is checked first: it must come from this computer. If `MCP_AUTH_TOKEN` is set, the
  client must also sign in once on a consent page.
- The tools read and write the working copy of the data; the resources only read it.
- The dotted arrow is a form shown by the client: the person confirms new measured values, repeat
  readings and doubtful promotions before they are saved (MCP elicitation).
- A repair report can also be drafted by the client's own model (MCP sampling).

<br clear="all">

## Design choices

- **The person confirms, not the model.** Confirmation was first a tool argument, which the model
  could set by itself. Now it is a form the client shows to the person.
- **Similarity looks at how far a value is outside its GREEN band.** With the first method nearly
  every pair of cases scored above 0.85, so the score separated nothing.
- **A doubtful GREEN value is measured again.** One reading can be GREEN only by measurement error.
  The person decides only if the doubt remains.

## Results

Measured on simulated vehicles; each script regenerates its numbers.

- **Similar-case search:** the closest past case has the same root cause 98–100% of the time,
  against 80% for the first method on mild faults with a small history
  ([evaluation](docs/similarity-evaluation.md)).
- **Measurement uncertainty:** near the limits, YELLOW parts that pass without the person drop
  from 6.7% to 0.6%. No healthy vehicle was blocked and no faulty one passed
  ([evaluation](docs/conformity-evaluation.md)).

## Quick start

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/FrancescoLeonti/mcp-vehicle-diagnostics.git
cd mcp-vehicle-diagnostics
uv sync
cp .env.example .env
uv run mcp-server -v
curl http://localhost:8001/health
```

Before starting the server, open `.env` and choose a password for `MCP_AUTH_TOKEN`. The server keeps
its terminal busy: run `curl` in a second one. In the Windows Command Prompt, use `copy` instead of
`cp`; in PowerShell, use `curl.exe` instead of `curl`.

The server accepts connections from this computer only, and it is meant to be used from it: see
[Limitations](#limitations).

To connect a client, use the address `http://localhost:8001/mcp` ([.mcp.json](.mcp.json) is an example).
With Claude Code:

```bash
claude mcp add --transport http ferus-diagnostics http://localhost:8001/mcp
```

If you set a password, type the command `/mcp` inside Claude Code, choose `ferus-diagnostics` and
authenticate: the consent page opens in the browser.

Then follow the [walkthrough](docs/walkthrough.md).

## Data

- `data/seed/` holds the starting data. The server never writes there.
- `data/work/` is a copy made at the first start. All the tools read and write here. Git ignores it.

```bash
uv run mcp-server --reset-data                     # start again from the starting data
uv run python scripts/generate_dataset.py          # write the starting data again
uv run python scripts/generate_dataset.py --check  # check that it matches the script
```

The random seed is fixed, so the script always writes the same files. Formats, thresholds and
simulated faults are in [docs/data.md](docs/data.md).

## Settings

| Variable | Default | Purpose |
|---|---|---|
| `MCP_AUTH_TOKEN` | not set | Password of the consent page. If it is not set, there is no authentication |
| `MCP_PORT` | `8001` | HTTP port; `--port` overrides it |
| `MCP_OAUTH_STATE_PATH` | `credentials/oauth_state.json` | Where the authentication state is saved |

## Project structure

```
vehicle_diagnostics/   server, command line entry point, consent pages
scripts/               dataset generator, the two evaluations
data/seed/             starting data
docs/                  tools, data, walkthrough, evaluations with their figures
tests/                 automatic tests
.github/workflows/     continuous integration
```

## Tests

```bash
uv run pytest                 # tests, on a temporary copy of the starting data
uv run ruff check .           # lint
uv run ruff format --check .  # formatting
uv run mypy                   # types
```

The tests record the current behaviour: an intended change shows up as a changed test. Continuous
integration runs all of these on Linux and Windows with Python 3.12, and on Linux with Python 3.14.

## Limitations

- **One computer only.** With `MCP_AUTH_TOKEN` set, the sign-in links point to `http://localhost:<port>`,
  and the MCP library accepts plain HTTP sign-in addresses only for this computer. Requests whose
  `Host` or `Origin` header is not this computer are refused, with or without a password, so a page
  of another website cannot use the browser to reach the server.
- **Simulated faults.** Fault ranges are plausible, not measured on real cars.
- **Similarity search measured on simulated faults only.** On faults of known cause the closest case has the
  same cause 98–100% of the time ([evaluation](docs/similarity-evaluation.md)); real faults will do worse.
- **Measurement uncertainties not measured.** `check_conformity` and the promotion derive them from the
  thresholds with the 4:1 rule used in metrology ([evaluation](docs/conformity-evaluation.md)); real
  instruments need calibration.
- **Tried with one real client: Claude Code in the terminal.** Every tool works, the consent page included.
  The confirmation form appears, and each answer reaches the server: yes, no, and accepted without
  ticking the box.
- **Human confirmation needs MCP elicitation.** New measured values, repeat readings and promotions with
  YELLOW or uncertain values are confirmed in a form the client shows to the person. The Claude Code panel
  in VS Code does not show the form and answers in the person's place: the server saves nothing and says
  so. With a client that cannot show the form, none of these actions can be done.
- **The change log names the program, not the person.** Every saved change leaves a line with the values
  before and after ([format](docs/data.md#change-log)), but the password is the same for everyone and the
  program's name is the one it declares. The log is a file: who can use this computer can edit it.
- **No report written by the client's model with Claude Code.** Claude Code does not support MCP sampling,
  so `generate_repair_report` with `use_sampling` returns the template report with a note saying why.
  Sampling is tested only with the test client.

## How I used AI

The project was already complete as my course work. For version 0.1.0 I improved it
with the help of an AI assistant (Claude Code, by Anthropic) for writing and reviewing
code and text. The original design, the choices behind every improvement and their
reasons are my own.

This section covers every commit, so the commit messages do not repeat it.

## License

Code: [MIT](LICENSE). The data is generated by this project and has the same license.
