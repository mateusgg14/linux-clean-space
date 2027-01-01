<p align="center">
  <img src="assets/icons/linux-clean-space-128.png" width="96" height="96" alt="Linux Clean Space icon">
</p>

<h1 align="center">Linux Clean Space</h1>

<p align="center">
  <strong>Storage manager and safe cleanup for Linux.</strong><br>
  See what is taking up space, clean only recreatable files, and look after your disk's health.
</p>

<p align="center">
  <a href="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/mateusgg14/linux-clean-space/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/mateusgg14/linux-clean-space/releases"><img alt="Release" src="https://img.shields.io/github/v/release/mateusgg14/linux-clean-space?label=release&color=blue"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <img alt="Platform" src="https://img.shields.io/badge/platform-Linux-orange.svg">
  <img alt="Made with AI" src="https://img.shields.io/badge/made%20with-AI-purple.svg">
</p>

<p align="center">🤖 <strong>Made with AI</strong> — developed with the help of artificial intelligence, with direction, choices, and testing by Mateus Bastos Santos and Rian Santos Terra Carlete.</p>

<p align="center"><a href="README.md">🇧🇷 Português</a> &nbsp;|&nbsp; 🇺🇸 <strong>English</strong> &nbsp;|&nbsp; <a href="README.es.md">🇪🇸 Español</a></p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#safety-by-default">Safety</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#compatibility-and-validation">Compatibility</a> ·
  <a href="SECURITY.md">Security policy</a>
</p>

![Linux Clean Space overview](assets/screenshots/en/home.png)

## What it is

> **Compatibility notice:** all versions released so far (`1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0`, and `1.6.1`) have been **tested only on CachyOS (Arch Linux)**. Support and packages for **Debian, Ubuntu, Fedora**, and other distributions have **not yet been tested on real hardware** and are planned for validation in upcoming updates.

**Linux Clean Space** brings together, in one native window, the tools you need to understand and look after your computer's storage:

- how much space each disk, folder, and application takes up;
- which caches and temporary files can be safely removed;
- which files are large, old, or duplicated;
- how healthy your HDD/SSD is and what the trash still holds.

The interface is local, running inside a PyWebView/WebKitGTK window. No personal data or telemetry is sent over the internet — the only external requests are explicit calls to the official GitHub API when checking/downloading updates or optional components (always verified with SHA-256), plus an optional Steam/Itch.io game cover art fallback only when no local cover exists in Steam/Heroic caches (clearable under *Settings › Cleanup & data*). No personal document is ever deleted automatically.

## Features

### Storage overview
Usage by disk, breakdown by type (applications, Flatpak, temporary files, personal folders), free space, and safe-cleanup recommendations.

### Safe cleanup
Categories separated by risk, with a file preview and confirmation before removal:

- application caches (with automatic profile/login protection), thumbnails, and old temporary files;
- npm, Steam (including secondary drives), NVIDIA, Cargo, Gradle, Go, and Bun caches;
- incomplete downloads stalled for more than 24h (moved to Trash);
- old pacman package versions (the two most recent are kept);
- `journald` logs above 200 MB, coredumps, and unused Flatpak runtimes;
- Flatpak application cache (data left behind by uninstalled Flatpak apps shows up in the deep scan);
- extra *Review first* categories: orphan packages, old kernels (keeping the running kernel and a fallback), old Snapper snapshots, and unused Docker/Podman images (volumes are never touched).

Categories that require review (such as orphan packages) appear separately and are never selected on their own. The `--dry-run` mode simulates the whole cleanup without deleting anything.

![Cleanup confirmation](assets/screenshots/en/cleanup.png)

### Installed applications
Lists pacman packages, Flatpak applications, manually installed apps, a dedicated **Games** tab (installed Steam games — both **Steam Native** and **Steam Proton** — with cover art, real total size including prefix and shaders, protection, and safe removal to Trash), and a **Gaming dependencies** tab (Proton-GE and Steam/Bottles/Heroic/Lutris runners, plus Steam `compatdata` prefixes with real game names, cover art, and install status) with name, version, size, source, and estimated last use. Supports multi-select batch removal, previews the dependencies that will be removed, lets you opt in (unchecked by default) to move app data/runners to Trash, and blocks essential system packages (kernel, systemd, drivers, desktop environment, etc.).

