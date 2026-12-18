"""Table names shared by the CDK app and local scripts.

Names are fixed (not CDK-generated) so scripts can find tables without looking up stack outputs.
The cost: a change that forces CloudFormation to replace a table fails until you delete the old one.
"""

PREFIX = "darkflow"

TABLES = {
    "stores": f"{PREFIX}-stores",
    "skus": f"{PREFIX}-skus",
    "batches": f"{PREFIX}-batches",
    "stock": f"{PREFIX}-stock",
    "orders": f"{PREFIX}-orders",
    "riders": f"{PREFIX}-riders",
    "trucks": f"{PREFIX}-trucks",
    "config": f"{PREFIX}-config",
    "ledger": f"{PREFIX}-ledger",
    "weather": f"{PREFIX}-weather",
    "shiftplans": f"{PREFIX}-shiftplans",
    "checkouts": f"{PREFIX}-checkouts",
}


def results_bucket(account: str) -> str:
    """Bucket names are global across all AWS accounts, so the account id makes ours unique."""
    return f"{PREFIX}-results-{account}"
