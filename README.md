# Darkflow

**Keeping quick-commerce dark stores fresh and on time through North India's winter fog.**

Every winter, dense radiation fog settles over the Indo-Gangetic plain between about 03:00 and 09:00. That is exactly when a dark store's fresh-produce truck is on the road, when the morning rush begins, and when riders log in late and drive slowly. Darkflow is the night shift's planner: at 22:00 it reads the airport weather and decides what each store should stock, when its truck should leave, how many riders to book, and it keeps checkout honest all day.

> Built solo for WeMakeDevs × AWS Winter Hacks (17–20 Dec 2026).

**Live dashboard:** https://4delpmbdxm2pbemjzi3z6skhji0ncgfq.lambda-url.ap-south-1.on.aws/

## What it does

| Piece | Decides | When |
|---|---|---|
| **Weather feed** | Fog, temperature and air quality per store, hourly | Every hour |
| **Shelf planner** | What to order for tomorrow, sold oldest-first; marks down stock that won't sell in time (Bedrock writes the offer line) | 22:00, and stock checks every hour |
| **Night truck planner** | Early truck (03:30, ₹300 extra, 2 slots per hub) or regular (04:30), per store | 22:00 plan, 03:00 recheck and lock |
| **Rider dispatch** | Extra rider hours where fog already seen will slow trips past what the roster can carry; pairs nearby orders at busy hours | 22:00 |
| **Safe checkout** | Holds stock while the customer pays (up to 10 minutes), so nobody buys an item that isn't on the shelf | Every order |

## Results: last winter, replayed on real airport fog

1 Dec 2025 – 31 Jan 2026, **150 dark stores in 6 cities, 9,030 store-days**, run on AWS (Step Functions Map over Lambda). Fog comes from the airports' half-hourly METAR reports; Darkflow only sees what had been observed by 22:00 and 03:00, and is scored against what the airport measured afterwards.

| | Cash saved | Orders kept |
|---|---|---|
| Shelf planner | ₹40.9 lakh | 57,384 |
| Night truck planner | ₹2.7 lakh | 5,927 |
| Rider dispatch | ₹14.6 lakh | 62,603 |
| Safe checkout | ₹22.5 lakh | 53,054 |
| **Total** | **₹80.6 lakh** | **1.79 lakh** |

That is ₹893 per store per day: 0.8% of sales and 4.7% of gross margin. With harsher assumptions (a smaller stale-stock hit, fewer refunds, no phantom stock) it is **₹57.9 lakh**. Customer goodwill (₹1.18 crore) is reported separately and is not in the total.

**Honest reading:** most of the saving is everyday work that pays fog or no fog: the shelf planner and safe checkout are 79% of the total, and an ordinary clear day saves about as much as the average day. Fog adds on top, mostly through rider dispatch. The night truck planner is the smallest piece, and it only matters where stores are far from their hub, which in this winter means Delhi NCR.

### Where it was wrong

- **Calling fog at 22:00:** 91 of 103 fog nights called, against 58 for "same as last night". 81 false alarms.
- **Early trucks:** 541 runs, 341 where the fog never came. Each cost ₹300; the planner still ends the winter ahead.
- **Stale mornings:** in thick fog even the 03:30 truck spends too long out of the cold chain, so Darkflow mostly shrinks the stale-stock hit rather than removing it. The dashboard shows the hit with and without Darkflow, and why each remaining stale morning happened (no warning at 22:00, no early dock slot left, or the early truck still too slow).
- **Fewer false alarms would lose money.** The same winter with the fog rule off / stricter / ours / looser saves ₹74.4 / ₹78.3 / ₹80.6 / ₹82.3 lakh. A missed fog costs a stale morning, worth far more than a ₹300 false alarm. We kept the rule chosen before the run: picking the best one afterwards would flatter the result.

### What we can't claim

- It is a simulation on real weather, not a measurement in real stores. Customers, shelves and riders are simulated with the assumptions in [`data/config.json`](data/config.json); the dashboard lists every one.
- **Phantom stock at 1% is a guess**: we found no public figure for Indian dark stores. The harsher run sets it to zero.
- One winter, six cities: only airports that report through the night can be scored. 270 store-days were skipped for missing reports.
- Pieces are priced in a fixed order (shelf, trucks, riders, checkout); a different order would split the same total differently.

## How it runs on AWS

```
EventBridge Scheduler ─ hourly ─▶ WeatherFetcher ──▶ DynamoDB (weather)
                      ─ 22:00 ─▶ Step Functions: darkflow-night-plan
                                   PlanLoads ▶ PlanDepartures ▶ PlanRiders
                                   ▶ wait until 03:00 ▶ RecheckFogAndLock ▶ ExpectedSavings
                                   ▶ Map: each truck waits, departs, arrives, inwards stock
API Gateway (IAM auth) ─▶ CheckoutApi ─▶ DynamoDB transactions; SQS delay ─▶ HoldRelease
EventBridge (at-risk stock) ─▶ MarkdownAction ─▶ Amazon Bedrock (offer copy)
Step Functions: darkflow-winter-backtest
   Prepare ▶ Map: fetch each city's fog ▶ Map: replay every chunk of stores ▶ Summarise ▶ S3
Dashboard: private S3 bucket ─▶ Lambda function URL; map tiles from Amazon Location
```

- **15 Lambda functions** (Python 3.14, arm64), **3 Step Functions workflows**, 12 DynamoDB tables, EventBridge Scheduler and an event bus, SQS, API Gateway, Amazon Location (routes and map tiles), Amazon Bedrock, S3.
- All infrastructure is AWS CDK in Python: [`infra/`](infra).
- Business logic is plain Python with no AWS imports in [`src/core/`](src/core), unit-tested; Lambda handlers in [`src/handlers/`](src/handlers) are thin.
- The dashboard is served by a Lambda function URL because new AWS accounts need verification before they can create CloudFront distributions. CloudFront is already in the code: `cdk deploy --all -c cloudfront=true`.

## Repo layout

```
app.py, infra/   AWS CDK app: Darkflow-Data (tables, results bucket) + Darkflow-App (everything else)
src/core/        business logic: forecasting, FEFO stock, trucks, riders, checkout, the twin-day simulator, the backtest
src/handlers/    Lambda handlers
dashboard/       the web page (MapLibre + Three.js, no build step)
data/            seed stores, SKUs and every assumption (config.json)
scripts/         operator commands: seed, night plan, full-day check, load test, backtest
tests/           pytest
```

## Running it

From Linux or WSL2, with an AWS CLI profile (here `hack`) in `ap-south-1`, Python 3.14 and Node (for the CDK CLI):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
export AWS_PROFILE=hack
cdk bootstrap                         # once per account and region
cdk deploy --all
python -m scripts.seed                # stores, SKUs, config, opening stock, riders
python -m scripts.night_plan demo     # tonight's plan, compressed to ~10 minutes
python -m scripts.backtest run        # last winter on 150 stores, ~15-25 minutes
```

After changing anything in `data/config.json`, run `python -m scripts.seed --only config`: `cdk deploy` ships code, not configuration.

## Data sources and credits

- Airport weather reports (METAR): [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) ASOS archive.
- Forecasts and air quality: [Open-Meteo](https://open-meteo.com/) (CC BY 4.0).
- Fog categories: India Meteorological Department visibility thresholds.
- Store locations, SKUs, prices and every multiplier in `data/` are illustrative assumptions, not real operator data.

## AI tools used

- Claude Code (Claude Opus): design discussion, code generation and review, under my direction; I made the product decisions.
