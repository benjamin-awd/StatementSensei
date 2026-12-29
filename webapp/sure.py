"""
Client for sending statements to Sure (https://github.com/we-promise/sure).

Nothing here may import streamlit, so that scripts can reuse it.
"""

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass
from http import HTTPStatus

import requests
from monopoly.statements import Transaction
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from webapp.models import ProcessedFile, SafetyCheck

TIMEOUT_SECONDS = 30
ACCOUNTS_PER_PAGE = 100


class SureError(Exception):
    """Raised with a user-readable message when Sure can't be reached, or rejects a request."""


class SureSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SURE_", extra="ignore")

    url: str = ""
    api_key: SecretStr = SecretStr("")

    @property
    def is_configured(self) -> bool:
        return bool(self.url and self.api_key.get_secret_value())


@dataclass(frozen=True)
class SureAccount:
    id: str
    name: str
    currency: str
    account_type: str | None
    subtype: str | None = None

    @property
    def is_credit_card(self) -> bool:
        return self.account_type == "credit_card"

    @property
    def is_checking(self) -> bool:
        # Sure's own default for bank accounts without a subtype is checking
        return self.account_type == "depository" and self.subtype in ("checking", None)


@dataclass(frozen=True)
class SureImport:
    id: str
    rows_count: int
    published: bool


class SureClient:
    def __init__(self, url: str, api_key: str):
        self.url = url.rstrip("/")
        self._headers = {"X-Api-Key": api_key, "Accept": "application/json"}

    @classmethod
    def from_settings(cls, settings: SureSettings) -> "SureClient":
        return cls(settings.url, settings.api_key.get_secret_value())

    @property
    def imports_url(self) -> str:
        return f"{self.url}/imports"

    def list_accounts(self) -> list[SureAccount]:
        accounts = []
        page = total_pages = 1
        while page <= total_pages:
            body = self._request("GET", "accounts", params={"page": page, "per_page": ACCOUNTS_PER_PAGE})
            accounts += [
                SureAccount(
                    id=account["id"],
                    name=account["name"],
                    currency=account["currency"],
                    account_type=account["account_type"],
                    subtype=account.get("subtype") or None,
                )
                for account in body["accounts"]
            ]
            total_pages = body["pagination"]["total_pages"]
            page += 1
        return accounts

    def import_transactions(
        self, account_id: str, transactions: Iterable[Transaction], *, publish: bool = False
    ) -> SureImport:
        """Create an import, which stays a draft to be reviewed in Sure unless `publish` is set."""
        transactions = list(transactions)
        if not transactions:
            msg = "There are no transactions to send"
            raise SureError(msg)

        body = self._request(
            "POST",
            "imports",
            json={
                "type": "TransactionImport",
                "account_id": account_id,
                "raw_file_content": to_csv(transactions),
                "date_col_label": "date",
                "name_col_label": "name",
                "amount_col_label": "amount",
                "date_format": "%Y-%m-%d",
                "number_format": "1,234.56",
                "signage_convention": "inflows_positive",
                # Sure compares this to the string "true", and ignores a JSON boolean
                "publish": "true" if publish else "false",
            },
        )
        data = body["data"]
        rows_count = data["stats"]["rows_count"]
        # Sure still reports success if it couldn't read the rows
        if rows_count != len(transactions):
            msg = (
                f"Sure only read {rows_count} of {len(transactions)} transactions. "
                f"Check import {data['id']} in Sure before trying again"
            )
            raise SureError(msg)

        return SureImport(id=data["id"], rows_count=rows_count, published=publish)

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            # requests would forward the API key to the redirect target, and turn a POST into a GET
            response = requests.request(
                method,
                f"{self.url}/api/v1/{path}",
                headers=self._headers,
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
                **kwargs,
            )
        except requests.ReadTimeout as err:
            msg = "Sure took too long to respond. Check whether it received the import before trying again"
            raise SureError(msg) from err
        except requests.RequestException as err:
            msg = f"Could not connect to Sure at {self.url}"
            raise SureError(msg) from err

        if response.is_redirect:
            msg = f"Sure redirected to {response.headers['Location']}. Update SURE_URL to its final address"
            raise SureError(msg)
        if not response.ok:
            raise SureError(describe_error(response))
        try:
            return response.json()
        except requests.JSONDecodeError as err:
            msg = f"{self.url} did not respond like a Sure server. Check SURE_URL"
            raise SureError(msg) from err


def send_statement(client: SureClient, file: ProcessedFile, account_id: str, *, publish: bool = False) -> SureImport:
    """
    Send the transactions of a statement to an account, leaving out previous balance rows.

    Statements that failed the safety check are always sent as drafts, since
    their transactions may be wrong.
    """
    publish = publish and file.metadata.safety_check is not SafetyCheck.FAILED
    return client.import_transactions(account_id, file.new_transactions, publish=publish)


def to_csv(transactions: Iterable[Transaction]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["date", "name", "amount"])
    writer.writerows([tx.date, tx.description, f"{tx.amount:.2f}"] for tx in transactions)
    return buffer.getvalue()


def describe_error(response: requests.Response) -> str:
    if response.status_code == HTTPStatus.UNAUTHORIZED:
        return "Sure rejected the API key. Check SURE_API_KEY"
    try:
        body = response.json()
        details = body.get("errors") or [body["message"]]
        reason = ", ".join(str(detail) for detail in details)
    except (requests.JSONDecodeError, AttributeError, KeyError, TypeError):
        reason = response.reason
    return f"Sure returned an error ({response.status_code}): {reason}"
