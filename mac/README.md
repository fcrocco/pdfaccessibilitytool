# Mac launcher and menu bar icon

`install-launcher.sh` builds the **PDF Accessibility** app in /Applications from `PDFAccessibility.swift`
(needs Xcode or the Command Line Tools) and keeps the previous app in `mac/build/`. The icon comes from
`AppIcon.png` (drawn from `AppIcon.svg`: a bright red PDF page with white letters and a solid white access figure in a light blue circle, on a blue that fades from the badge color to midnight blue).

Clicking the app starts the tool with `~/pdfaccessibilitytool/run-server.sh` if it isn't already answering at
http://127.0.0.1:8000/healthz, opens http://localhost:8000, and then stays in the menu bar:

| Icon | Meaning |
|---|---|
| Solid figure, green dot | Running |
| Yellow dot | Starting or stopping |
| Faded figure, empty circle | Stopped |

The menu opens the tool, starts it, or stops it (after a confirmation). Stopping ends only the uvicorn server and
its `caffeinate` wrapper; Ollama and Tailscale are left alone. While the tool is starting or running, the app also shows in the Dock with the usual
running dot; when the tool stops, it leaves the Dock. Quitting the app (Dock, Command-Q, or the menu) stops the
tool after a confirmation.
`run-server.sh` lives only on the Mac (it holds the live settings), so it is not in the repository.
