from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from constructs import Construct

from infra.data_stack import DataStack


class AppStack(Stack):
    """Lambdas, schedules and queues. Grows phase by phase."""

    def __init__(self, scope: Construct, construct_id: str, *, data: DataStack, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.data = data

        weather_fn = self.python_fn(
            "WeatherFetcher",
            handler="handlers.weather_fetcher.handler",
            env={
                "STORES_TABLE": data.stores.table_name,
                "WEATHER_TABLE": data.weather.table_name,
            },
            timeout=Duration.seconds(60),
        )
        data.stores.grant_read_data(weather_fn)
        data.weather.grant_write_data(weather_fn)

        scheduler.Schedule(
            self,
            "WeatherHourly",
            description="Refresh fog, temperature and air-quality forecasts every hour",
            schedule=scheduler.ScheduleExpression.rate(Duration.hours(1)),
            target=targets.LambdaInvoke(weather_fn),
        )

    def python_fn(self, name: str, *, handler: str, env: dict, timeout: Duration) -> lambda_.Function:
        """Every function ships the whole src/ folder (core + handlers). It's small, and it avoids a
        Lambda layer."""
        log_group = logs.LogGroup(
            self,
            f"{name}Logs",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        return lambda_.Function(
            self,
            name,
            runtime=lambda_.Runtime.PYTHON_3_14,
            architecture=lambda_.Architecture.ARM_64,
            handler=handler,
            code=lambda_.Code.from_asset("src", exclude=["**/__pycache__"]),
            environment=env,
            timeout=timeout,
            memory_size=256,
            log_group=log_group,
        )
