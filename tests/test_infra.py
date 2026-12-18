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


def test_on_demand_tables():
    data, _ = synth()
    data.resource_count_is("AWS::DynamoDB::Table", 12)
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


def test_act2_functions_bus_and_rule():
    _, app = synth()
    app.resource_count_is("AWS::Lambda::Function", 14)
    app.has_resource_properties("AWS::Events::EventBus", {"Name": "darkflow-bus"})
    app.has_resource_properties("AWS::Events::Rule", {
        "EventPattern": {"source": ["darkflow.shelf"], "detail-type": ["batch.at_risk"]},
    })
    app.has_resource_properties("AWS::Scheduler::Schedule", {
        "ScheduleExpression": "cron(0 22 * * ? *)",
        "ScheduleExpressionTimezone": "Asia/Kolkata",
    })


def test_act3_order_workflow_and_orders_index():
    data, app = synth()
    app.resource_count_is("AWS::StepFunctions::StateMachine", 3)
    app.has_resource_properties("AWS::StepFunctions::StateMachine", {"StateMachineName": "darkflow-order-flow"})
    app.has_resource_properties("AWS::StepFunctions::StateMachine", {"StateMachineName": "darkflow-night-plan"})
    data.has_resource_properties("AWS::DynamoDB::Table", {
        "TableName": "darkflow-orders",
        "GlobalSecondaryIndexes": [{"IndexName": "by_store", "KeySchema": [
            {"AttributeName": "store_id", "KeyType": "HASH"},
            {"AttributeName": "created_at", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}],
    })


def test_safe_checkout_api_queue_and_table():
    data, app = synth()
    data.has_resource_properties("AWS::DynamoDB::Table", {"TableName": "darkflow-checkouts"})
    app.has_resource_properties("AWS::ApiGatewayV2::Api", {"Name": "darkflow-api", "ProtocolType": "HTTP"})
    app.has_resource_properties("AWS::ApiGatewayV2::Route", {"RouteKey": "POST /checkout", "AuthorizationType": "AWS_IAM"})
    app.resource_count_is("AWS::ApiGatewayV2::Route", 5)
    app.has_resource_properties("AWS::SQS::Queue", {"QueueName": "darkflow-hold-release"})
    app.has_resource_properties("AWS::Lambda::EventSourceMapping", {"FunctionResponseTypes": ["ReportBatchItemFailures"]})


def test_day_savings_lambda_and_private_results_bucket():
    data, app = synth()
    data.has_resource_properties("AWS::S3::Bucket", {
        "BucketName": "darkflow-results-111111111111",
        "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "BlockPublicPolicy": True,
                                           "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
    })
    app.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "handlers.day_savings.handler", "MemorySize": 1024, "Timeout": 300,
    })


def test_winter_backtest_workflow():
    _, app = synth()
    app.has_resource_properties("AWS::StepFunctions::StateMachine", {"StateMachineName": "darkflow-winter-backtest"})
    app.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "handlers.winter_backtest.handler", "Timeout": 900, "MemorySize": 1769})
