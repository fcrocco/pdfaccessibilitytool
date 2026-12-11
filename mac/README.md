# Mac launcher and menu bar icon

`install-launcher.sh` builds the **PDF Accessibility** app in /Applications from `PDFAccessibility.swift`
(needs Xcode or the Command Line Tools) and keeps the previous app in `mac/build/`.

Clicking the app starts the tool with `~/pdfaccessibilitytool/run-server.sh` if it isn't already answering at
http://127.0.0.1:8000/healthz, opens http://localhost:8000, and then stays in the menu bar:

| Icon | Meaning |
|---|---|
| Solid figure, green dot | Running |
| Yellow dot | Starting or stopping |
| Faded figure, empty circle | Stopped |

The menu opens the tool, starts it, or stops it (after a confirmation). Stopping ends only the uvicorn server and
its `caffeinate` wrapper; Ollama and Tailscale are left alone. Quitting the icon leaves the tool running.
`run-server.sh` lives only on the Mac (it holds the live settings), so it is not in the repository.
