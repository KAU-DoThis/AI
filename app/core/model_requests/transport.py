def create_sqs(settings):
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=settings.sqs_connect_timeout, read_timeout=settings.sqs_read_timeout,
                    retries={"total_max_attempts": 1})
    return boto3.client("sqs", region_name=settings.aws_region, config=config)
