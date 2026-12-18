from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack, TimeZone
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as apigw_auth
from aws_cdk import aws_apigatewayv2_integrations as apigw_int
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as event_targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as event_sources
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

from infra.data_stack import DataStack
from infra.names import PREFIX, TABLES
from infra.web import Website

# Claude Haiku through the India cross-region inference profile (routes within Indian regions).
OFFER_MODEL_ID = "in.anthropic.claude-haiku-5-5"
OFFER_FOUNDATION_MODEL = "anthropic.claude-haiku-5-5"


class AppStack(Stack):
    """Lambdas, schedules, the event bus. Grows phase by phase."""

    def __init__(self, scope: Construct, construct_id: str, *, data: DataStack, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.data = data

        self.bus = events.EventBus(self, "Bus", event_bus_name=f"{PREFIX}-bus")
        # Every function gets every table name; what it may actually touch is set by the grants below.
        self.common_env = {f"{k.upper()}_TABLE": getattr(data, k).table_name for k in TABLES}
        self.common_env["BUS_NAME"] = self.bus.event_bus_name
        # Safe checkout's release timer: each hold sends itself a message delayed by the hold time.
        self.release_queue = sqs.Queue(
            self, "HoldReleaseQueue",
            queue_name=f"{PREFIX}-hold-release",
            visibility_timeout=Duration.minutes(6),  # >= 6x the release function's timeout, as AWS advises
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=5, queue=sqs.Queue(self, "HoldReleaseDLQ", queue_name=f"{PREFIX}-hold-release-dlq")),
        )
        self.common_env["RELEASE_QUEUE_URL"] = self.release_queue.queue_url

        # ---------------------------------------------------------------- Phase 0: weather
        weather_fn = self.python_fn("WeatherFetcher", "handlers.weather_fetcher.handler")
        data.stores.grant_read_data(weather_fn)
        data.config.grant_read_data(weather_fn)
        data.weather.grant_write_data(weather_fn)
        scheduler.Schedule(
            self, "WeatherHourly",
            description="Refresh fog, temperature and air-quality forecasts every hour",
            schedule=scheduler.ScheduleExpression.rate(Duration.hours(1)),
            target=targets.LambdaInvoke(weather_fn),
        )

        # ---------------------------------------------------------------- Act 2: the Shelf
        planner_fn = self.python_fn("ReplenishmentPlanner", "handlers.replenishment_planner.handler",
                                    timeout=Duration.minutes(2), memory=512)
        for t in (data.stores, data.skus, data.config, data.batches, data.weather):
            t.grant_read_data(planner_fn)
        data.trucks.grant_write_data(planner_fn)  # runs inside the night-plan workflow (below)

        ops_fn = self.python_fn("InventoryOps", "handlers.inventory_ops.handler")
        data.skus.grant_read_data(ops_fn)
        data.batches.grant_read_write_data(ops_fn)
        data.stock.grant_read_write_data(ops_fn)

        scanner_fn = self.python_fn("AtRiskScanner", "handlers.at_risk_scanner.handler",
                                    timeout=Duration.minutes(5), memory=512)
        for t in (data.stores, data.skus, data.config, data.weather):
            t.grant_read_data(scanner_fn)
        data.batches.grant_read_write_data(scanner_fn)
        data.stock.grant_read_write_data(scanner_fn)
        data.ledger.grant_write_data(scanner_fn)
        self.bus.grant_put_events_to(scanner_fn)
        scheduler.Schedule(
            self, "AtRiskHourly",
            description="Write off expired stock and flag stock that will not sell in time",
            schedule=scheduler.ScheduleExpression.rate(Duration.hours(1)),
            target=targets.LambdaInvoke(scanner_fn),
        )

        markdown_fn = self.python_fn("MarkdownAction", "handlers.markdown_action.handler",
                                     extra_env={"OFFER_MODEL_ID": OFFER_MODEL_ID})
        for t in (data.skus, data.config):
            t.grant_read_data(markdown_fn)
        data.stock.grant_read_write_data(markdown_fn)
        data.ledger.grant_write_data(markdown_fn)
        # An inference profile needs permission on the profile AND on the model in each region it routes to.
        markdown_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=[
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{OFFER_MODEL_ID}",
                f"arn:aws:bedrock:*::foundation-model/{OFFER_FOUNDATION_MODEL}",
            ],
        ))
        events.Rule(
            self, "AtRiskToMarkdown",
            event_bus=self.bus,
            event_pattern=events.EventPattern(source=["darkflow.shelf"], detail_type=["batch.at_risk"]),
            targets=[event_targets.LambdaFunction(markdown_fn)],
        )

        # ---------------------------------------------------------------- Act 3: the Doorstep
        flow_fn = self.python_fn("OrderFlow", "handlers.order_flow.handler", memory=512)
        for t in (data.stores, data.skus, data.config, data.weather):
            t.grant_read_data(flow_fn)
        for t in (data.orders, data.riders, data.batches, data.stock):
            t.grant_read_write_data(flow_fn)
        data.ledger.grant_write_data(flow_fn)
        self.grant_routes(flow_fn)
        self.order_flow = self.order_state_machine(flow_fn)

        gen_fn = self.python_fn("OrderGenerator", "handlers.order_generator.handler",
                                extra_env={"ORDER_FLOW_ARN": self.order_flow.state_machine_arn})
        for t in (data.stores, data.skus, data.config, data.weather):
            t.grant_read_data(gen_fn)
        data.stock.grant_read_write_data(gen_fn)
        data.checkouts.grant_read_write_data(gen_fn)
        self.release_queue.grant_send_messages(gen_fn)
        data.orders.grant_write_data(gen_fn)
        self.order_flow.grant_start_execution(gen_fn)
        scheduler.Schedule(
            self, "OrdersEvery5Min",
            description="Simulated customers; the handler exits at once unless enabled in config",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(5)),
            target=targets.LambdaInvoke(gen_fn),
        )

        rider_plan_fn = self.python_fn("RiderPlanner", "handlers.rider_planner.handler",
                                       timeout=Duration.minutes(2))
        for t in (data.stores, data.skus, data.config, data.weather, data.riders):
            t.grant_read_data(rider_plan_fn)
        data.shiftplans.grant_write_data(rider_plan_fn)  # runs inside the night-plan workflow (below)

        # ---------------------------------------------------------------- Act 1: the Night Plan
        truck_plan_fn = self.python_fn("TruckPlanner", "handlers.truck_planner.handler",
                                       timeout=Duration.minutes(2), memory=512)
        for t in (data.stores, data.skus, data.config, data.batches, data.weather):
            t.grant_read_data(truck_plan_fn)
        data.trucks.grant_read_write_data(truck_plan_fn)
        data.ledger.grant_write_data(truck_plan_fn)

        truck_run_fn = self.python_fn("TruckRun", "handlers.truck_run.handler")
        data.skus.grant_read_data(truck_run_fn)
        for t in (data.trucks, data.batches, data.stock):
            t.grant_read_write_data(truck_run_fn)
        data.ledger.grant_write_data(truck_run_fn)

        # ---------------------------------------------------------------- The dashboard
        web = Website(self, "Dashboard", make_fn=lambda name, handler, env: self.python_fn(
            name, handler, timeout=Duration.seconds(10), extra_env=env))

        # ---------------------------------------------------------------- What it saved (runs inside the night plan, once the trucks are locked)
        savings_fn = self.python_fn("DaySavings", "handlers.day_savings.handler",
                                    timeout=Duration.minutes(5), memory=1024,
                                    extra_env={"RESULTS_BUCKET": data.results.bucket_name,
                                               "SITE_BUCKET": web.bucket.bucket_name})
        for t in (data.stores, data.skus, data.config, data.weather, data.trucks):
            t.grant_read_data(savings_fn)
        data.results.grant_read_write(savings_fn)
        web.bucket.grant_put(savings_fn, "data/*")

        night = self.night_plan_machine(planner_fn, truck_plan_fn, rider_plan_fn, truck_run_fn, savings_fn)
        scheduler.Schedule(
            self, "NightPlanDaily",
            description="Plan tonight's truck loads, departures and tomorrow's riders at 22:00 IST",
            # 22:00: the latest the night shift, riders and the warehouse can still be told, and
            # late enough that the evening airport report shows whether fog is setting in.
            schedule=scheduler.ScheduleExpression.cron(minute="0", hour="22", time_zone=TimeZone.ASIA_KOLKATA),
            target=targets.StepFunctionsStartExecution(
                night, input=scheduler.ScheduleTargetInput.from_object({"demo": False})),
        )

        # ---------------------------------------------------------------- Winter backtest
        backtest_fn = self.python_fn("WinterBacktest", "handlers.winter_backtest.handler",
                                     timeout=Duration.minutes(15), memory=1769,  # 1769 MB = one full vCPU
                                     extra_env={"RESULTS_BUCKET": data.results.bucket_name,
                                                "SITE_BUCKET": web.bucket.bucket_name})
        for t in (data.skus, data.config):
            t.grant_read_data(backtest_fn)
        data.results.grant_read_write(backtest_fn)
        web.bucket.grant_put(backtest_fn, "data/*")
        self.winter_backtest_machine(backtest_fn)

        # ---------------------------------------------------------------- Safe checkout
        checkout_fn = self.python_fn("CheckoutApi", "handlers.checkout.handler", memory=512)
        release_fn = self.python_fn("HoldRelease", "handlers.reservation_release.handler")
        for fn in (checkout_fn, release_fn):
            for t in (data.skus, data.config):
                t.grant_read_data(fn)
            for t in (data.checkouts, data.stock):
                t.grant_read_write_data(fn)
            data.ledger.grant_write_data(fn)
        data.batches.grant_read_write_data(checkout_fn)  # shelf counts correct batch quantities
        self.release_queue.grant_send_messages(checkout_fn)
        release_fn.add_event_source(event_sources.SqsEventSource(
            self.release_queue, batch_size=10, report_batch_item_failures=True))
        scheduler.Schedule(
            self, "HoldSweep",
            description="Release any unpaid hold whose timer message was missed",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(15)),
            target=targets.LambdaInvoke(release_fn),
        )

        # Every route needs a SigV4-signed request (IAM auth): no anonymous stock holding.
        api = apigw.HttpApi(self, "Api", api_name=f"{PREFIX}-api",
                            default_authorizer=apigw_auth.HttpIamAuthorizer())
        checkout_integration = apigw_int.HttpLambdaIntegration("CheckoutIntegration", checkout_fn)
        for method, path in [(apigw.HttpMethod.POST, "/checkout"), (apigw.HttpMethod.GET, "/checkout/{id}"),
                             (apigw.HttpMethod.POST, "/checkout/{id}/pay"),
                             (apigw.HttpMethod.POST, "/checkout/{id}/cancel"),
                             (apigw.HttpMethod.POST, "/stock/count")]:
            api.add_routes(path=path, methods=[method], integration=checkout_integration)
        CfnOutput(self, "ApiUrl", value=api.api_endpoint)

    def winter_backtest_machine(self, fn: lambda_.Function) -> sfn.StateMachine:
        """Prepare -> fetch every city's fog (3 at a time, polite to the archives) -> replay every
        chunk of stores (8 at a time, under a new account's Lambda concurrency limit) -> summarise."""
        def call(name: str, payload: dict, **kwargs) -> tasks.LambdaInvoke:
            return tasks.LambdaInvoke(self, name, lambda_function=fn,
                                      payload=sfn.TaskInput.from_object(payload), **kwargs)

        fetch = call("FetchCityFog", {"step": "fetch", "city": sfn.JsonPath.string_at("$.city"),
                                      "refetch": sfn.JsonPath.string_at("$.refetch")})
        fetch.add_retry(errors=["States.ALL"], interval=Duration.seconds(30), max_attempts=3, backoff_rate=2)
        replay = call("ReplayWinter", {"step": "run", "run_id": sfn.JsonPath.string_at("$.run_id"),
                                       "city": sfn.JsonPath.string_at("$.city"),
                                       "index": sfn.JsonPath.number_at("$.index"),
                                       "variant": sfn.JsonPath.string_at("$.variant")})
        replay.add_retry(errors=["Lambda.TooManyRequestsException"], interval=Duration.seconds(30),
                         max_attempts=6, backoff_rate=1.5)
        cities = sfn.Map(self, "FetchEveryCity", items_path="$.cities", max_concurrency=3,
                         result_path=sfn.JsonPath.DISCARD)
        cities.item_processor(fetch)
        chunks = sfn.Map(self, "ReplayEveryChunk", items_path="$.items", max_concurrency=8,
                         result_path=sfn.JsonPath.DISCARD)  # results go to S3, not through the workflow
        chunks.item_processor(replay)

        chain = (call("Prepare", {"step": "prepare", "options": sfn.JsonPath.entire_payload},
                      output_path="$.Payload")
                 .next(cities)
                 .next(chunks)
                 .next(call("Summarise", {"step": "summarise", "run_id": sfn.JsonPath.string_at("$.run_id")},
                            output_path="$.Payload")))
        return sfn.StateMachine(
            self, "WinterBacktestMachine",
            state_machine_name=f"{PREFIX}-winter-backtest",
            definition_body=sfn.DefinitionBody.from_chainable(chain),
            timeout=Duration.hours(2),
        )

    def night_plan_machine(self, planner_fn, truck_plan_fn, rider_plan_fn, truck_run_fn,
                           savings_fn) -> sfn.StateMachine:
        """22:00 plan -> wait -> 03:00 re-check -> what tomorrow should save -> every truck departs
        and arrives on its own timer."""
        def run(name: str, step_name: str) -> tasks.LambdaInvoke:
            return tasks.LambdaInvoke(
                self, name, lambda_function=truck_run_fn,
                payload=sfn.TaskInput.from_object({"step": step_name,
                                                   "truck_id": sfn.JsonPath.string_at("$.truck_id"),
                                                   "plan_date": sfn.JsonPath.string_at("$.plan_date")}),
                result_path=sfn.JsonPath.DISCARD,  # keep the truck's times for the next Wait
            )

        one_truck = (sfn.Wait(self, "WaitUntilDeparture", time=sfn.WaitTime.timestamp_path("$.go_at"))
                     .next(run("Depart", "depart"))
                     .next(sfn.Wait(self, "WaitUntilArrival", time=sfn.WaitTime.timestamp_path("$.arrive_by")))
                     .next(run("ArriveAndInward", "arrive")))
        trucks = sfn.Map(self, "RunEveryTruck", items_path=sfn.JsonPath.string_at("$.trucks"))
        trucks.item_processor(one_truck)

        chain = (tasks.LambdaInvoke(self, "PlanLoads", lambda_function=planner_fn,
                                    payload=sfn.TaskInput.from_object({}),
                                    result_path=sfn.JsonPath.DISCARD)
                 .next(tasks.LambdaInvoke(self, "PlanDepartures", lambda_function=truck_plan_fn,
                                          payload=sfn.TaskInput.from_object({
                                              "step": "plan", "options": sfn.JsonPath.entire_payload}),
                                          output_path="$.Payload"))
                 .next(tasks.LambdaInvoke(self, "PlanRiders", lambda_function=rider_plan_fn,
                                          payload=sfn.TaskInput.from_object({}),
                                          result_path=sfn.JsonPath.DISCARD))
                 .next(sfn.Wait(self, "WaitUntilRecheck", time=sfn.WaitTime.timestamp_path("$.recheck_at")))
                 .next(tasks.LambdaInvoke(self, "RecheckFogAndLock", lambda_function=truck_plan_fn,
                                          payload=sfn.TaskInput.from_object({
                                              "step": "recheck",
                                              "plan_date": sfn.JsonPath.string_at("$.plan_date"),
                                              "demo": sfn.JsonPath.string_at("$.demo")}),
                                          output_path="$.Payload"))
                 # Departures are final now, so this is the plan the trucks will really follow. It
                 # writes the dashboard's "tonight" file; a failure here must not stop the trucks.
                 .next(tasks.LambdaInvoke(self, "ExpectedSavings", lambda_function=savings_fn,
                                          payload=sfn.TaskInput.from_object({
                                              "plan_date": sfn.JsonPath.string_at("$.plan_date")}),
                                          result_path=sfn.JsonPath.DISCARD)
                       .add_catch(sfn.Pass(self, "SavingsSkipped").next(trucks), result_path="$.savings_error")
                       .next(trucks)))
        return sfn.StateMachine(
            self, "NightPlanMachine",
            state_machine_name=f"{PREFIX}-night-plan",
            definition_body=sfn.DefinitionBody.from_chainable(chain),
            timeout=Duration.hours(24),
        )

    def order_state_machine(self, flow_fn: lambda_.Function) -> sfn.StateMachine:
        """One execution per order. The Wait states are the timers: no polling, no clock Lambda."""
        def step(name: str, step_name: str) -> tasks.LambdaInvoke:
            return tasks.LambdaInvoke(
                self, name,
                lambda_function=flow_fn,
                payload=sfn.TaskInput.from_object({"step": step_name,
                                                   "order_id": sfn.JsonPath.string_at("$.order_id")}),
                output_path="$.Payload",  # pass only our function's return value to the next state
            )

        call = step("CallRider", "call")
        call.add_retry(errors=["NoRiderAvailable"], interval=Duration.seconds(60),
                       max_attempts=20, backoff_rate=1.0)  # wait for a rider to come back, up to ~20 min

        chain = (step("PlanDispatch", "plan")
                 .next(sfn.Wait(self, "WaitUntilCallTime", time=sfn.WaitTime.timestamp_path("$.call_at")))
                 .next(call)
                 .next(sfn.Wait(self, "WaitUntilPickup", time=sfn.WaitTime.timestamp_path("$.pickup_at")))
                 .next(step("PickAndHandOver", "pickup"))
                 .next(sfn.Wait(self, "WaitUntilDelivered", time=sfn.WaitTime.timestamp_path("$.delivered_at")))
                 .next(step("Deliver", "deliver")))
        return sfn.StateMachine(
            self, "OrderFlowMachine",
            state_machine_name=f"{PREFIX}-order-flow",
            definition_body=sfn.DefinitionBody.from_chainable(chain),
            timeout=Duration.hours(2),
        )

    def grant_routes(self, fn: lambda_.Function) -> None:
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["geo-routes:CalculateRouteMatrix", "geo-routes:CalculateRoutes"],
            resources=[f"arn:aws:geo-routes:{self.region}::provider/default"],
        ))

    def python_fn(self, name: str, handler: str, *, timeout: Duration = Duration.seconds(60),
                  memory: int = 256, extra_env: dict | None = None) -> lambda_.Function:
        """Every function ships the whole src/ folder (core + handlers). It's small, and it avoids a
        Lambda layer."""
        log_group = logs.LogGroup(
            self, f"{name}Logs",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        return lambda_.Function(
            self, name,
            runtime=lambda_.Runtime.PYTHON_3_14,
            architecture=lambda_.Architecture.ARM_64,
            handler=handler,
            code=lambda_.Code.from_asset("src", exclude=["**/__pycache__"]),
            environment={**self.common_env, **(extra_env or {})},
            timeout=timeout,
            memory_size=memory,
            log_group=log_group,
        )
