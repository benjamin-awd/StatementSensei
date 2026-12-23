import pandas as pd
import plotly.graph_objs as go
import streamlit as st


def select_dates(df: pd.DataFrame) -> pd.DataFrame:
    """Filter transactions with a date range picker that covers every transaction by default."""
    dates = pd.to_datetime(df["date"])
    first, last = dates.min().date(), dates.max().date()

    # presets count back from the latest transaction, since statements are often months old
    presets = {"All": (first, last)}
    for label, months in {"Last month": 1, "Last 3 months": 3, "Last 6 months": 6, "Last 12 months": 12}.items():
        start = (pd.Timestamp(last) - pd.DateOffset(months=months) + pd.DateOffset(days=1)).date()
        if start > first:
            presets[label] = (start, last)

    selected = st.date_input(
        "Date range",
        value=(first, last),
        min_value=first,
        max_value=last,
        # reset the selection when the transactions cover a different period
        key=f"date_range_{first}_{last}",
        quick_select_options=presets,
        width=300,
    )
    if len(selected) != 2:  # noqa: PLR2004
        st.info("Select an end date to see your cash flow.")
        st.stop()

    start, end = selected
    return df[dates.between(pd.Timestamp(start), pd.Timestamp(end))]


def show_stacked_bar_chart(df: pd.DataFrame):
    # the savings line needs to contrast with the page background
    savings_color = "white" if st.context.theme.type == "dark" else "black"

    income_trace = go.Bar(
        x=df.index,
        y=df["Income"],
        name="Income",
        marker={"color": "#00CEAA", "cornerradius": 10},
        hovertext=[f"${s:,.2f}" for s in df["Income"]],
        hoverinfo="text+name",
        offsetgroup=0,
    )

    expenses_trace = go.Bar(
        x=df.index,
        y=-df["Expenses"],
        name="Expenses",
        marker={"color": "#F63366", "cornerradius": 10},
        hovertext=[f"${s:,.2f}" for s in df["Expenses"]],
        hoverinfo="text+name",
        offsetgroup=0,
    )

    savings_trace = go.Scatter(
        x=df.index,
        y=df["Income"] - df["Expenses"],
        name="Savings",
        mode="lines",
        line={"color": savings_color, "width": 4},
        hoverinfo="text+name",
        text=[f"${s:,.2f}" for s in df["amount"]],
    )

    layout = go.Layout(
        margin={"t": 20},
        xaxis={"title": "Month", "showgrid": False, "dtick": "M1"},
        yaxis={
            "title": "Amount",
            "showgrid": False,
            "zeroline": True,
            "zerolinecolor": "#EFEFEF",
            "zerolinewidth": 2,
            "tickformat": "$~s",
        },
        barmode="relative",
        hovermode="x unified",
        bargap=0.5,
        showlegend=False,
    )

    fig = go.Figure(data=[income_trace, expenses_trace, savings_trace], layout=layout)
    with st.card("Cash flow", icon=":material/bar_chart:"):
        st.plotly_chart(fig)

    total_income = round(df["Income"].sum())
    total_expenses = round(df["Expenses"].sum())
    total_savings = round(df["amount"].sum())

    # Avoid division by zero
    savings_rate = total_savings / total_income * 100 if total_income > 0 else 0
    formatted_total_savings = f"-${abs(total_savings):,}" if total_savings < 0 else f"${total_savings:,}"

    with st.card("Summary", icon=":material/account_balance_wallet:"):
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Income", f"${total_income:,}")
        col2.metric("Expenses", f"${total_expenses:,}")
        col3.metric("Total Savings", formatted_total_savings)
        col4.metric("Savings Rate", f"{savings_rate:.2f}%")


st.markdown("# Visualizations")

if "df" in st.session_state and not st.session_state["df"].empty:
    df: pd.DataFrame = select_dates(st.session_state["df"])
    if df.empty:
        st.info("No transactions in this date range.")
        st.stop()

    df = df.set_index(pd.to_datetime(df["date"]))
    df["Income"] = df["amount"].clip(lower=0)
    df["Expenses"] = df["amount"].clip(upper=0).abs()
    df = df[["amount", "Income", "Expenses"]].resample("MS").sum()

    show_stacked_bar_chart(df)
else:
    st.page_link("pages/0_convert.py", label="Convert a bank statement", icon=":material/arrow_forward:")
