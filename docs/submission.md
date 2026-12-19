# Submission form answers

Copy each section into its field. Fields marked **(you)** only you can fill.

---

## Part 1: Team details

| Field | Answer |
|---|---|
| Team leader's WeMakeDevs username | **(you)**: from wemakedevs.org/home |
| Team leader's GitHub | https://github.com/Sarvajithh |
| Team leader's LinkedIn | **(you)** |
| Team leader's resume | **(you)**: a public Google Drive link. Needed for the Amazon Fast Track interviews, so worth adding. |
| Other team members | Leave blank (solo). |

---

## Part 2: Project details

**Project title**

```
Darkflow: dark stores through the winter fog, planned the night before on AWS
```

**GitHub link to project**

```
https://github.com/Sarvajithh/darkflow
```

Before submitting, check that the repo is public and that every change is pushed.

**Deployed link to project**

```
https://4delpmbdxm2pbemjzi3z6skhji0ncgfq.lambda-url.ap-south-1.on.aws/
```

**YouTube video demo link**

**(you)**: upload `video/darkflow-final.mp4` as unlisted or public, then paste the link here.

---

### What does your project do?

```
Every winter, dense fog settles over North India between roughly 3 and 9 in the morning. That is exactly when a quick-commerce dark store (the small warehouses behind 10-minute grocery delivery) has its fresh-food truck on the road, when the morning rush starts, and when delivery riders log in late and ride slowly. A fog morning leaks money four ways:

1. Stale stock: the night truck crawls through fog and arrives late, so milk and bread sit out of the cold chain and sell worse all day.
2. Empty shelves: people stay home and order more, so the items they want run out first.
3. Late riders: fewer riders log in and every trip is slower, so orders arrive late and some get cancelled.
4. Phantom stock: under pressure, the app sells the last unit twice and one customer gets a refund.

Darkflow is the night shift's planner. At 22:00 it reads the fog forecast and the airport weather and makes the next morning's plan; at 03:00 it looks again and locks it. It has five parts:

- Weather feed: turns visibility into the India Meteorological Department's fog bands (shallow, moderate, dense, very dense). Each band changes demand, trip time and how many riders show up (in very dense fog, under 50 m, trips take 1.9x longer and fewer than half the riders log in).
- Shelf planner: forecasts demand per item and hour with the fog built in, then orders using the newsvendor rule: stock up to the quantile where the cost of running out balances the cost of a leftover, so short-life milk is stocked more carefully than biscuits. Stock is sold oldest-expiry first. If a batch won't sell in time it is marked down (15/25/40%) and Amazon Bedrock writes a one-line bundle offer.
- Night truck planner: for every store, chooses between an early truck (03:30, Rs 300 extra, 2 dock slots per hub) and the regular 04:30 truck, by pricing both on the same 500 simulated fog mornings. The 03:00 recheck can cancel an early truck, never add one.
- Rider dispatch: a late order costs about Rs 40.6 (cancellations plus apology coupons). Darkflow books an extra rider hour (Rs 60) only when that hour saves more than it costs, so in the very worst fog it books no one, because riders are too slow to earn their incentive.
- Safe checkout: holds stock in one DynamoDB transaction while the customer pays (10 minutes), and releases unpaid holds automatically, so two customers can never buy the same last loaf.

Does it work? We replayed last winter (1 Dec 2025 to 31 Jan 2026) on AWS: 150 dark stores in 6 cities, 9,030 store-days, with real airport fog reports. Each store-day is played twice on the same customers and the same fog, once without Darkflow and once with it, and Darkflow only sees what had been observed by 22:00 and 03:00.

Results, cash only:
- Rs 80.6 lakh saved over the winter: shelf planner Rs 40.9 lakh, safe checkout Rs 22.5 lakh, rider dispatch Rs 14.6 lakh, night truck planner Rs 2.7 lakh. That is 1.79 lakh orders kept and 4.7% of gross margin (Rs 893 per store per day).
- With harsher assumptions (a smaller stale-stock hit and no phantom stock): Rs 57.9 lakh.
- Customer goodwill (Rs 1.18 crore) is shown separately and not counted.

Where it was wrong, shown on the dashboard rather than hidden:
- The 22:00 fog call caught 91 of 103 fog nights (versus 58 for "same as last night"), but raised 81 false alarms.
- 541 early trucks ran and only 200 were needed. In January the truck planner lost Rs 0.7 lakh.
- Safe checkout's saving rests on a guess (1% of orders sold from stock that isn't there): we found no public figure, and we say so.
- Every business number (order value, margin, refund rates and so on) is an illustrative assumption, listed with its source in the repo and on the dashboard. The fog is real.

The live dashboard lets you replay any featured store-day side by side in 3D (with and without Darkflow), see the winter by city and by month, see where it was wrong, and read every assumption.

Who it is for: quick-commerce operators in fog-prone North Indian cities, such as Delhi NCR, Lucknow, Amritsar, Jaipur, Patna and Varanasi.

Links:
- Dashboard: https://4delpmbdxm2pbemjzi3z6skhji0ncgfq.lambda-url.ap-south-1.on.aws/
- Code: https://github.com/Sarvajithh/darkflow
```

