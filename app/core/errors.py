class ServiceError(Exception):
    """Public failure category supplied by trusted server code."""
    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)
