#!/bin/zsh
# Builds the "PDF Accessibility" app (launcher plus menu bar icon) and puts it in /Applications.
# The old app is kept in mac/build/ first. Doesn't start or stop the tool or Ollama.
set -euo pipefail
cd "$(dirname "$0")"
APP_NAME="PDF Accessibility"
DEST="/Applications/$APP_NAME.app"
BUILD="build"
APP="$BUILD/$APP_NAME.app"

mkdir -p "$BUILD"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -o "$APP/Contents/MacOS/PDFAccessibility" PDFAccessibility.swift

# Keep the icon the current app uses (the AppleScript applet's applet.icns), if there is one.
ICON_SRC=""
for f in "$DEST/Contents/Resources/applet.icns" "$DEST/Contents/Resources/AppIcon.icns" \
         "$BUILD/$APP_NAME (old).app/Contents/Resources/applet.icns"; do
  [[ -f "$f" ]] && { ICON_SRC="$f"; break; }
done
[[ -n "$ICON_SRC" ]] && cp "$ICON_SRC" "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>local.pdfaccessibilitytool.launcher</string>
  <key>CFBundleExecutable</key><string>PDFAccessibility</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.0</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
PLIST
codesign --force --sign - "$APP"

# Quit a running copy of the new launcher (the tool itself keeps running).
pkill -x PDFAccessibility 2>/dev/null || true
if [[ -d "$DEST" && ! -d "$BUILD/$APP_NAME (old).app" ]]; then
  cp -R "$DEST" "$BUILD/$APP_NAME (old).app"
fi
rm -rf "$DEST"
cp -R "$APP" "$DEST"
touch "$DEST"
echo "Installed $DEST. Open it to see the menu bar icon."
