"""Synthesizes the CDK app without deploying, so CDK mistakes show up here instead of mid-deploy."""

import aws_cdk as cdk
from aws_cdk.assertions import Template

from infra.app_stack import AppStack
from infra.data_stack import DataStack


def synth():
    app = cdk.App()
    env = cdk.Environment(account="111111111111", region="ap-south-1")
    data = DataStack(app, "Data", env=env)
    appstack = AppStack(app, "App", data=data, env=env)
    return Template.from_stack(data), Template.from_stack(appstack)


def test_ten_on_demand_tables():
    data, _ = synth()
    data.resource_count_is("AWS::DynamoDB::Table", 10)
    data.has_resource_properties("AWS::DynamoDB::Table", {
        "TableName": "darkflow-weather",
        "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True},
    })


def test_weather_lambda_and_hourly_schedule():
    _, app = synth()
    app.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "handlers.weather_fetcher.handler",
        "Runtime": "python3.14",
        "Architectures": ["arm64"],
    })
    app.has_resource_properties("AWS::Scheduler::Schedule", {"ScheduleExpression": "rate(1 hour)"})
