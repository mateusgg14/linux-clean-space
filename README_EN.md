<p align="center">
  <img src="assets/icons/linux-clean-space-128.png" width="96" height="96" alt="Linux Clean Space icon">
</p>

<h1 align="center">Linux Clean Space</h1>

<p align="center">
  <strong>Storage management and safe cleanup for Linux.</strong><br>
  See what is using space, remove only regenerable files, and check your disk health.
</p>

<p align="center">
  <a href="https://github.com/mateusgg14/linux-clean-space/releases"><img alt="Version" src="https://img.shields.io/badge/version-1.0.0-blue.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
  <img alt="Platform" src="https://img.shields.io/badge/platform-Linux-orange.svg">
</p>

![Linux Clean Space overview](assets/screenshots/home.png)

## What it is

**Linux Clean Space** brings together, in one native window, the tools you need to understand and take care of your computer's storage:

- how much space each disk, folder and application uses;
- which caches and temporary files can be removed safely;
- which files are large, old or duplicated;
- how healthy your HDD/SSD is and what is still in the trash.

The interface runs locally inside a PyWebView/WebKitGTK window. No data is sent to the internet and no personal document is deleted automatically.

> The application interface is currently in Brazilian Portuguese. This English README documents installation and usage; screenshots show the Portuguese UI.

## Features

### Storage overview
Per-disk usage, breakdown by type (applications, Flatpak, temporary files, personal folders), free space and safe cleanup recommendations.

### Safe cleanup
Categories separated by risk, with a preview and confirmation before removal:

- application cache, thumbnails and old temporary files;
- npm, Steam, NVIDIA, Cargo, Gradle and Go caches;
- old pacman package versions (the two newest are kept);
- `journald` logs above 200 MB;
- coredumps and unused Flatpak runtimes;
- Flatpak application cache (data left by uninstalled Flatpak apps appears in the deep scan).

Categories that need review (such as orphan packages) are listed separately and are never selected automatically. `--dry-run` simulates every cleanup without deleting anything.

![Cleanup confirmation](assets/screenshots/cleanup.png)

### Installed applications
Lists pacman packages and Flatpak applications with name, version, size and estimated last use. Uninstalling shows the dependencies that will be removed and blocks essential system packages (kernel, systemd, drivers, desktop environment, etc.).

### Deep scan
Analyzes your home folder or an entire disk for:

- large and old files;
- content-based duplicates;
- usage by file type and folder;
- likely junk (incomplete downloads, forgotten temporary files, data from removed Flatpak apps).

The result is read-only. When you select an item, the app can move it to the trash or open its folder — always with confirmation.

![Deep scan result](assets/screenshots/scan.png)

### Trash and disk health
Lists, restores and empties the system trash and the trash of other mounted disks. The health area reads SMART data, performs a surface read test and can start disk self-tests. Bad-block isolation is an advanced, destructive operation with explicit warnings.

### Settings and local data
Sets the “unused” threshold for applications (30, 60, 90, 180 or 365 days), opens the data folder and removes a local installation created with `--instalar`.

![Settings](assets/screenshots/settings.png)

## Safe by default

- **No personal data is deleted automatically.** Caches and temporary files are regenerable; documents, photos, settings and system files are outside the cleanup categories.
- **Risky categories are separate.** Orphan packages and unused Flatpak runtimes require explicit selection and review.
- **Essential packages are protected.** Uninstall refuses kernel, systemd, pacman, NVIDIA drivers, Plasma, GRUB and other critical components.
- **Every cleanup asks for confirmation.** The app shows the list and estimated space before acting.
- **Local server with a token.** The HTTP interface listens only on `127.0.0.1`, requires a per-session token and validates `Host` and `Origin`.
- **Private user data.** Settings and histories live in `~/.local/share/linux-clean-space` with `0700` permissions; internal files use `0600`.
- **No telemetry.** The application makes no requests to external services.

## Installation

Choose the format for your distribution. These are the exact file names published in release `v1.0.0`.

| System | File | Guide |
|---|---|---|
| Arch Linux / CachyOS | `linux-clean-space-1.0.0-1-any.pkg.tar.zst` or PKGBUILD | [Arch Linux](docs/installation/arch.md) |
| Ubuntu 24.04+ / Debian 13+ | `linux-clean-space_1.0.0_all.deb` | [Debian and Ubuntu](docs/installation/debian_ubuntu.md) |
| Any Linux with GTK 3 + WebKitGTK 4.1 | `Linux-Clean-Space-1.0.0-x86_64.AppImage` | [AppImage](docs/installation/appimage.md) |
| Fedora | AppImage or source (experimental) | [Fedora](docs/installation/fedora.md) |

