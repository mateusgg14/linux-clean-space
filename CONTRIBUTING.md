# Contributing to Linux Clean Space

Thanks for your interest in improving Linux Clean Space. Bug reports,
documentation fixes, translations and code contributions are welcome.

## Before you start

- Use the [issue tracker](https://github.com/mateusgg14/linux-clean-space/issues)
  to report a bug or propose a feature. Include your distribution, desktop
  environment, Python version and the exact error message.
- For security issues, do not open a public issue with exploit details. Contact
  the maintainer through the address in the Git commits or open a minimal issue
  asking for a private channel.
- Never include personal data, tokens, screenshots of your real home folder or
  contents of `~/.local/share/linux-clean-space` in issues or pull requests.

## Development environment

Linux Clean Space is written in Python and uses a local HTTP server plus a
PyWebView/WebKitGTK window.

```bash
git clone https://github.com/mateusgg14/linux-clean-space.git
cd linux-clean-space
python3 src/main.py --dry-run
```

Runtime dependencies:

```bash
# Arch Linux / CachyOS
sudo pacman -S --needed python python-pywebview python-gobject gtk3 webkit2gtk-4.1

# Ubuntu 24.04+ / Debian 13+
sudo apt install python3 python3-webview python3-gi python3-gi-cairo \
  gir1.2-gtk-3.0 gir1.2-webkit2-4.1
```

Optional system tools such as `flatpak`, `smartmontools`, `btrfs-progs`,
`snapper`, `polkit` and `xdg-utils` enable additional features. The interface
adapts when they are absent.

## Running from source

```bash
python3 src/main.py            # native window
python3 src/main.py --dry-run  # simulate all cleanups
python3 src/main.py --no-browser --keep-alive
```

`--no-browser` prints the local URL without opening the window. It is useful for
backend debugging, but the URL contains the session token: do not share it while
the process is running.

## Tests

Run the suite before sending a change:

```bash
python3 -m py_compile src/main.py src/armazenamento.py
python3 -m unittest discover -s tests -v
```

The tests redirect `HOME` to a temporary directory. They never read or delete
files in your real home. The suite starts real HTTP servers, exercises
authentication and performs one real cleanup of a private test cache.

If you add a cleanup category or a path operation, add a test that proves:

- the category refuses `/`, `$HOME` and system prefixes;
- dry-run does not delete anything;
- a real operation only touches the intended temporary directory;
- the HTTP endpoint requires the token and rejects a foreign `Host` or `Origin`.

## Code guidelines

- Keep the existing structure: `src/main.py` handles the native window, CLI and
  single instance; `src/armazenamento.py` contains the backend and the embedded
  interface.
- Follow the existing style. The code uses Portuguese names in the user-facing
  domain and English names for generic helpers.
- Do not introduce a web framework, a bundler or a Node.js toolchain. The
  interface is a self-contained HTML/CSS/JS document served by the backend.
- Do not add telemetry, external requests, analytics or remote assets.
- Preserve the safety model: no automatic deletion of personal files, no
  cleanup of system directories, no uninstall of protected packages.
- Keep new user-visible strings in Brazilian Portuguese to match the interface.
  Documentation may be Portuguese or English.
- Do not commit caches, build outputs, `.backups`, virtual environments or
  credentials.

## Packaging changes

Packaging lives in `packaging/`:

- `arch/PKGBUILD` and `arch/linux-clean-space.install` for Arch Linux;
- `debian/build-deb.sh` and `debian/changelog` for Debian/Ubuntu;
- `appimage/build-appimage.sh` for the AppImage;
- `common/` for the desktop entry and AppStream metadata.

After changing versions, file lists or metadata, rebuild the affected artifact
and update the documentation that lists exact filenames and commands. Never
claim that an installation method was tested if it was not.

See [`packaging/README.md`](packaging/README.md) for build commands.

## Commit messages

Use a short imperative summary, optionally with a scope:

```text
Fix scan result when the scan finishes before the first poll
Docs: add Fedora installation notes
Packaging: validate AppStream metadata
```

Keep commits focused. Do not mix refactoring, formatting and behavior changes in
one commit when they can be separated.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make the change and add or update tests.
3. Run the compile and test commands above.
4. Update the documentation if behavior, paths, commands or packaging changed.
5. Open the pull request describing the problem, the solution and how you tested
   it. Mention what you could not test.

Small, well-tested pull requests are reviewed faster. A contribution that
removes existing functionality, weakens a safety check or adds network access
without a clear reason will not be accepted.

## License

By contributing, you agree that your contribution is distributed under the MIT
License used by this project.
