# pylint: disable=no-name-in-module
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pandas as pd
import pymupdf
import pytest
from monopoly.statements import Transaction
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

from webapp.app import app
from webapp.helpers import create_df, format_currency, update_transactions
from webapp.models import ProcessedFile, TransactionMetadata


def create_uploaded_file(file_name):
    with open(f"tests/fixtures/{file_name}", "rb") as f:
        raw_file = f.read()

    file_id = str(uuid4())

    record = UploadedFileRec(file_id=file_id, name=file_name, type="application/pdf", data=raw_file)
    upload_url = f"/_stcore/upload_file/{uuid4()}/{file_id}"
    file_urls = FileURLs(upload_url=upload_url, delete_url=upload_url)

    return UploadedFile(record, file_urls)


@pytest.fixture()
def uploaded_file():
    return create_uploaded_file("example_statement.pdf")


@pytest.fixture()
def protected_file():
    return create_uploaded_file("protected_example_statement.pdf")


def test_app(uploaded_file):
    with patch("webapp.app.get_files") as get_files:
        get_files.return_value = [uploaded_file]
        df = app()

    expected_df = pd.read_csv("tests/fixtures/example_statement.csv")

    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[us]")
    df = df[["description", "amount", "date", "bank"]]
    expected_df["date"] = pd.to_datetime(expected_df["date"]).astype("datetime64[us]")
    assert df.equals(expected_df)


def test_unlock_protected(protected_file):
    os.environ["PDF_PASSWORDS"] = '["foobar123"]'
    with patch("webapp.app.get_files") as get_files:
        get_files.return_value = [protected_file]
        df = app()

    expected_df = pd.read_csv("tests/fixtures/example_statement.csv")

    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[us]")
    df = df[["description", "amount", "date", "bank"]]
    expected_df["date"] = pd.to_datetime(expected_df["date"]).astype("datetime64[us]")

    assert df.equals(expected_df)


CONVERT = "pages/0_convert.py"
VISUALIZATIONS = "pages/1_visualizations.py"


def statement(name):
    with open("tests/fixtures/example_statement.pdf", "rb") as f:
        return (name, f.read(), "application/pdf")


@pytest.fixture()
def at():
    at = AppTest.from_file("../webapp/app.py", default_timeout=60).run()
    at.file_uploader[0].set_value([statement("a.pdf")]).run()
    assert not at.exception
    return at


def edit(at, edited_rows=None, deleted_rows=None):
    """Send edits in the format the browser uses."""
    key = f"transactions_{at.session_state['editor_version']}"
    at.session_state[key] = {
        "edited_rows": edited_rows or {},
        "added_rows": [],
        "deleted_rows": deleted_rows or [],
    }
    at.run()
    assert not at.exception


def test_edits_survive_reruns_and_page_changes(at):
    rows = len(at.session_state["df"])
    edit(at, {1: {"description": "edited", "amount": 1.5}}, deleted_rows=[0])

    for _ in range(2):
        at.run()
        assert len(at.session_state["df"]) == rows - 1

    at.switch_page(VISUALIZATIONS).run()
    assert not at.exception
    at.switch_page(CONVERT).run()
    assert not at.exception

    df = at.session_state["df"]
    assert len(df) == rows - 1
    assert df.iloc[0]["description"] == "edited"
    assert df.iloc[0]["amount"] == 1.5


def test_adding_and_removing_files(at):
    rows = len(at.session_state["df"])

    at.file_uploader[0].set_value([statement("a.pdf"), statement("b.pdf")]).run()
    assert not at.exception
    assert len(at.session_state["df"]) == 2 * rows

    at.file_uploader[0].set_value([statement("b.pdf")]).run()
    assert not at.exception
    assert len(at.session_state["df"]) == rows


def test_visualizations_filter_by_date(at):
    at.switch_page(VISUALIZATIONS).run()
    assert not at.exception
    assert [m.value for m in at.metric][2] == "-$702"

    first, _ = at.date_input[0].value
    at.date_input[0].set_value((first, first)).run()
    assert not at.exception
    assert [m.value for m in at.metric][2] == "$0"


def test_visualizations_with_every_row_deleted(at):
    edit(at, deleted_rows=list(range(len(at.session_state["df"]))))
    at.switch_page(VISUALIZATIONS).run()
    assert not at.exception
    assert not at.metric


@pytest.mark.parametrize(
    ("amount", "expected"), [(-702.1, "-$702.10"), (1234.5, "$1,234.50"), (0, "$0.00"), (-0.001, "$0.00")]
)
def test_format_currency(amount, expected):
    assert format_currency(amount) == expected


def test_edits_kept_for_files_still_uploaded():
    file = ProcessedFile(
        [Transaction(description="coffee", amount=-4, transaction_date="2023-07-02")],
        TransactionMetadata("GenericBank"),
    )
    state = {}
    with patch("webapp.helpers.st.session_state", state):
        update_transactions({"a": file})
        state["df"].loc[0, "description"] = "edited"
        update_transactions({"a": file, "b": file})
        assert list(state["df"]["description"]) == ["edited", create_df("b", file).loc[0, "description"]]
        update_transactions({"b": file})
        assert list(state["df"]["file_id"]) == ["b"]


def scan(pages, *, blank=False):
    """Turn pages into images, like a scanned statement with no text layer."""
    scanned = pymupdf.open()
    for page in pages:
        new_page = scanned.new_page(width=page.rect.width, height=page.rect.height)
        if not blank:
            new_page.insert_image(new_page.rect, stream=page.get_pixmap(dpi=300).tobytes("png"))
    return scanned.tobytes()


def upload(content):
    at = AppTest.from_file("../webapp/app.py", default_timeout=120).run()
    at.file_uploader[0].set_value([("scanned.pdf", content, "application/pdf")]).run()
    assert not at.exception
    return at


def test_scanned_statement_uses_ocr():
    with pymupdf.open("tests/fixtures/example_statement.pdf") as statement:
        at = upload(scan(statement))

    expected = pd.read_csv("tests/fixtures/example_statement.csv")
    # descriptions can differ slightly, but every amount and its sign has to survive
    assert sorted(at.session_state["df"]["amount"]) == sorted(expected["amount"])
    assert any("OCR" in warning.value for warning in at.warning)


def test_scan_without_text_shows_an_error():
    with pymupdf.open("tests/fixtures/example_statement.pdf") as statement:
        at = upload(scan([statement[0]], blank=True))

    assert "scanned.pdf" in at.error[0].value
    assert "df" not in at.session_state


def test_imports_this_checkout_over_an_installed_copy(tmp_path):
    """Community Cloud keeps an old copy in site-packages after a code-only deploy."""
    stale = tmp_path / "webapp"
    stale.mkdir()
    (stale / "__init__.py").touch()
    (stale / "helpers.py").write_text("raise ImportError('stale copy')")
    app_path = Path("webapp/app.py").resolve()
    script = f"import runpy; runpy.run_path({str(app_path)!r}); import webapp.helpers; print(webapp.helpers.__file__)"
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip().endswith(str(app_path.parent / "helpers.py"))


@pytest.mark.parametrize("token", ["", "abc123"])
def test_analytics_only_with_token(token):
    at = AppTest.from_file("../webapp/app.py", default_timeout=60)
    if token:
        at.secrets["CF_ANALYTICS_TOKEN"] = token
    at.run()
    assert not at.exception
    assert any("cloudflareinsights" in html.proto.body for html in at.get("html")) == bool(token)

    at.switch_page("pages/2_about.py").run()
    assert not at.exception
    assert any("Cloudflare Web Analytics" in markdown.value for markdown in at.markdown) == bool(token)
