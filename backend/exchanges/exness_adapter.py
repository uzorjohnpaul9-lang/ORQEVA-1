import requests

from backend.exchanges.mt5_adapter import MT5Adapter


class ExnessAdapter(MT5Adapter):
    name = "exness"
    display_name = "Exness"

    key_label = "MT5 account"
    key_hint = "Your Exness MT5 account number, e.g. 12345678"
    secret_label = "MT5 password"
    server_label = "MT5 server"
    server_hint = "From the MT5 login window, e.g. Exness-MT5Real8"

    profile_label = "Exness"
    bridge_url_env = "EXNESS_BRIDGE_URL"
    bridge_token_env = "EXNESS_BRIDGE_TOKEN"
    default_server_env = "EXNESS_MT5_SERVER"
    requests_module = "backend.exchanges.exness_adapter"
