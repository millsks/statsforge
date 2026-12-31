"""What keeps a published page away from the person who reads it. A browser test uses it too, so it imports nothing."""

# For the page itself. ``sandbox`` without allow-same-origin gives it an origin of its own, so it can't use the
# reader's sign-in or read anything else here. The rest stops it from loading or sending anything.
FRAME = "allow-scripts allow-downloads"
SEALED = "; ".join(
    [
        f"sandbox {FRAME}",
        "default-src 'none'",
        "script-src 'unsafe-inline' 'unsafe-eval' blob:",
        "worker-src blob:",
        "style-src 'unsafe-inline'",
        "img-src data: blob:",
        "font-src data:",
        "connect-src data: blob:",
        "form-action 'none'",
        "base-uri 'none'",
        "frame-ancestors 'self'",
    ]
)
