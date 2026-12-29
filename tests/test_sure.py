import csv
import io
import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from monopoly.pdf import PdfDocument
from monopoly.statements import Transaction
from streamlit.testing.v1 import AppTest

from tests.test_app import create_uploaded_file
from webapp.models import SafetyCheck
from webapp.parsing import parse_document
from webapp.sure import SureAccount, SureClient, SureError, send_statement
from webapp.sure_export import get_accounts, label_accounts

API_KEY = "secret-key"
STATEMENT = "tests/fixtures/example_statement.pdf"
ACCOUNTS = [
    {"id": "bank-1", "name": "Savings", "currency": "SGD", "account_type": "depository", "subtype": "savings"},
    {"id": "bank-2", "name": "Everyday", "currency": "SGD", "account_type": "depository", "subtype": "checking"},
    {"id": "card-1", "name": "Blue Card", "currency": "SGD", "account_type": "credit_card"},
    {"id": "card-2", "name": "Red Card", "currency": "SGD", "account_type": "credit_card"},
]


class FakeSure(ThreadingHTTPServer):
    """Serves one account per page, and records the imports it receives."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeSureHandler)
        self.imports = []
        self.override = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class FakeSureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = int(parse_qs(urlparse(self.path).query)["page"][0])
        self.reply(200, {"accounts": [ACCOUNTS[page - 1]], "pagination": {"total_pages": len(ACCOUNTS)}})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.imports.append(payload)
        rows_count = len(list(csv.DictReader(io.StringIO(payload["raw_file_content"]))))
        self.reply(201, {"data": {"id": "import-1", "stats": {"rows_count": rows_count}}})

    def reply(self, status, body):
        headers = {}
        if self.headers["X-Api-Key"] != API_KEY:
            status, body = 401, {"error": "unauthorized", "message": "nope"}
        elif self.server.override:
            status, body, headers = self.server.override
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body.encode() if isinstance(body, str) else json.dumps(body).encode())

    def log_message(self, *args):
        pass


@pytest.fixture()
def sure():
    server = FakeSure()
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture()
def client(sure):
    return SureClient(sure.url + "/", API_KEY)


@pytest.fixture()
def statement():
    return parse_document(PdfDocument(file_path=Path(STATEMENT)))


def test_previous_balance_is_separated(statement):
    assert [tx.description for tx in statement.previous_balances] == ["LAST MONTH'S BALANCE"]
    assert statement.new_transactions == statement.transactions[1:]


def test_list_accounts_reads_every_page(client):
    assert [account.id for account in client.list_accounts()] == ["bank-1", "bank-2", "card-1", "card-2"]


def test_send_statement(sure, client, statement):
    result = send_statement(client, statement, "card-1", publish=True)

    (payload,) = sure.imports
    rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
    assert rows[0] == {"date": "2023-07-02", "name": "PAYMENT BY INTERNET", "amount": "412.16"}
    assert rows[1]["amount"] == "-4.20"
    assert "LAST MONTH'S BALANCE" not in payload["raw_file_content"]
    assert payload["account_id"] == "card-1"
    assert payload["signage_convention"] == "inflows_positive"
    assert payload["publish"] == "true"  # Sure ignores a JSON boolean
    assert result.rows_count == len(statement.new_transactions)
    assert result.published


def test_failed_safety_check_is_never_published(sure, client, statement):
    statement.metadata.safety_check = SafetyCheck.FAILED
    result = send_statement(client, statement, "card-1", publish=True)
    assert sure.imports[0]["publish"] == "false"
    assert not result.published


def test_statement_with_only_previous_balance(sure, client, statement):
    statement.transactions = statement.previous_balances
    with pytest.raises(SureError, match="no transactions"):
        send_statement(client, statement, "card-1")
    assert not sure.imports


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ((422, {"message": "Import could not be created", "errors": ["Account not found"]}, {}), "Account not found"),
        ((500, "<html>", {}), "500"),
        ((200, "<html>", {}), "did not respond like a Sure server"),
        ((301, {}, {"Location": "https://elsewhere"}), "redirected to https://elsewhere"),
        ((201, {"data": {"id": "import-1", "stats": {"rows_count": 0}}}, {}), "only read 0 of"),
    ],
)
def test_errors(sure, client, statement, override, message):
    sure.override = override
    with pytest.raises(SureError, match=message):
        send_statement(client, statement, "card-1")


def test_wrong_api_key(sure):
    with pytest.raises(SureError, match="SURE_API_KEY"):
        SureClient(sure.url, "wrong").list_accounts()


def test_unreachable():
    with pytest.raises(SureError, match="Could not connect"):
        SureClient("http://127.0.0.1:1", API_KEY).list_accounts()


def test_scripts_do_not_need_streamlit():
    code = "import sys, webapp.parsing, webapp.sure; sys.exit('streamlit' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


@pytest.mark.parametrize(
    ("account_type", "subtype", "expected"),
    [
        ("depository", "checking", True),
        ("depository", None, True),
        ("depository", "savings", False),
        ("credit_card", None, False),
    ],
)
def test_is_checking(account_type, subtype, expected):
    account = SureAccount(id="a", name="A", currency="SGD", account_type=account_type, subtype=subtype)
    assert account.is_checking is expected


def test_accounts_with_the_same_name_get_different_labels():
    cards = [SureAccount(id=id_, name="Visa", currency="SGD", account_type="credit_card") for id_ in ("a", "b")]
    assert label_accounts(cards) == {
        "Visa (credit card, SGD) - a": cards[0],
        "Visa (credit card, SGD) - b": cards[1],
    }


def run_app():
    from webapp.app import app

    app()


@pytest.fixture()
def app_test(monkeypatch, sure):
    get_accounts.clear()
    monkeypatch.setenv("SURE_URL", sure.url)
    monkeypatch.setenv("SURE_API_KEY", API_KEY)
    files = [create_uploaded_file("example_statement.pdf")]
    with patch("webapp.app.get_files", return_value=files):
        yield AppTest.from_function(run_app, default_timeout=60)


def test_app_sends_to_picked_card(sure, app_test):
    app_test.run()
    assert not app_test.exception
    assert app_test.selectbox[0].options == [
        "Blue Card (credit card, SGD)",
        "Red Card (credit card, SGD)",
        "Everyday (checking, SGD)",
    ]

    # nothing is sent until an account is picked
    app_test.button[0].click().run()
    assert not sure.imports

    app_test.selectbox[0].select_index(1)
    app_test.button[0].click().run()
    assert sure.imports[0]["account_id"] == "card-2"
    assert sure.imports[0]["publish"] == "false"
    assert "as a draft" in app_test.success[0].value

    # sending the same statement to the same card again would create a second draft
    app_test.button[0].click().run()
    assert len(sure.imports) == 1


def test_app_sends_debit_statement_to_checking_account(sure, app_test, statement):
    statement.metadata.statement_type = "debit"
    statement.previous_balance_count = 0
    statement.transactions = [
        Transaction(description="SALARY", amount="1,500.00", transaction_date="2023-07-02", polarity="CR"),
        Transaction(description="ATM", amount="50.00", transaction_date="2023-07-03", polarity="DR"),
    ]
    with patch("webapp.app.process_files", return_value=[statement]):
        app_test.run()
        assert not app_test.exception
        # checking accounts come first for bank account statements
        assert app_test.selectbox[0].options[0] == "Everyday (checking, SGD)"

        app_test.selectbox[0].select_index(0)
        app_test.checkbox[0].check()
        app_test.button[0].click().run()

    (payload,) = sure.imports
    assert payload["account_id"] == "bank-2"
    assert payload["publish"] == "true"
    rows = list(csv.DictReader(io.StringIO(payload["raw_file_content"])))
    assert [row["amount"] for row in rows] == ["1500.00", "-50.00"]
    assert "Sure is importing them now" in app_test.success[0].value


def test_app_hides_sure_when_not_configured(monkeypatch, app_test):
    monkeypatch.setenv("SURE_API_KEY", "")
    app_test.run()
    assert not app_test.exception
    assert not app_test.selectbox
