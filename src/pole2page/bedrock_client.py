"""The Bedrock runtime client, with timeouts suited to a tool loop."""


def make_client(region: str | None = None):
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=10, read_timeout=60, retries={"max_attempts": 2, "mode": "standard"})
    return boto3.client("bedrock-runtime", region_name=region, config=config)
