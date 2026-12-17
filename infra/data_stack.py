from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from constructs import Construct

from infra.names import TABLES


class DataStack(Stack):
    """All DynamoDB tables. Kept apart from AppStack so the app can be torn down and redeployed
    without touching data."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        def table(key: str, pk: str, sk: str | None = None, ttl: str | None = None) -> dynamodb.Table:
            return dynamodb.Table(
                self,
                key.capitalize(),
                table_name=TABLES[key],
                partition_key=dynamodb.Attribute(name=pk, type=dynamodb.AttributeType.STRING),
                sort_key=dynamodb.Attribute(name=sk, type=dynamodb.AttributeType.STRING) if sk else None,
                billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
                time_to_live_attribute=ttl,
                # Hackathon choice: everything is re-seedable, so destroying the stack deletes the data.
                removal_policy=RemovalPolicy.DESTROY,
            )

        self.stores = table("stores", "store_id")    # the hub and the dark stores
        self.skus = table("skus", "sku_id")
        # pk = "store#sku", sk = "expiry_iso#batch_id": a Query returns the oldest expiry first (FEFO).
        self.batches = table("batches", "pk", "sk")
        # pk = "store#sku": available/reserved counters; checkout only touches this one item.
        self.stock = table("stock", "pk")
        self.orders = table("orders", "order_id")
        self.riders = table("riders", "rider_id")
        self.trucks = table("trucks", "truck_id", "plan_date")
        self.config = table("config", "key")
        self.ledger = table("ledger", "day", "event_id")
        # pk = point id (hub/store), sk = hour (ISO). Old forecasts expire on their own via TTL.
        self.weather = table("weather", "point_id", "hour", ttl="expires_at")
