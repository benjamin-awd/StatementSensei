import hashlib
from collections import Counter

import streamlit as st

from webapp.models import ProcessedFile, SafetyCheck
from webapp.sure import SureAccount, SureClient, SureError, SureSettings, send_statement, to_csv


def show_sure_export(files: list[ProcessedFile]) -> None:
    """Show a form that sends each statement to a credit card or checking account in Sure, if Sure is configured."""
    settings = SureSettings()
    if not settings.is_configured:
        return

    client = SureClient.from_settings(settings)
    st.subheader("Send to Sure")
    try:
        accounts = get_accounts(client, client.url)
    except SureError as err:
        st.error(str(err))
        return

    if not accounts:
        st.info("No credit card or checking accounts found in Sure. Add one there first, then reload this page.")
        return

    with st.form("sure_export"):
        choices = [pick_account(index, file, accounts) for index, file in enumerate(files)]
        publish = st.checkbox(
            "Import immediately",
            help="Otherwise, the transactions are sent as a draft for you to review and publish in Sure.",
        )
        submitted = st.form_submit_button("Send to Sure")

    if not submitted:
        return

    chosen = [(file, account) for file, account in zip(files, choices, strict=True) if account]
    if not chosen:
        st.warning("Pick an account for at least one statement")
    for file, account in chosen:
        send_file(client, file, account, publish=publish)


@st.cache_data(ttl=60, show_spinner="Loading accounts from Sure")
def get_accounts(_client: SureClient, url: str) -> list[SureAccount]:  # noqa: ARG001 (url is the cache key)
    return [account for account in _client.list_accounts() if account.is_credit_card or account.is_checking]


def label_accounts(accounts: list[SureAccount]) -> dict[str, SureAccount]:
    """Give each account a unique label, since streamlit can't tell apart options with the same label."""
    names = [
        f"{account.name} ({'checking' if account.is_checking else 'credit card'}, {account.currency})"
        for account in accounts
    ]
    counts = Counter(names)
    return {
        name if counts[name] == 1 else f"{name} - {account.id}": account
        for name, account in zip(names, accounts, strict=True)
    }


def pick_account(index: int, file: ProcessedFile, accounts: list[SureAccount]) -> SureAccount | None:
    # the statement type can be misdetected, so list the likely accounts first instead of hiding the others
    is_debit = file.metadata.statement_type == "debit"
    accounts_by_label = label_accounts(sorted(accounts, key=lambda account: account.is_checking != is_debit))
    label = st.selectbox(
        f"Account for {file.metadata.file_name}",
        options=list(accounts_by_label),
        index=None,
        placeholder="Don't send",
        key=f"sure_account_{index}_{file.metadata.file_name}",
    )
    notes = [f"{len(file.new_transactions)} transactions"]
    notes += [f"leaving out “{tx.description}” ({tx.amount:,.2f})" for tx in file.previous_balances]
    st.caption(", ".join(notes))
    st.caption(f"This looks like a {'bank account' if is_debit else 'credit card'} statement")
    if file.metadata.safety_check is SafetyCheck.FAILED:
        st.caption("⚠️ The safety check failed, so this will be sent as a draft")
    return accounts_by_label.get(label)


def send_file(client: SureClient, file: ProcessedFile, account: SureAccount, *, publish: bool) -> None:
    file_name = file.metadata.file_name
    # drafts aren't deduplicated by Sure, so remember what was sent in this session
    sent = st.session_state.setdefault("sure_sent", set())
    fingerprint = (account.id, hashlib.sha256(to_csv(file.new_transactions).encode()).hexdigest())
    if fingerprint in sent:
        st.info(f"{file_name} was already sent to {account.name}")
        return

    try:
        with st.spinner(f"Sending {file_name}"):
            result = send_statement(client, file, account.id, publish=publish)
    except SureError as err:
        st.error(f"{file_name}: {err}")
        return

    sent.add(fingerprint)
    if result.published:
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {account.name}. Sure is importing them now."
        )
    else:
        st.success(
            f"Sent {result.rows_count} transactions from {file_name} to {account.name} as a draft. "
            f"[Review and publish it in Sure]({client.imports_url})"
        )
