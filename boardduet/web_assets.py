"""Single allowlist for HTTP serving, distribution packaging and smoke tests."""

WEB_FILES = {
    "/": "text/html",
    "/boardduet.svg": "image/svg+xml",
    "/via-usb-hub.png": "image/png",
    "/app.css": "text/css",
    "/home.css": "text/css",
    "/keyboard.svg": "image/svg+xml",
    "/home.js": "text/javascript",
    "/app.js": "text/javascript",
    "/diagnostics.js": "text/javascript",
    "/guide.js": "text/javascript",
    "/folders.js": "text/javascript",
    "/collaboration.js": "text/javascript",
    "/workstation.js": "text/javascript",
    "/firmware.js": "text/javascript",
    "/session.js": "text/javascript",
    "/vendor/xterm.mjs": "text/javascript",
    "/vendor/addon-fit.mjs": "text/javascript",
    "/vendor/xterm.css": "text/css",
}
