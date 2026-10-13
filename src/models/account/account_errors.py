class AccountError(Exception):
    pass


class AccountFrozenError(AccountError):
    pass


class AccountClosedError(AccountError):
    pass


class InvalidOperationError(AccountError):
    pass


class AccountAlreadyExists(AccountError):
    pass


class InvalidCurrencyError(InvalidOperationError):
    pass


class InsufficientFundsError(AccountError):
    pass


class AccountTypeNotAllowedError(AccountError):
    pass
