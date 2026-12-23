# pylint: disable=unsubscriptable-object

import pandas as pd
import streamlit as st
from monopoly.banks import BankDetector, banks
from monopoly.generic import GenericBank
from monopoly.pdf import MissingOCRError, PdfDocument, PdfParser
from monopoly.pipeline import Pipeline
from monopoly.statements.base import SafetyCheckError
from pydantic import SecretStr

from webapp.models import Notice, ProcessedFile, TransactionMetadata

NOTICE_ICONS = {"error": "❗", "warning": "⚠️"}


def build_pipeline(document: PdfDocument, password: str | None = None) -> tuple[Pipeline, PdfParser]:
    analyzer = BankDetector(document)
    bank = analyzer.detect_bank(banks) or GenericBank
    parser = PdfParser(bank, document)
    pipeline = Pipeline(parser, passwords=[SecretStr(password)])
    return pipeline, parser


def parse_bank_statement(document: PdfDocument, password: str | None = None) -> ProcessedFile:
    try:
        pipeline, parser = build_pipeline(document, password)
    except MissingOCRError:
        st.info(f"No text found - {document.name}. Attempting to apply OCR.")
        with st.spinner(f"Adding OCR layer for {document.name}"):
            analyzer = BankDetector(document)
            bank = analyzer.detect_bank(banks) or GenericBank
            # certain PDFs have strange formats that can break the OCR,
            # so they need to be cropped before further processing
            if cropbox := bank.pdf_config.page_bbox:
                for page in document:
                    page.set_cropbox(cropbox)

            document = PdfParser.apply_ocr(document)
            pipeline, parser = build_pipeline(document, password)

    # skip initial safety check, and handle it outside the pipeline
    # so that we can raise a warning and still show transactions
    statement = pipeline.extract(safety_check=False)
    bank_name = parser.bank.__name__

    notices = []
    if statement.config.safety_check:
        try:
            statement.perform_safety_check()
        except SafetyCheckError:
            notices.append(
                Notice("error", f"Safety check failed for {document.name}, transactions are incorrect or missing")
            )
    if not statement.config.safety_check:
        notices.append(
            Notice(
                "warning",
                f"{bank_name} {statement.config.statement_type} statements have no safety check, "
                "please review your transactions and proceed with caution",
            )
        )

    if bank_name == "GenericBank":
        notices.append(Notice("warning", "Unrecognized bank - using generic parser"))

    metadata = TransactionMetadata(bank_name)
    return ProcessedFile(pipeline.transform(statement), metadata, notices)


def show_notices(processed_file: ProcessedFile) -> None:
    for notice in processed_file.notices:
        getattr(st, notice.level)(notice.message, icon=NOTICE_ICONS[notice.level])


def create_df(file_id: str, file: ProcessedFile) -> pd.DataFrame:
    df = pd.DataFrame(file)[["date", "description", "amount"]]
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["bank"] = file.metadata.bank_name
    df["file_id"] = file_id
    return df


def update_transactions(processed_files: dict[str, ProcessedFile]) -> None:
    """Rebuild the transactions when files are added or removed, keeping edits to files that are still uploaded."""
    loaded_ids = st.session_state.get("loaded_file_ids", [])
    if list(processed_files) == loaded_ids:
        return

    current = st.session_state.get("df")
    dataframes = [
        current[current["file_id"] == file_id] if file_id in loaded_ids else create_df(file_id, file)
        for file_id, file in processed_files.items()
    ]
    st.session_state["df"] = pd.concat(dataframes, ignore_index=True)
    st.session_state["loaded_file_ids"] = list(processed_files)
    # a new key gives the editor a clean slate, as its stored edits refer to the old rows
    st.session_state["editor_version"] = st.session_state.get("editor_version", 0) + 1


def format_currency(amount: float) -> str:
    sign = "-" if round(amount, 2) < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def show_df() -> pd.DataFrame:
    key = f"transactions_{st.session_state.get('editor_version', 0)}"
    # The editor replays its edits on top of its input, so the input has to stay the same between
    # reruns. Streamlit drops the edits when the user visits another page, so start from the edited copy then.
    if key not in st.session_state:
        st.session_state["editor_input"] = st.session_state["df"]

    st.caption("Double-click a cell to edit it, or select rows to delete them. The CSV and charts use your changes.")
    df = st.data_editor(
        st.session_state["editor_input"],
        key=key,
        num_rows="delete",
        hide_index=True,
        column_order=["date", "description", "amount", "bank"],
        column_config={
            "date": st.column_config.DateColumn("Date", required=True),
            "description": st.column_config.TextColumn("Description"),
            "amount": st.column_config.NumberColumn("Amount", format="localized", step=0.01, required=True),
            "bank": st.column_config.TextColumn("Bank", disabled=True),
            "file_id": None,
        },
    )
    st.session_state["df"] = df

    st.write(f"Total Balance: {format_currency(df['amount'].sum())}")
    csv_df = df[["date", "description", "amount", "bank"]].rename(columns=str.title)
    st.download_button(
        label="Download CSV",
        data=csv_df.to_csv(index=False).encode("utf-8"),
        file_name="transactions.csv",
        mime="text/csv",
        on_click="ignore",
    )
    return df