### Deep scan
Analyzes your home folder or an entire disk looking for:

- large files and old files;
- duplicates by content;
- usage by file type and by folder;
- likely junk (incomplete downloads, forgotten temporary files, data from already-removed Flatpak apps).

The result is read-only. While scanning, it shows the **largest folders in real time** with proportional bars, live counters, and saves a **partial result on cancel**. The result screen highlights **`New scan`** and includes a **`Clear cache`** button. When you pick an item, the app can move it to the trash or open its folder — always with confirmation.

![Deep scan result](assets/screenshots/en/scan.png)

### Trash and disk integrity
Lists, restores, and empties the system trash and the trash of other mounted disks. The integrity area reads SMART data, runs a surface read test, and can start disk self-tests. Bad-block isolation is an advanced, destructive operation with explicit warnings.

### Settings and local data
Compact top bar with distro logo and clickable status pills (`System OK`, `App OK`, `Disks OK`, `Up to date`), **Language** selector (with automatic system language detection on first launch) and **Theme** (*Dark*, *Light*, or *System*), plus **5 organized tabs**: *General* (background mode, unused threshold, and data), *Protections* (protected items, packages, and ignored folders), *Dependencies*, *Cleanup & data* (separating *Quick PC cleanup*, *App data & caches*, and *Uninstall*), and *About*.

![Settings](assets/screenshots/en/settings.png)

### Make everything work (3D Orbit)
Under **Settings › Dependencies**, an interactive 3D orbit shows the live status of all 11 essential and optional system pieces (privileged helper, Polkit, SMART, UDisks2, `lsblk`, `journald`, ADB, Flatpak, `paccache`, Btrfs, and `e2fsprogs`). Hover to pause, click any sphere for details, and install anything missing straight from the official release with **SHA-256** verification.

![Make everything work in 3D Orbit](assets/screenshots/en/orbit.png)

### Interface and experience