---

### How did you use AWS in your project?

```
Darkflow is fully serverless on AWS (ap-south-1). Nothing runs while nothing is happening: the night plan spends its five-hour wait in a Step Functions Wait state, not on a server.

AWS open source
- AWS CDK (Python): all infrastructure is code, in two stacks. Darkflow-Data has 12 DynamoDB tables and the results bucket; Darkflow-App has everything else. We used the L2 constructs, the grant_* methods for least-privilege IAM, and a custom resource (AwsCustomResource) to read the Amazon Location API key.
- CDK assertions library: unit tests on the synthesised CloudFormation template, alongside 112 pytest tests in total.
- boto3 / botocore (AWS SDK for Python): every Lambda handler and every operator script.
- AWS CLI: deploying, seeding, starting workflows and checking results.

AWS services
- AWS Lambda: 15 functions, Python 3.14 on arm64 (Graviton). The business logic is plain Python with no AWS imports; the handlers are thin.
- AWS Step Functions (3 workflows):
  - darkflow-night-plan: plan stock, trucks and riders at 22:00, wait until 03:00, recheck the fog and lock, then a Map state where each truck waits, departs and books its stock in, in parallel.
  - order-flow: every order is its own execution, sleeping in Wait states until the moment to call the rider, pick, and deliver.
  - darkflow-winter-backtest: fetch each city's fog (a Map of 3 at a time), then replay 85 chunks of stores (a Map of 8 at a time), then summarise to S3.
- Amazon EventBridge Scheduler: 5 schedules. The night plan runs at 22:00 Asia/Kolkata, using native time zones. Weather runs hourly, the at-risk stock scan hourly, orders every 5 minutes, and a backup sweep for stale holds every 15 minutes.
- Amazon EventBridge (custom bus): a "batch.at_risk" event triggers the markdown Lambda.
- Amazon DynamoDB: 12 tables (stock, batches, orders, riders, trucks, checkouts, weather, ledger and more). Checkout uses TransactWriteItems with an idempotency key; the per-item cancellation reasons tell "sold out" apart from "duplicate request".
- Amazon SQS: an unpaid checkout hold is released by a delayed message (up to 900 s), with a dead-letter queue after 5 failed tries.
- Amazon API Gateway (HTTP API, IAM auth): the checkout API, signed with SigV4, so there is no public button that triggers real AWS runs.
- Amazon Location Service: a route matrix in Scooter mode gives rider-to-store trip times (falling back to 18 km/h if the call fails), and serves the dashboard's map tiles.
- Amazon Bedrock: Claude Haiku through the Converse API writes only the one-line bundle offer for marked-down stock. The markdown itself is computed, and still applies if Bedrock fails.
- Amazon S3: backtest results and the dashboard files, in a private bucket.
- Lambda function URL: serves the dashboard from the private bucket. CloudFront is already in the CDK behind a switch (-c cloudfront=true) and was blocked only by new-account verification.
- AWS IAM: least-privilege roles generated by the CDK grants.
```

---

### Team leader's contributions

