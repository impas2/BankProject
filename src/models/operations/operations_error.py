class OperationsError(Exception):
    pass


class TransactionStatusError(OperationsError):
    pass


class TemporaryTransactionError(OperationsError):
    """The operation failed temporarily and can safely be retried."""
