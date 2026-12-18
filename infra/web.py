from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_location as location
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from aws_cdk import custom_resources as cr
from constructs import Construct

from infra.names import PREFIX

LOCAL_PREVIEW = "http://localhost:8765/*"  # the map key also works on a laptop preview


class Website(Construct):
    """The dashboard: static files in a private bucket, served through CloudFront, or, until the
    account is verified for CloudFront, through a Lambda function URL (`cdk deploy -c cloudfront=true`
    switches to CloudFront).

    The bucket holds the page (dashboard/) and, under data/, the JSON the Lambdas publish (winter
    backtest, featured replays, tonight's savings). The map tiles come from Amazon Location with a
    key that only works on this site's address.
    """

    def __init__(self, scope: Construct, construct_id: str, *, make_fn) -> None:
        """make_fn(name, handler, extra_env) builds a Lambda the way the rest of the app does."""
        super().__init__(scope, construct_id)
        region = Stack.of(self).region
        use_cloudfront = str(self.node.try_get_context("cloudfront")).lower() == "true"

        self.bucket = s3.Bucket(
            self, "SiteBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        if use_cloudfront:
            self.distribution = self.cloudfront()
            site_url = f"https://{self.distribution.distribution_domain_name}/"
        else:
            self.distribution = None
            server = make_fn("SiteServer", "handlers.site.handler", {"SITE_BUCKET": self.bucket.bucket_name})
            server.add_to_role_policy(iam.PolicyStatement(  # read files only, never list them
                actions=["s3:GetObject"], resources=[self.bucket.arn_for_objects("*")]))
            # Public on purpose: it is a website. It only returns files from the bucket, read-only.
            site_url = server.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE).url  # ends in "/"

        key = location.CfnAPIKey(
            self, "MapKey",
            key_name=f"{PREFIX}-dashboard",
            no_expiry=True,
            force_delete=True,
            restrictions=location.CfnAPIKey.ApiKeyRestrictionsProperty(
                allow_actions=["geo-maps:GetTile", "geo-maps:GetStaticMap"],
                allow_resources=[f"arn:aws:geo-maps:{region}::provider/default"],
                allow_referers=[f"{site_url}*", LOCAL_PREVIEW],
            ),
        )
        # CloudFormation can't hand back the key's value, so ask the Location API for it at deploy time.
        key_value = cr.AwsCustomResource(
            self, "MapKeyValue",
            on_update=cr.AwsSdkCall(
                service="Location", action="describeKey", parameters={"KeyName": key.key_name},
                physical_resource_id=cr.PhysicalResourceId.of(f"{PREFIX}-dashboard-key")),
            policy=cr.AwsCustomResourcePolicy.from_statements([
                iam.PolicyStatement(actions=["geo:DescribeKey"], resources=[key.attr_key_arn])]),
        )
        key_value.node.add_dependency(key)

        s3deploy.BucketDeployment(
            self, "Deploy",
            sources=[s3deploy.Source.asset("dashboard", exclude=["data/*"]),
                     s3deploy.Source.json_data("config.json", {
                         "region": region, "mapKey": key_value.get_response_field("Key")})],
            destination_bucket=self.bucket,
            distribution=self.distribution,
            distribution_paths=["/*"] if self.distribution else None,
            prune=False,  # keep data/, which the Lambdas write
            memory_limit=512,
        )
        CfnOutput(Stack.of(self), "DashboardUrl", value=site_url)

    def cloudfront(self) -> cloudfront.Distribution:
        origin = origins.S3BucketOrigin.with_origin_access_control(self.bucket)
        return cloudfront.Distribution(
            self, "Site",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origin,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
            ),
            # Data changes after every run; never serve a stale result.
            additional_behaviors={"data/*": cloudfront.BehaviorOptions(
                origin=origin,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
            )},
        )