```
Solo project: I did everything, from idea to deployment.

- Problem and design: picked the problem (winter fog and quick-commerce dark stores), split it into the four leaks, and made the key product decisions: plan at 22:00 and recheck at 03:00; report cash only, with goodwill separate; never tune the fog rule on the winter we test on; show where Darkflow was wrong next to the savings; and flag guessed numbers as guesses.
- Built the five parts (weather feed, shelf planner, night truck planner, rider dispatch, safe checkout) as plain, unit-tested Python, with thin Lambda handlers.
- Infrastructure: all of it in AWS CDK (Python), with 15 Lambdas, 3 Step Functions workflows, 12 DynamoDB tables, EventBridge Scheduler and bus, SQS, API Gateway, Amazon Location, Bedrock and S3, deployed to ap-south-1.
- Backtest: replayed last winter on AWS with real airport fog: 150 stores, 9,030 store-days, 85 parallel chunks.
- Dashboard: a static web page (MapLibre and Three.js) with a side-by-side 3D replay of a store's day, the winter's results, the mistakes, and every assumption.
- Demo video: slides, the 3D replay and the voiceover.

AI tools used:
- Claude Code (Anthropic's Claude Opus models), used throughout for design discussion, code generation, code review, debugging, and building the video slides, under my direction. I made the product and design decisions and reviewed the work.
- faster-whisper (OpenAI's open-source Whisper model, run locally), used only to time the video's slide changes to my voiceover.
- Canva, to assemble the video deck from our own slide images. The slides themselves are our own design, not Canva AI.
```

---

## Part 3: Feedback

### What you didn't like about the AWS services you used

```
- New-account verification blocked us twice, with no warning beforehand. Creating a CloudFront distribution failed during deploy, and Amazon Bedrock's Converse call returned AccessDeniedException ("Your account is currently being verified"). Neither error appears until you try, so a hackathon team finds out on deploy day. We switched the dashboard to a Lambda function URL and kept CloudFront behind a CDK switch. It would help if the console listed which services a new account can't use yet, and how long verification takes.
- The Bedrock AccessDeniedException looks like an IAM error, but it isn't one. A distinct error code for "account not verified" would save time spent debugging IAM policies.
- Bedrock cross-region inference profiles: IAM needs permission on both the inference-profile ARN and the underlying foundation-model ARN in every region the profile may route to. This is easy to get wrong.
- Amazon Location API keys: CloudFormation can't return a key's value, so the CDK needed an AwsCustomResource calling ListKeys/DescribeKey just to hand the key to the web page.
- Step Functions' 256 KB payload limit forced the backtest to pass results through S3 between steps. The distributed Map helps, but for small fan-outs the limit shapes your design more than it should.
- SQS message delays stop at 15 minutes, which caps how long a delayed message can hold a checkout. Anything longer needs EventBridge Scheduler one-time schedules or a sweep, which we added as a backup.
- CDK and configuration: cdk deploy ships code but not configuration stored in DynamoDB, so after changing a setting you must remember to re-seed it. That's our design, but a first-class pattern for deploy-time config data would help.
- IAM Identity Center (SSO) tokens expired mid-task during long sessions, interrupting deploys and backtests.
```

### What you liked about the AWS services you used

```
- Step Functions Wait states: the night plan sleeps from 22:00 to 03:00 and costs nothing while it waits, and each order sleeps until its rider should be called. Exact, free timers with no servers or cron tricks. The execution graph made debugging easy: when one city's fog download failed, we saw exactly which Map iteration failed (Varanasi) and why.
- Step Functions Map state with max_concurrency: replaying a whole winter as 85 chunks, 8 at a time, was a few lines of CDK.
- EventBridge Scheduler's native time zones: "22:00 Asia/Kolkata" is the whole schedule, with no UTC arithmetic.
- DynamoDB transactions: TransactWriteItems with condition expressions gave us a safe checkout in one call, and the per-item CancellationReasons tell "sold out" apart from "duplicate request".
- AWS CDK grants: table.grant_read_write_data(fn) gives each Lambda least-privilege access without hand-written IAM policies. Plus the assertions library for testing the template.
- Amazon Location Service: a whole rider-to-store route matrix in one call, with a Scooter travel mode, which suits Indian delivery riders.
- Amazon Bedrock Converse API: one request shape across models, and easy to keep optional. If Bedrock fails, the markdown still applies.
- Lambda on arm64 with Python 3.14: fast deploys and cheap runs. The whole 9,030 store-day backtest runs in about 15 to 25 minutes.
- SQS delay queues with a dead-letter queue: a simple, reliable way to release unpaid holds after exactly the hold time.
```
