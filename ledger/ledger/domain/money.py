"""Money value object.

Money is represented as an integer count of the currency's minor unit
(e.g. cents for USD, paise for INR). Floating point is never used:
0.1 + 0.2 != 0.3 in IEEE-754, and a ledger that can be off by a float
rounding error is not a ledger.

Money is immutable (frozen dataclass). Arithmetic returns new instances
and refuses to mix currencies.
"""

from __future__ import annotations

from dataclasses import dataclass

from ledger.domain.errors import CurrencyMismatchError, InvalidAmountError

#: ISO-4217-style currency codes supported out of the box. The set is a
#: validation aid, not a straitjacket - extend freely.
SUPPORTED_CURRENCIES = frozenset({"USD", "EUR", "GBP", "INR", "JPY", "AUD", "CAD", "SGD"})


@dataclass(frozen=True, slots=True)
class Money:
    """An exact amount of a single currency, in minor units."""

    amount: int  # minor units (cents, paise, ...). May be negative for deltas.
    currency: str

    def __post_init__(self) -> None:
        if not isinstance(self.amount, int) or isinstance(self.amount, bool):
            raise InvalidAmountError(
                f"Money amount must be an integer of minor units, got {type(self.amount).__name__}"
            )
        if not isinstance(self.currency, str) or len(self.currency) != 3 or not self.currency.isupper():
            raise InvalidAmountError(f"Currency must be a 3-letter uppercase code, got {self.currency!r}")

    # -- arithmetic ---------------------------------------------------------

    def __add__(self, other: "Money") -> "Money":
        self._assert_same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._assert_same_currency(other)
        return Money(self.amount - other.amount, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    # -- comparisons --------------------------------------------------------

    def __lt__(self, other: "Money") -> bool:
        self._assert_same_currency(other)
        return self.amount < other.amount

    def __le__(self, other: "Money") -> bool:
        self._assert_same_currency(other)
        return self.amount <= other.amount

    # -- helpers ------------------------------------------------------------

    @property
    def is_positive(self) -> bool:
        return self.amount > 0

    def _assert_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(
                f"Cannot combine {self.currency} with {other.currency}"
            )

    @staticmethod
    def zero(currency: str) -> "Money":
        return Money(0, currency)

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return f"{self.amount} {self.currency} (minor units)"


def require_positive(money: Money, what: str = "amount") -> None:
    """Guard used everywhere a transfer/entry amount must be strictly positive."""
    if money.amount <= 0:
        raise InvalidAmountError(f"{what} must be a positive integer of minor units, got {money.amount}")
