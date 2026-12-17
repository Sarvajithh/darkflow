import os

import aws_cdk as cdk

from infra.app_stack import AppStack
from infra.data_stack import DataStack

app = cdk.App()

# Account and region come from the AWS profile you deploy with (AWS_PROFILE=hack).
env = cdk.Environment(
    account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
    region=os.environ.get("CDK_DEFAULT_REGION", "ap-south-1"),
)

data = DataStack(app, "Darkflow-Data", env=env)
AppStack(app, "Darkflow-App", data=data, env=env)

cdk.Tags.of(app).add("project", "darkflow")
app.synth()