- **Light, Dark & System theme** across the whole interface, with a compact global quick search pill (`Search Ctrl+K`), a collapsible sidebar (`Ctrl+B`) with the Tux logo, subtle group dividers, and a dedicated icon for *Deep scan*, plus smooth animations that respect the system's reduced-motion preference.
- **Redesigned Settings:** compact top summary with expanded distro logo detection and clickable status pills (`System OK`, `App OK`, `Disks OK`, `Up to date`), **5 balanced tabs** (*General*, *Protections*, *Dependencies*, *Cleanup & data*, *About*), and an interactive 3D spherical orbit to check and install optional system components.
- **Dedicated `History` tab:** promoted to the sidebar with cleanup counter, bar chart, text filter, *Export audit (.md)*, *Clear history*, and *Undo batch*.
- **Quick PC cleanup, `Projects` & `Home folders` on Overview:** one-row **Quick PC cleanup** bar with a `?` tooltip, **Home folders** explorer (including hidden ones like `.minecraft`, `.gemini`, `Games`), **Projects (Antigravity & Dev)** manager with Git warnings and build-cache cleanup (`node_modules`, `target/`, `.venv`, `build/`, `dist/`), new **AI tool caches** category, and read-only personal folders separated from cleanable caches in Mosaic view.
- **Optional Rust helper (`lcs-scan`):** lightweight zero-dependency binary bundled in the AppImage that accelerates *Home folders*, *Projects*, *Overview* folder sizing, and parallel SHA-256 duplicate hashing — with automatic Python fallback.
- **Refined Installed apps:** unified single-layout screen, larger `28px` checkboxes, flying-icon selection animation, and single-open accordion details.
- **Languages:** Portuguese, English, and Spanish — automatically detects your system language on first launch (`LC_ALL`/`LANG`) and can be switched anytime in Settings.
- **Disk selector** in cards (SSD/HDD/NVMe, model, free and total space), standardized binary units (`KiB/MiB/GiB/TiB`) with nominal capacity in parentheses, and a clickable disk-usage legend.
- **Above-the-fold cleanup:** main action visible without scrolling, split into **Heavy files** (`≥ 100 MiB`) and **Lighter files** (`< 100 MiB`), **Mosaic / List** toggle, and a permanent banner whenever simulation mode (`--dry-run`) is active.
- **Safer trash:** nothing pre-selected on open, search/sorting, and explicit separation between **Restore selected**, **Empty selected**, and **Empty all**. User categories move to trash; system categories delete permanently and are clearly labelled.
- **Live disk health:** unprivileged SMART readings via **UDisks2** (SATA and NVMe) with **sysfs/hwmon** fallback, visual gauges (temperature, power-on time, NVMe remaining life), square block Surface Test grid, saved results per disk with a **Clear cache** button, and uptime formatted in days, months, and years.
- **Android phone via ADB (no root):** **Devices › Phone** section supporting USB and Wi-Fi (mDNS auto-discovery, first-time pairing, smart Wi-Fi IP formatting without dots like `19216815038421` or `50:38421`, and *How to connect?* guide), multi-color storage donut chart, storage/battery bars, auto-unlock refresh, and 4 tabs (*Overview*, *Apps* User/System, *Deep scan* with duplicates, and *Phone trash* with `.nomedia` and fast batched emptying).
- **Manually installed apps:** detects apps in `~/.local/share/applications`, source badges, **Open** button, and safe removal to Trash with preview.
- **Background mode & updates:** **Keep running in background** toggle with system tray icon (`AyatanaAppIndicator3`), `GitHub ↗` shortcut, and automatic checks every 30 minutes for new repository releases.
- **Uninstall preview:** before removing an app, Linux Clean Space shows which exclusive dependencies leave with it, which ones stay, and lets you opt in (unchecked by default) to also move the app's data, caches, and runners to Trash.
- **Gaming Dependencies (Proton-GE, Wine, Vulkan, lib32):** dedicated tab under *Installed apps* with multi-select batch removal, **Select unused** shortcut, **orphan Steam `compatdata` prefix detection**, and auto-detection of Proton-GE and optional runners (Steam, Bottles, Heroic, Lutris) with source, real usage per launcher, older/duplicate versions, and incomplete downloads.
- **Incomplete Downloads & Protected Items:** Overview category for stalled downloads (>24h, moved to Trash) and a unified **Protected** modal in Overview and Settings to manage protections in one click.
- **Search and advanced filters** in the unified application list (including tokens such as `tamanho:>100mb` and `estado:orfao`) with filters tucked behind the **Filters** button.

## Safety by default

- **Nothing personal is deleted automatically.** Caches and temporary files are recreatable; documents, photos, settings, and system files stay out of cleanup categories.
- **Confirmation and pre-cleanup report.** Every cleanup shows the file list, destination (*Trash* or *Permanent*), estimated space, and lets you export a `.md` report before acting.
- **Restorable trash (PC and phone).** User files move to trash (with batch undo in history and `.nomedia` on Android phone trash) and can be restored in one click.
- **Simulation mode alongside clean.** The **Simulate** button sits right next to **Clean now** (and inside the confirmation modal), and launching with `--dry-run` shows a permanent yellow banner on every screen without deleting anything.
- **Risky categories separated & essential packages protected.** Orphan packages and unused runtimes require explicit review; kernel, systemd, pacman, NVIDIA drivers, Plasma, and GRUB are blocked.
- **Local audit log & verified updates.** Inspectable/exportable local history of what was cleaned and **SHA-256** verification before applying AppImage updates.
- **Automatically tested.** **293 automated tests** (`unittest`) cover deletion paths, profile detection, trash, batch undo, `--dry-run`, protected packages/folders, Rust helper (`lcs-scan`), projects, app cache cleanup, Home folders, HTTP API, locale/translations, and UI navigation — always in an isolated `HOME`.
- **Local-only, zero telemetry.** HTTP server listens only on `127.0.0.1` with a per-session token, `Host`/`Origin` checks, and private permissions (`0700`/`0600`). The only external network requests are official GitHub API calls when checking for updates or downloading user-requested components (zero tracking).

