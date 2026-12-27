# Third-party notices

The gateway ships no third-party fonts or images. The OAuth pages use the system font stack and a
logo drawn for this project. Python dependencies are listed in `requirements.txt` and keep their own licenses.

## Test fixtures

`tests/fixtures/chatgpt_client.json` and `tests/fixtures/chatgpt_jwks_public.json` are copies of the
public OAuth client metadata and public signing key that ChatGPT publishes for MCP connectors. They
contain no secrets. They belong to their publisher and are used only to test client registration.
