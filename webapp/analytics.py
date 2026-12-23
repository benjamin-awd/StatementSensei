import json

import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

BEACON_URL = "https://static.cloudflareinsights.com/beacon.min.js"


def analytics_token() -> str:
    """Site token for Cloudflare Web Analytics. Only the hosted app has this secret, so other copies send nothing."""
    try:
        return st.secrets.get("CF_ANALYTICS_TOKEN", "")
    except StreamlitSecretNotFoundError:
        return ""


def add_analytics() -> None:
    """Count page views, without cookies. Nothing about uploaded statements is sent."""
    token = analytics_token()
    if not token:
        return

    config = json.dumps(json.dumps({"token": token}))
    # added to <head> once per visit, as Streamlit can re-insert this element on reruns
    st.html(
        f"""<script>
        if (!document.querySelector("script[data-cf-beacon]")) {{
            const script = document.createElement("script");
            script.src = "{BEACON_URL}";
            script.dataset.cfBeacon = {config};
            document.head.append(script);
        }}
        </script>""",
        unsafe_allow_javascript=True,
    )
