#!/bin/bash
# Installs Golos on a Mac with Apple Silicon: everything it needs goes into this folder, the app into ~/Applications.
# Safe to run again, for example after "git pull". Needs no administrator rights.
#   ./install.sh             build and open
#   ./install.sh --no-open   build only
set -euo pipefail

die() { printf '\nОшибка: %s\n' "$*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }

[ "$(uname -s)" = Darwin ] || die "этот скрипт для macOS. На Windows запустите install.ps1."
[ "$(id -u)" != 0 ] || die "запустите без sudo."
[ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] ||
    die "нужен Mac с Apple Silicon (M1 или новее). Для Intel нет готовых библиотек распознавания."
if [ "$(uname -m)" != arm64 ]; then  # a terminal running under Rosetta
    exec /usr/bin/arch -arm64 /bin/bash "$0" "$@"
fi
macos=$(sw_vers -productVersion)
[ "${macos%%.*}" -ge 14 ] || die "нужна macOS 14 или новее, а здесь $macos."

open_app=1
for arg in "$@"; do
    case "$arg" in
        --no-open) open_app=0 ;;
        *) die "неизвестный параметр: $arg" ;;
    esac
done

root=$(cd "$(dirname "$0")" && pwd -P)
cd "$root"
case "$root/" in
    "$HOME/Desktop/"* | "$HOME/Documents/"* | "$HOME/Downloads/"* | "$HOME/Library/Mobile Documents/"*)
        printf 'Внимание: папка проекта лежит в %s. macOS отдельно спросит, можно ли Golos её читать.\n' "$root"
        printf 'Лучше перенести её, например в %s, и запустить install.sh там.\n' "$HOME/golos" ;;
esac
bundle_id=com.golos.dictation  # keep: permissions and start at login belong to it (golos/ui/autostart_mac.py)
app="$HOME/Applications/Golos.app"
tools="$root/.tools"
venv="$root/.venv"
export PIP_DISABLE_PIP_VERSION_CHECK=1
if [ -r /etc/ssl/cert.pem ]; then export SSL_CERT_FILE="${SSL_CERT_FILE:-/etc/ssl/cert.pem}"; fi

/usr/bin/xcrun --find clang >/dev/null 2>&1 ||
    die "нужны Command Line Tools от Apple. Выполните: xcode-select --install, дождитесь конца установки и запустите install.sh снова."

step "Python"
python=""
libpython=""
for candidate in python3.14 python3.13 python3.12 \
    /opt/homebrew/bin/python3.14 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12; do
    found=$(command -v "$candidate" 2>/dev/null) || continue
    if libpython=$("$found" packaging/find_libpython.py 2>/dev/null); then python="$found"; break; fi
done
if [ -z "$python" ]; then
    uv=$(command -v uv 2>/dev/null || true)
    if [ -z "$uv" ]; then
        uv="$tools/uv"
        if [ ! -x "$uv" ]; then
            curl -LsSf https://astral.sh/uv/0.14.0/install.sh -o "${TMPDIR:-/tmp}/golos-uv.sh" ||
                die "не удалось скачать uv. Проверьте интернет."
            UV_UNMANAGED_INSTALL="$tools" sh "${TMPDIR:-/tmp}/golos-uv.sh"
        fi
    fi
    export UV_PYTHON_INSTALL_DIR="$tools/python"
    "$uv" python install --no-bin 3.14
    python=$("$uv" python find --managed-python 3.14)
    libpython=$("$python" packaging/find_libpython.py) || die "Python от uv не подошёл."
fi
"$python" --version
printf '%s\n' "$libpython"

step "Библиотеки"
# A virtual environment made by another Python would load the wrong library.
if [ "$("$venv/bin/python" packaging/find_libpython.py 2>/dev/null || true)" != "$libpython" ]; then
    "$python" -m venv --clear "$venv"
fi
"$venv/bin/python" -m pip install --quiet -r requirements.txt