![Simulation mode (--dry-run) in Linux Clean Space](assets/screenshots/en/dry-run.png)

## Installation

Choose the format that fits your distribution. The files below are the exact names published in the `v1.6.1` release.

| System | File | Guide |
|---|---|---|
| Arch Linux / CachyOS | `PKGBUILD` | [Arch Linux](docs/installation/arch.md) |
| Ubuntu 24.04+ / Debian 13+ | `linux-clean-space_1.6.1_all.deb` | [Debian and Ubuntu](docs/installation/debian_ubuntu.md) |
| Any Linux with GTK 3 + WebKitGTK 4.1 | `Linux-Clean-Space-1.6.1-x86_64.AppImage` | [AppImage](docs/installation/appimage.md) |
| Fedora | AppImage or source code (experimental) | [Fedora](docs/installation/fedora.md) |

### Arch Linux / CachyOS

```bash
sudo pacman -S --needed base-devel
mkdir -p linux-clean-space-build && cd linux-clean-space-build
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/PKGBUILD
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/latest/download/linux-clean-space.install
makepkg -si
linux-clean-space
```

### Ubuntu / Debian

```bash
sudo apt update
sudo apt install ./linux-clean-space_1.6.1_all.deb
linux-clean-space
```

The package uses the distribution's `python3-webview` (Ubuntu 24.04 and Debian 13 already include it). If the `universe` repository is disabled on Ubuntu, enable it first with `sudo add-apt-repository universe`.

### AppImage

```bash
chmod +x Linux-Clean-Space-1.6.1-x86_64.AppImage
./Linux-Clean-Space-1.6.1-x86_64.AppImage
```

The AppImage includes the application code and pywebview, but uses the system's Python, PyGObject, GTK 3, and WebKitGTK 4.1. See the required packages in the [AppImage guide](docs/installation/appimage.md).

### From source

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py
```

Dependencies by distribution:

```bash
# Arch / CachyOS
sudo pacman -S --needed python python-pywebview python-gobject gtk3 webkit2gtk-4.1

# Ubuntu / Debian
sudo apt install python3 python3-webview python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1