### Arch Linux / CachyOS

```bash
sudo pacman -U linux-clean-space-1.0.0-1-any.pkg.tar.zst
linux-clean-space
```

To build from the published PKGBUILD:

```bash
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/download/v1.0.0/PKGBUILD
curl -LO https://github.com/mateusgg14/linux-clean-space/releases/download/v1.0.0/linux-clean-space.install
makepkg -si
```

### Ubuntu / Debian

```bash
sudo apt update
sudo apt install ./linux-clean-space_1.0.0_all.deb
linux-clean-space
```

The package uses the distribution's `python3-webview` (Ubuntu 24.04 and Debian 13 already provide it). If the `universe` repository is disabled on Ubuntu, enable it first with `sudo add-apt-repository universe`.

### AppImage

```bash
chmod +x Linux-Clean-Space-1.0.0-x86_64.AppImage
./Linux-Clean-Space-1.0.0-x86_64.AppImage
```

The AppImage bundles the application code and pywebview, but uses the system Python, PyGObject, GTK 3 and WebKitGTK 4.1. See the required packages in the [AppImage guide](docs/installation/appimage.md).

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

To create a shortcut in your application menu:

```bash
python3 src/main.py --instalar
```

To remove it later:

```bash
python3 src/main.py --desinstalar
```

## Quick usage

1. Open the application from the menu or with `linux-clean-space`.
2. On the **Overview**, check used space and click **Free up space now**.
3. Review the categories, uncheck anything you want to keep, and confirm.
4. Use **Deep scan** to find large, old or duplicate files.
5. Use **Trash** to restore or empty items.
6. Use **Disk health** to read SMART data and test the disk.

The full manual (in Portuguese) is at [docs/usage/manual.md](docs/usage/manual.md).

## Requirements

- Linux (the code is pure Python; this release's packages were built for `x86_64`).
- Python 3.10 or newer.
- PyWebView 5.0 or newer.
- PyGObject, GTK 3 and WebKitGTK 4.1.
- Optional: `pacman`/`paccache`, `flatpak`, `smartmontools`, `btrfs-progs`, `snapper`, `polkit` and `xdg-utils`.

## Compatibility and validation for this release

| Environment | Status |
|---|---|
| CachyOS (Arch), source + native window | **Tested** |
| Arch package | Built; contents, shortcut and metadata validated; `pacman` installation not executed in this environment |
| AppImage | Built; `--versao`, local server and `/api/health` tested; AppImage native window not tested |
| `.deb` package | Built; control, payload, permissions and `--versao` validated; `apt` installation not executed in this environment |
| Real Ubuntu/Debian | **Not tested** during this preparation |
| Fedora | **Experimental / not tested** |

These limitations are detailed in the installation guides and in the [testing report](docs/development/testing.md).

## Development and tests

```bash
python3 -m py_compile src/main.py src/armazenamento.py
python3 -m unittest discover -s tests -v
```

The suite covers cleanup paths, safety guards, the HTTP API, authentication, configuration, installation and uninstallation in a temporary `HOME`. No test uses real user data.

- [Architecture and security](docs/development/architecture.md)
- [Tests and limitations](docs/development/testing.md)
- [Packaging](packaging/README.md)
- [1.0.0 release notes](docs/release-notes/v1.0.0.md)

## Repository layout

```text
src/                  Python backend and PyWebView entry point
assets/icons/         Icon and logo
assets/screenshots/   Real interface screenshots
docs/installation/    Guides per distribution
docs/usage/           User manual
docs/development/     Architecture and tests
docs/release-notes/   Release notes
packaging/            Arch, Debian, AppImage and shared metadata
tests/                Automated tests
```

## Known limitations

- Arch-specific features (pacman, `paccache`, orphan packages) are unavailable on other distributions; the interface adapts to what exists on the system.
- SMART depends on the disk, controller and `smartmontools`; some devices do not expose every attribute.
- Bad-block isolation **formats a partition** and must be used only as a last resort, with a backup.
- The AppImage depends on native system libraries and does not work without GTK 3/WebKitGTK 4.1.
- There is no automatic updater; download the new release and repeat the installation for your format.

## Contributing

Contributions, bug reports and suggestions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## License

Distributed under the MIT License. See [LICENSE](LICENSE).

Third-party dependency notices: [packaging/THIRD_PARTY_NOTICES.md](packaging/THIRD_PARTY_NOTICES.md).

---

Developed by **Mateus Bastos Santos** with AI assistance for code review, testing and documentation.