step "llama.cpp"
"$venv/bin/python" -c 'from golos.llama import llama_binary; print(llama_binary())' ||
    printf 'Не скачалось сейчас. Golos попробует ещё раз при запуске.\n'

step "Golos.app"
work=$(mktemp -d "${TMPDIR:-/tmp}/golos.XXXXXX")
trap 'rm -rf "$work"' EXIT
new="$work/Golos.app"
mkdir -p "$new/Contents/MacOS" "$new/Contents/Resources"
"$venv/bin/python" - "$work/paths.h" "$app" "$root" "$venv/bin/python" "$libpython" <<'PY'
import json, sys
names = ("GOLOS_APP", "GOLOS_ROOT", "GOLOS_PYTHON", "GOLOS_LIBPYTHON")
with open(sys.argv[1], "w", encoding="utf-8") as f:
    for name, value in zip(names, sys.argv[2:], strict=True):
        f.write(f"#define {name} {json.dumps(value, ensure_ascii=False)}\n")
PY
cat > "$new/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>$bundle_id</string>
    <key>CFBundleName</key><string>Golos</string>
    <key>CFBundleDisplayName</key><string>Golos</string>
    <key>CFBundleExecutable</key><string>Golos</string>
    <key>CFBundleIconFile</key><string>Golos</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleShortVersionString</key><string>2.0</string>
    <key>CFBundleVersion</key><string>2</string>
    <key>CFBundleDevelopmentRegion</key><string>ru</string>
    <key>LSMinimumSystemVersion</key><string>14.0</string>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>Golos слушает микрофон, пока вы держите клавишу диктовки, и превращает речь в текст на этом Mac.</string>
</dict>
</plist>
PLIST
# macOS ties permissions to the exact contents of the app, so replace it only when it really has to change.
build_id=$(cat packaging/launcher.c "$work/paths.h" "$new/Contents/Info.plist" | shasum -a 256 | cut -d' ' -f1)
if [ "$(cat "$app/Contents/Resources/build-id" 2>/dev/null || true)" = "$build_id" ] &&
    codesign --verify --strict "$app" 2>/dev/null; then
    printf 'Без изменений, разрешения сохраняются.\n'
else
    xcrun clang -arch arm64 -mmacosx-version-min=14.0 -O2 -Wall -I "$work" \
        -o "$new/Contents/MacOS/Golos" packaging/launcher.c
    "$venv/bin/python" packaging/make_iconset.py "$work/Golos.iconset"
    iconutil --convert icns --output "$new/Contents/Resources/Golos.icns" "$work/Golos.iconset"
    printf '%s\n' "$build_id" > "$new/Contents/Resources/build-id"
    codesign --force --sign - --identifier "$bundle_id" "$new"
    codesign --verify --strict "$new"
    if [ -d "$app" ]; then
        rebuilt=1
        # Only our own app is ever put at this path; still, never delete something else.
        [ "$(defaults read "$app/Contents/Info" CFBundleIdentifier 2>/dev/null || true)" = "$bundle_id" ] ||
            die "$app уже есть, и это другая программа. Переименуйте её."
        pkill -f "^$app/Contents/MacOS/Golos" 2>/dev/null || true
        rm -rf "$app"
    else
        rebuilt=0
    fi
    mkdir -p "$HOME/Applications"
    mv "$new" "$app"
    if [ "$rebuilt" = 1 ]; then
        # The old permission no longer counts, but would stay in System Settings looking as if it did.
        tccutil reset Accessibility "$bundle_id" >/dev/null 2>&1 || true
        printf 'Приложение пересобрано: macOS попросит разрешения заново.\n'
    fi
fi
printf '%s\n' "$app"

if [ "$open_app" = 1 ]; then
    # A copy that is already running still has the old code.
    if pkill -f "^$app/Contents/MacOS/Golos" 2>/dev/null; then sleep 2; fi
    open "$app"
    printf '\nГотово. Значок Golos в строке меню сверху. Дальше следуйте подсказкам в окне приложения.\n'
else
    printf '\nГотово.\n'
fi
