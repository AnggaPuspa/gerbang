"""English gateway messages (OAuth pages and JSON tool errors)."""

MESSAGES = {
    "html.lang": "en",
    # login
    "login.title": "Sign in",
    "login.lead": "Enter the password to continue.",
    "login.password": "Password",
    "login.submit": "Sign in",
    "login.error": "Wrong password or too many attempts. Try again later.",
    # consent
    "consent.title": "Allow access",
    "consent.heading": "Allow access?",
    "consent.lead": "This application is asking for access to your memory.",
    "consent.verified": "Verified domain: {host}",
    "consent.unverified": (
        "This application's name is not verified. Continue only if you started "
        "this connection yourself."
    ),
    "consent.local": "The result of your approval is sent to an application on this device (localhost).",
    "consent.row.app": "Application",
    "consent.row.origin": "Client origin",
    "consent.row.redirect": "Redirects to",
    "consent.row.resource": "Resource",
    "consent.row.scopes": "Permissions",
    "consent.approve": "Allow",
    "consent.deny": "Deny",
    "scope.mcp": "Read and write your memory through MCP tools.",
    # client details
    "client.origin_dcr": "registered client (DCR), name not verified",
    "client.id": "Client ID",
    "client.registered": "Registered",
    # errors
    "error.title": "Invalid request",
    "error.hint": "Start over from the application.",
    "error.unknown_client": "Unknown client.",
    "error.redirect_mismatch": "redirect_uri does not match the client.",
    "error.too_many": "Too many requests.",
    "error.busy": "Server busy. Try again later.",
    "error.too_large": "Request too large.",
    "error.session_expired": "Session expired. Start over from the application.",
    # LMS tool errors (JSON-RPC tool results)
    "lms.unavailable": "The LMS service is unavailable, try again later.",
    "lms.rate_limited": "Too many LMS requests. Try again in {wait} seconds.",
}