# Fedora (pywebview is not in the official repositories; see the guide)
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1
```

To create a shortcut in your user's application menu:

```bash
python3 src/main.py --instalar
```

To remove it later:

```bash
python3 src/main.py --desinstalar
```

## Quick start

1. Open the application from the menu or with the `linux-clean-space` command.
2. In the **Overview**, check the used space and click **Select what is safe**.
3. Review the categories (use **Inspect ›** or **Simulate** to test first) and click **Clean now**.
4. Use **Deep check** to find large, old, duplicate, or likely junk files.
5. Use **Trash** to restore or empty items (or **Undo batch** in History).
6. Use **Disk health** to check live SMART data and run surface tests.
7. Use **Phone (Android)** to inspect and clean a smartphone via ADB (USB or Wi-Fi) and **Settings › Dependencies** to check system components.

The full manual is at [docs/usage/manual.md](docs/usage/manual.md).

## Requirements

- Linux (the code is pure Python; this release's packages were built for `x86_64`).
- Python 3.10 or newer.
- PyWebView 5.0 or newer.
- PyGObject, GTK 3, and WebKitGTK 4.1.
- Optional: `pacman`/`paccache`, `flatpak`, `smartmontools`, `btrfs-progs`, `snapper`, `polkit`, `xdg-utils`, `adb` (`android-tools`, for the Phone section), and `libayatana-appindicator` (for the background system tray icon).

## Compatibility and validation of this version

| Environment | Status |
|---|---|
| CachyOS (Arch), source code + native window | **Tested** (293 automated tests) |
| AppImage (CachyOS / KDE Plasma / Wayland) | **Tested** (native window, Wayland icon, system tray, and live SMART) |
| Arch package (`1.6.1` and earlier) | **Tested on CachyOS** (built and installed with `makepkg` / `pacman`) |
| `.deb` package (Debian / Ubuntu) | Built and inspected in CI (Ubuntu 24.04); **not tested** on a live machine (planned for upcoming updates) |
| Real Ubuntu / Debian | **Not tested** — validation planned for upcoming updates |
| Fedora | **Experimental / not tested** — planned for upcoming updates |

**Testing history by version:** `1.3.0`, `1.4.0`, `1.4.1`, `1.4.2`, `1.5.0`, `1.6.0`, and `1.6.1` were tested only on **CachyOS (Arch)**; Debian, Ubuntu, and other distros have not been tested on real systems yet.

> **Tested on Ubuntu, Debian, Fedora, or another distro?** [Submit a compatibility report](https://github.com/mateusgg14/linux-clean-space/issues/new?template=distro_compatibility.md) to help validate support!

These limitations are detailed in the installation guides and in the [testing report](docs/development/testing.md).

## Development and tests

```bash
python3 -m py_compile src/main.py src/armazenamento.py src/helper.py src/celular.py
python3 -m unittest discover -s tests -v
```

The suite covers cleanup paths, safety blocks, the HTTP API, authentication, settings, and installation/uninstallation in a temporary `HOME`. No test uses the user's real data.

- [Architecture and security](docs/development/architecture.md)
- [Tests and limitations](docs/development/testing.md)
- [Packaging](packaging/README.md)
- [Version 1.6.1 release notes](docs/release-notes/v1.6.1.md)
- [Version 1.6.0 release notes](docs/release-notes/v1.6.0.md)
- [Version 1.5.0 release notes](docs/release-notes/v1.5.0.md)
- [Version 1.4.2 release notes](docs/release-notes/v1.4.2.md)
- [Version 1.4.1 release notes](docs/release-notes/v1.4.1.md)
- [Version 1.4.0 release notes](docs/release-notes/v1.4.0.md)
- [Version 1.3.0 release notes](docs/release-notes/v1.3.0.md)
- [Version 1.2.0 release notes](docs/release-notes/v1.2.0.md)
- [Version 1.1.0 release notes](docs/release-notes/v1.1.0.md)
- [Version 1.0.0 release notes](docs/release-notes/v1.0.0.md)

## Repository structure

```text
src/                  Python backend and PyWebView entry point
assets/icons/         Icon and logo
assets/screenshots/   Real interface screenshots
docs/installation/    Guides by distribution
docs/usage/           User manual
docs/development/     Architecture and tests
docs/release-notes/   Release notes
packaging/            Arch, Debian, AppImage, and shared metadata
tests/                Automated tests
```

## Known limitations

- Arch-specific features (pacman, `paccache`, orphans) are unavailable on other distributions; the interface adapts to what exists on the system.
- SMART depends on the disk, the controller, and `smartmontools`; some devices do not expose every attribute.
- Bad-block isolation **formats a partition** and should be used only as a last resort, with a backup.
- The AppImage depends on the system's native libraries and does not work in environments without GTK 3/WebKitGTK 4.1.
- In-app updates (with SHA-256 verification, filename update, and automatic `.desktop` shortcut sync) work for the **AppImage** format; on native packages (Arch/`.deb`), the app opens the official release page so you can update via your package manager.

## Contributing

Contributions, bug reports, and suggestions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## License

Distributed under the MIT license. See [LICENSE](LICENSE).

Third-party dependency notices: [packaging/THIRD_PARTY_NOTICES.md](packaging/THIRD_PARTY_NOTICES.md).

---

Developed by **Mateus Bastos Santos** and **Rian Santos Terra Carlete**, with the help of artificial intelligence in development, code review, testing, and documentation.
