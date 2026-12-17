# Darkflow

**Keeping dark stores fresh through winter fog.**

Darkflow plans the night before for quick-commerce dark stores in Delhi NCR. It reads winter fog, cold and air quality, then decides:
1. when trucks leave the hub,
2. what each store stocks and sells first,
3. when riders get called.

The goal is to waste less perishable stock and keep deliveries on time, even on the foggiest nights.

> Built for WeMakeDevs × AWS Winter Hacks (17–20 Dec 2026). Work in progress.

## Status

- [x] Phase 0: foundation (tables, seed data, live weather)
- [ ] Act 2: the Shelf (forecast, FEFO, at-risk markdowns)
- [ ] Act 1: the Night Plan (fog-aware dispatch, hub allocation)
- [ ] Act 3: the Doorstep (rider supply, pick-to-rider sync)
- [ ] Trustworthy stock (checkout transactions)

## Repo layout

```
app.py, infra/   AWS CDK app (Python): DataStack (tables) + AppStack (Lambdas, schedules)
src/core/        plain Python business logic, no AWS imports, unit-tested
src/handlers/    thin Lambda handlers around core/
data/            seed data: hub, stores, SKUs, config (all values are assumptions)
scripts/         one-off scripts (seeding)
tests/           pytest
```

## Running it

Everything runs from WSL2 Ubuntu, with an AWS CLI profile named `hack` in `ap-south-1`.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
export AWS_PROFILE=hack
cdk bootstrap          # one time per account/region
cdk deploy --all
python -m scripts.seed
```

## Data sources and credits

- Weather and air quality: [Open-Meteo](https://open-meteo.com/) (CC BY 4.0)
- Store locations, SKUs, prices and every multiplier in `data/` are illustrative assumptions, not real operator data.

## AI tools used

- Claude Code (Claude Opus): design discussion and code generation, reviewed by me.
